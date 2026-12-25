# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unified reconstruction engine adapter contract for Project HyperMesh benchmarks.

Every reconstruction backend (RealityKit, Turbo RealityKit, HyperMesh Metal, COLMAP,
future streaming TSDF / hybrid 2-pass) exposes the identical `EngineRunResult` contract so
all engines pass the exact same deterministic accuracy, topology, speed, and RAM gates.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from pathlib import Path
import re
import resource
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from tools.hypermesh_benchmark.gates import collect_host_resource_headroom

DEFAULT_ENGINE_TIMEOUT_S = 600.0
ALLOWED_DETAIL_PRESETS = frozenset({"preview", "reduced", "medium", "full", "raw"})
ALLOWED_ORDERINGS = frozenset({"sequential", "unordered"})
MIN_RINGS = 1
MAX_RINGS = 6
DEFAULT_4RING_ELEVATIONS_DEG: Tuple[float, ...] = (18.0, 38.0, 62.0, 82.0)
_TEXTURE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".ktx", ".ktx2", ".exr", ".tif", ".tiff", ".webp"})
_MACOS_MAXRSS_RE = re.compile(r"^\s*(\d+)\s+maximum resident set size\b", re.M)


def validate_rings(rings: Any) -> int:
    """Strictly validate multi-ring trajectory count (`1..6` integer, rejecting bools)."""
    if isinstance(rings, bool) or not isinstance(rings, int):
        raise ValueError(f"rings must be an integer in [{MIN_RINGS}, {MAX_RINGS}], got {rings!r}")
    if rings < MIN_RINGS or rings > MAX_RINGS:
        raise ValueError(f"rings out of bounds [{MIN_RINGS}, {MAX_RINGS}]: {rings}")
    return int(rings)


def validate_detail_preset(raw: Any) -> str:
    """Strictly allowlist RealityKit detail preset and reject leading '-' flag injection."""
    val = str(raw or "").strip().lower()
    if not val or val.startswith("-") or val not in ALLOWED_DETAIL_PRESETS:
        raise ValueError(
            f"Invalid detail preset {raw!r}. Allowed: {', '.join(sorted(ALLOWED_DETAIL_PRESETS))}"
        )
    return val


def validate_ordering(raw: Any) -> str:
    """Strictly allowlist RealityKit sample ordering and reject leading '-' flag injection."""
    val = str(raw or "").strip().lower()
    if not val or val.startswith("-") or val not in ALLOWED_ORDERINGS:
        raise ValueError(f"Invalid ordering {raw!r}. Allowed: {', '.join(sorted(ALLOWED_ORDERINGS))}")
    return val


def validate_timeout_s(raw: Any, *, default: float = DEFAULT_ENGINE_TIMEOUT_S) -> float:
    """Validate explicit subprocess timeout in seconds (> 0)."""
    val = default if raw is None else float(raw)
    if not (val > 0.0) or val > 7200.0:
        raise ValueError(f"timeout_s must be in (0, 7200], got {raw!r}")
    return val


def _validate_safe_path_arg(path: Path, label: str) -> str:
    """Resolve a path argument and reject leading '-' or control chars."""
    resolved = str(Path(path).resolve())
    if not resolved or resolved.startswith("-") or any(ch in resolved for ch in ("\x00", "\r", "\n")):
        raise ValueError(f"Unsafe path argument for {label}: {path!r}")
    return resolved


def _count_baked_textures(raw_out: Path) -> int:
    """Count image/texture files emitted alongside raw geometry in `raw_out`."""
    if not raw_out.is_dir():
        return 0
    return sum(1 for p in raw_out.rglob("*") if p.is_file() and p.suffix.lower() in _TEXTURE_EXTS)


@dataclass(frozen=True)
class StageTimings:
    """Wall-clock timing breakdown (seconds) for one reconstruction benchmark run."""

    capture_s: float = 0.0
    stage_s: float = 0.0
    recon_s: float = 0.0
    post_s: float = 0.0
    offline_batch_s: Optional[float] = None

    @property
    def post_capture_to_stl_s(self) -> float:
        return round(max(0.0, float(self.stage_s) + float(self.recon_s) + float(self.post_s)), 4)

    @property
    def total_scan_to_stl_s(self) -> float:
        return round(max(0.0, float(self.capture_s) + self.post_capture_to_stl_s), 4)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "capture_s": round(float(self.capture_s), 4),
            "stage_s": round(float(self.stage_s), 4),
            "recon_s": round(float(self.recon_s), 4),
            "post_s": round(float(self.post_s), 4),
            "post_capture_to_stl_s": self.post_capture_to_stl_s,
            "total_scan_to_stl_s": self.total_scan_to_stl_s,
            "offline_batch_s": round(float(self.offline_batch_s), 4)
            if self.offline_batch_s is not None
            else self.post_capture_to_stl_s,
        }


@dataclass(frozen=True)
class EngineRunResult:
    """Standardized output returned by every benchmark engine adapter."""

    engine: str
    fixture_name: str
    stl_path: Path
    stage_timings_s: StageTimings
    peak_rss_mb: float
    peak_gpu_mb: Optional[float] = None
    streaming_mode: bool = False
    host_headroom: Dict[str, Any] = field(default_factory=collect_host_resource_headroom)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "engine": self.engine,
            "fixture_name": self.fixture_name,
            "stl_path": str(self.stl_path),
            "stage_timings_s": self.stage_timings_s.to_dict(),
            "peak_rss_mb": round(float(self.peak_rss_mb), 2),
            "peak_gpu_mb": round(float(self.peak_gpu_mb), 2) if self.peak_gpu_mb is not None else None,
            "streaming_mode": bool(self.streaming_mode),
            "host_headroom": dict(self.host_headroom),
            "metadata": dict(self.metadata),
        }


def _ru_maxrss_mb() -> float:
    """Return process + child peak RSS in MiB (macOS reports bytes; Linux reports KiB)."""
    self_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    child_rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    peak = max(self_rss, child_rss)
    if sys.platform == "darwin":
        return float(peak) / (1024.0 * 1024.0)
    return float(peak) / 1024.0


def _run_engine_subprocess(
    cmd: Sequence[str],
    *,
    timeout_s: float,
    measure_isolated_rss: bool = True,
) -> Tuple[subprocess.CompletedProcess[str], float, float]:
    """Execute engine `cmd` with explicit timeout and return `(proc, elapsed_s, peak_rss_mb)`."""
    argv = [str(a) for a in cmd]
    if not argv or not argv[0] or argv[0].startswith("-"):
        raise ValueError(f"Unsafe engine executable argv[0]: {argv[:1]!r}")

    time_bin = Path("/usr/bin/time")
    use_macos_time = measure_isolated_rss and sys.platform == "darwin" and time_bin.is_file()
    exec_argv = [str(time_bin), "-l", *argv] if use_macos_time else argv

    t0 = time.monotonic()
    proc = subprocess.run(
        exec_argv,
        capture_output=True,
        text=True,
        timeout=float(timeout_s),
        shell=False,
        check=False,
    )
    elapsed_s = time.monotonic() - t0

    peak_rss_mb: Optional[float] = None
    if use_macos_time and proc.stderr:
        m = _MACOS_MAXRSS_RE.search(proc.stderr)
        if m:
            peak_rss_mb = float(int(m.group(1))) / (1024.0 * 1024.0)
    if peak_rss_mb is None:
        peak_rss_mb = _ru_maxrss_mb()
    return proc, elapsed_s, peak_rss_mb


class BenchmarkEngineAdapter(abc.ABC):
    """Abstract interface implemented by every reconstruction engine under benchmark."""

    name: str = "base"

    @abc.abstractmethod
    def run(
        self,
        session_dir: Path,
        out_dir: Path,
        *,
        fixture_name: str = "custom",
        options: Optional[Dict[str, Any]] = None,
    ) -> EngineRunResult:
        """Execute reconstruction on `session_dir` and return an `EngineRunResult`."""


class StaticMeshAdapter(BenchmarkEngineAdapter):
    """Evaluates an existing pre-built STL + supplied timings (ideal for re-scoring & CPU CI)."""

    name = "static_mesh"

    def __init__(
        self,
        stl_path: Path,
        *,
        timings: Optional[StageTimings] = None,
        peak_rss_mb: float = 256.0,
        peak_gpu_mb: Optional[float] = None,
        streaming_mode: bool = False,
        engine_label: str = "static_mesh",
    ) -> None:
        self.stl_path = Path(stl_path)
        self.timings = timings or StageTimings(stage_s=0.1, recon_s=1.0, post_s=0.1)
        self.peak_rss_mb = float(peak_rss_mb)
        self.peak_gpu_mb = peak_gpu_mb
        self.streaming_mode = bool(streaming_mode)
        self.engine_label = engine_label

    def run(
        self,
        session_dir: Path,
        out_dir: Path,
        *,
        fixture_name: str = "custom",
        options: Optional[Dict[str, Any]] = None,
    ) -> EngineRunResult:
        _ = (session_dir, out_dir, options)
        return EngineRunResult(
            engine=self.engine_label,
            fixture_name=fixture_name,
            stl_path=self.stl_path,
            stage_timings_s=self.timings,
            peak_rss_mb=self.peak_rss_mb,
            peak_gpu_mb=self.peak_gpu_mb,
            streaming_mode=self.streaming_mode,
        )


def _resolve_precomputed_masks_dir(frames_dir: Path, opts: Dict[str, Any]) -> Optional[str]:
    """Validate and return safe `--precomputed-masks-dir` path if `<dataset>/masks/` has real PNGs."""
    if not bool(opts.get("use_precomputed_masks", True)):
        return None
    raw_override = opts.get("precomputed_masks_dir")
    masks_dir = Path(raw_override) if raw_override else (Path(frames_dir).parent / "masks")
    if masks_dir.is_symlink():
        raise ValueError(f"Symlinked masks directory is not allowed: {masks_dir}")
    if not masks_dir.is_dir():
        return None
    has_real_png = any(
        (not p.is_symlink()) and p.is_file()
        for p in masks_dir.iterdir()
        if p.suffix.lower() == ".png"
    )
    if not has_real_png:
        return None
    return _validate_safe_path_arg(masks_dir, "precomputed_masks_dir")


class RealityKitEngineAdapter(BenchmarkEngineAdapter):
    """Runs Apple Silicon `orbitscan-engine` + `mesh_metrology` calibration and records exact timings."""

    name = "realitykit"

    def __init__(self, engine_bin: Optional[Path] = None) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        self.engine_bin = Path(engine_bin) if engine_bin else (
            repo_root / "swift-engine" / ".build" / "release" / "orbitscan-engine"
        )

    def build_command(
        self,
        frames_dir: Path,
        raw_out: Path,
        *,
        options: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[str], Dict[str, Any]]:
        opts = dict(options or {})
        detail = validate_detail_preset(opts.get("detail", "full"))
        ordering = validate_ordering(opts.get("ordering", "sequential"))
        max_dim = int(opts.get("max_image_dim", 4032))
        masking_enabled = bool(opts.get("masking", opts.get("object_masking", True)))
        if max_dim < 0 or max_dim > 16384:
            raise ValueError(f"max_image_dim out of bounds: {max_dim}")

        precomputed_masks = _resolve_precomputed_masks_dir(frames_dir, opts)
        cmd = [
            _validate_safe_path_arg(self.engine_bin, "engine_bin"),
            "--input-dir",
            _validate_safe_path_arg(frames_dir, "frames_dir"),
            "--output-dir",
            _validate_safe_path_arg(raw_out, "raw_out"),
            "--detail",
            detail,
            "--ordering",
            ordering,
            "--max-image-dim",
            str(max_dim),
            "--masking",
            "true" if masking_enabled else "false",
        ]
        if precomputed_masks is not None:
            cmd.extend(["--precomputed-masks-dir", precomputed_masks])
        if opts.get("use_depth_sidecars"):
            cmd.append("--use-depth-sidecars")
        if opts.get("vision_mask"):
            cmd.extend(["--vision-mask", "true"])
        return cmd, {
            "detail": detail,
            "ordering": ordering,
            "max_image_dim": max_dim,
            "masking": masking_enabled,
            "precomputed_masks_dir": precomputed_masks,
        }

    def run(
        self,
        session_dir: Path,
        out_dir: Path,
        *,
        fixture_name: str = "custom",
        options: Optional[Dict[str, Any]] = None,
    ) -> EngineRunResult:
        opts = dict(options or {})
        timeout_s = validate_timeout_s(opts.get("timeout_s"))
        if not self.engine_bin.is_file():
            raise FileNotFoundError(f"RealityKit engine binary not found: {self.engine_bin}")

        frames_dir = Path(session_dir) / "frames"
        raw_out = Path(out_dir) / "recon_raw"
        final_out = Path(out_dir) / "output"
        raw_out.mkdir(parents=True, exist_ok=True)
        final_out.mkdir(parents=True, exist_ok=True)

        cmd, meta = self.build_command(frames_dir, raw_out, options=opts)
        proc, t_recon, peak_rss_mb = _run_engine_subprocess(cmd, timeout_s=timeout_s)
        if proc.returncode != 0:
            raise RuntimeError(f"RealityKit engine failed ({proc.returncode}): {proc.stderr[-600:]}")

        baked_textures = _count_baked_textures(raw_out)
        t_post0 = time.monotonic()
        from backend.mesh_metrology import calibrate_and_export_mesh

        metrology = calibrate_and_export_mesh(
            raw_out,
            final_out,
            detect_aruco_mat=bool(opts.get("detect_aruco_mat", True)),
            export_alt_formats=bool(opts.get("export_alt_formats", True)),
        )
        t_post = time.monotonic() - t_post0
        stl_path = final_out / "calibrated_part_mm.stl"
        return EngineRunResult(
            engine=self.name,
            fixture_name=fixture_name,
            stl_path=stl_path,
            stage_timings_s=StageTimings(stage_s=0.0, recon_s=t_recon, post_s=t_post),
            peak_rss_mb=peak_rss_mb,
            metadata={
                **meta,
                "baked_texture_count": baked_textures,
                "calibration_method": metrology.get("calibration_method"),
            },
        )


class TurboRealityKitAdapter(RealityKitEngineAdapter):
    """Wave 1 Turbo RealityKit adapter (`--max-image-dim 2048 --export-poses`, opt-in `--cad-fast`)."""

    name = "realitykit_turbo"

    def build_command(
        self,
        frames_dir: Path,
        raw_out: Path,
        *,
        options: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[str], Dict[str, Any]]:
        opts = dict(options or {})
        detail = validate_detail_preset(opts.get("detail", "medium"))
        ordering = validate_ordering(opts.get("ordering", "sequential"))
        max_dim = int(opts.get("max_image_dim", 2048))
        max_polys = int(opts.get("max_polys", 350_000))
        cad_fast = bool(opts.get("cad_fast", False))
        masking_enabled = bool(opts.get("masking", opts.get("object_masking", True)))
        if max_dim < 0 or max_dim > 16384:
            raise ValueError(f"max_image_dim out of bounds: {max_dim}")
        if max_polys < 1000 or max_polys > 5_000_000:
            raise ValueError(f"max_polys out of bounds: {max_polys}")

        precomputed_masks = _resolve_precomputed_masks_dir(frames_dir, opts)
        poses_out = Path(opts["export_poses_path"]) if opts.get("export_poses_path") else (raw_out.parent / "rk_poses.json")
        cmd = [
            _validate_safe_path_arg(self.engine_bin, "engine_bin"),
            "--input-dir",
            _validate_safe_path_arg(frames_dir, "frames_dir"),
            "--output-dir",
            _validate_safe_path_arg(raw_out, "raw_out"),
            "--detail",
            detail,
            "--ordering",
            ordering,
            "--max-image-dim",
            str(max_dim),
            "--masking",
            "true" if masking_enabled else "false",
            "--export-poses",
            _validate_safe_path_arg(poses_out, "export_poses_path"),
        ]
        if precomputed_masks is not None:
            cmd.extend(["--precomputed-masks-dir", precomputed_masks])
        if cad_fast:
            cmd.extend(["--cad-fast", "--max-polys", str(max_polys)])
        if opts.get("use_depth_sidecars"):
            cmd.append("--use-depth-sidecars")
        if opts.get("vision_mask"):
            cmd.extend(["--vision-mask", "true"])
        return cmd, {
            "detail": detail,
            "ordering": ordering,
            "max_image_dim": max_dim,
            "max_polys": max_polys if cad_fast else None,
            "cad_fast": cad_fast,
            "masking": masking_enabled,
            "precomputed_masks_dir": precomputed_masks,
            "export_poses_path": str(poses_out),
        }

    def run(
        self,
        session_dir: Path,
        out_dir: Path,
        *,
        fixture_name: str = "custom",
        options: Optional[Dict[str, Any]] = None,
    ) -> EngineRunResult:
        opts = dict(options or {})
        timeout_s = validate_timeout_s(opts.get("timeout_s"))
        if not self.engine_bin.is_file():
            raise FileNotFoundError(f"RealityKit engine binary not found: {self.engine_bin}")

        frames_dir = Path(session_dir) / "frames"
        raw_out = Path(out_dir) / "recon_raw"
        final_out = Path(out_dir) / "output"
        raw_out.mkdir(parents=True, exist_ok=True)
        final_out.mkdir(parents=True, exist_ok=True)

        cmd, meta = self.build_command(frames_dir, raw_out, options=opts)
        proc, t_recon, peak_rss_mb = _run_engine_subprocess(cmd, timeout_s=timeout_s)
        if proc.returncode != 0:
            raise RuntimeError(f"Turbo RealityKit engine failed ({proc.returncode}): {proc.stderr[-600:]}")

        baked_textures = _count_baked_textures(raw_out)
        poses_path = Path(meta["export_poses_path"])
        t_post0 = time.monotonic()
        from backend.mesh_metrology import calibrate_and_export_mesh

        metrology = calibrate_and_export_mesh(
            raw_out,
            final_out,
            detect_aruco_mat=bool(opts.get("detect_aruco_mat", True)),
            rk_poses_path=poses_path if poses_path.is_file() else None,
            export_alt_formats=bool(opts.get("export_alt_formats", False)),
        )
        t_post = time.monotonic() - t_post0
        stl_path = final_out / "calibrated_part_mm.stl"
        return EngineRunResult(
            engine=self.name,
            fixture_name=fixture_name,
            stl_path=stl_path,
            stage_timings_s=StageTimings(stage_s=0.0, recon_s=t_recon, post_s=t_post),
            peak_rss_mb=peak_rss_mb,
            metadata={
                **meta,
                "baked_texture_count": baked_textures,
                "poses_exported": poses_path.is_file(),
                "calibration_method": metrology.get("calibration_method"),
            },
        )


class HyperMeshMetalAdapter(BenchmarkEngineAdapter):
    """Wave 2 Known-Pose Metal TSDF / HyperMesh adapter (`--engine hypermesh --poses-json ... --voxel-size-mm 0.25`)."""

    name = "hypermesh_metal"

    def __init__(self, engine_bin: Optional[Path] = None) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        self.engine_bin = Path(engine_bin) if engine_bin else (
            repo_root / "swift-engine" / ".build" / "release" / "orbitscan-engine"
        )

    def build_command(
        self,
        session_dir: Path,
        raw_out: Path,
        *,
        options: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[str], Dict[str, Any]]:
        opts = dict(options or {})
        voxel_size_mm = float(opts.get("voxel_size_mm", 0.25))
        if not (0.05 <= voxel_size_mm <= 5.0):
            raise ValueError(f"voxel_size_mm must be in [0.05, 5.0], got {voxel_size_mm!r}")
        raw_poses = opts.get("poses_json")
        poses_json = Path(raw_poses) if raw_poses is not None else (Path(session_dir) / "rig_poses.json")
        if str(raw_poses or "").strip().startswith("-"):
            raise ValueError(f"Unsafe poses_json option: {raw_poses!r}")

        rings_val: Optional[int] = None
        if "rings" in opts and opts["rings"] is not None:
            rings_val = validate_rings(opts["rings"])

        vision_mask_opt = opts.get("vision_mask")
        vision_mask_meta: Optional[bool] = None

        cmd = [
            _validate_safe_path_arg(self.engine_bin, "engine_bin"),
            "--engine",
            "hypermesh",
            "--input-dir",
            _validate_safe_path_arg(session_dir, "session_dir"),
            "--output-dir",
            _validate_safe_path_arg(raw_out, "raw_out"),
            "--poses-json",
            _validate_safe_path_arg(poses_json, "poses_json"),
            "--voxel-size-mm",
            f"{voxel_size_mm:.4f}",
        ]
        if vision_mask_opt is False:
            cmd.extend(["--vision-mask", "false"])
            vision_mask_meta = False
        elif vision_mask_opt:
            cmd.extend(["--vision-mask", "true"])
            vision_mask_meta = True

        meta: Dict[str, Any] = {
            "engine_flag": "hypermesh",
            "poses_json": str(poses_json),
            "voxel_size_mm": voxel_size_mm,
            "vision_mask": vision_mask_meta,
        }
        if rings_val is not None:
            meta["rings"] = rings_val
            if rings_val == 4:
                meta["elevations_deg"] = list(DEFAULT_4RING_ELEVATIONS_DEG)
        return cmd, meta

    def run(
        self,
        session_dir: Path,
        out_dir: Path,
        *,
        fixture_name: str = "custom",
        options: Optional[Dict[str, Any]] = None,
    ) -> EngineRunResult:
        opts = dict(options or {})
        timeout_s = validate_timeout_s(opts.get("timeout_s"))
        if not self.engine_bin.is_file():
            raise FileNotFoundError(f"HyperMesh Metal engine binary not found: {self.engine_bin}")

        raw_out = Path(out_dir) / "hypermesh_out"
        raw_out.mkdir(parents=True, exist_ok=True)
        cmd, meta = self.build_command(Path(session_dir), raw_out, options=opts)
        poses_path = Path(meta["poses_json"])
        if not poses_path.is_file():
            raise FileNotFoundError(f"rig_poses.json not found for HyperMesh Metal adapter: {poses_path}")

        proc, t_recon, peak_rss_mb = _run_engine_subprocess(cmd, timeout_s=timeout_s)
        if proc.returncode != 0:
            raise RuntimeError(f"HyperMesh Metal engine failed ({proc.returncode}): {proc.stderr[-600:]}")

        def _is_safe_stl(path: Path) -> bool:
            if path.is_symlink() or not path.is_file():
                return False
            try:
                rel = path.relative_to(raw_out)
            except ValueError:
                return False
            cur = raw_out
            for part in rel.parts:
                cur = cur / part
                if cur.is_symlink():
                    return False
            return True

        stl_candidates = [
            raw_out / "obj" / "hypermesh_mm.stl",
            raw_out / "hypermesh_mm.stl",
        ]
        stl_path = next((p for p in stl_candidates if _is_safe_stl(p)), None)
        if stl_path is None:
            found = sorted(p for p in raw_out.rglob("*.stl") if _is_safe_stl(p))
            stl_path = found[0] if found else stl_candidates[0]

        return EngineRunResult(
            engine=self.name,
            fixture_name=fixture_name,
            stl_path=stl_path,
            stage_timings_s=StageTimings(stage_s=0.0, recon_s=t_recon, post_s=0.0),
            peak_rss_mb=peak_rss_mb,
            streaming_mode=bool(opts.get("streaming_mode", False)),
            metadata={**meta, "baked_texture_count": _count_baked_textures(raw_out)},
        )


class ColmapEngineAdapter(BenchmarkEngineAdapter):
    """Runs local COLMAP Metrology Pro pipeline and records wall-clock timing & peak RSS."""

    name = "colmap"

    def run(
        self,
        session_dir: Path,
        out_dir: Path,
        *,
        fixture_name: str = "custom",
        options: Optional[Dict[str, Any]] = None,
    ) -> EngineRunResult:
        opts = dict(options or {})
        from backend.metrology_pro_engine import run_colmap_metrology_pipeline

        frames_dir = Path(session_dir) / "frames"
        work_dir = Path(out_dir) / "colmap_work"
        final_out = Path(out_dir) / "output"
        work_dir.mkdir(parents=True, exist_ok=True)
        final_out.mkdir(parents=True, exist_ok=True)

        t0 = time.monotonic()
        run_colmap_metrology_pipeline(frames_dir, work_dir, final_out, **opts)
        t_recon = time.monotonic() - t0
        stl_path = final_out / "calibrated_part_mm.stl"
        return EngineRunResult(
            engine=self.name,
            fixture_name=fixture_name,
            stl_path=stl_path,
            stage_timings_s=StageTimings(stage_s=0.0, recon_s=t_recon, post_s=0.0),
            peak_rss_mb=_ru_maxrss_mb(),
            metadata={"options": opts},
        )


ADAPTER_REGISTRY: Dict[str, BenchmarkEngineAdapter] = {
    "realitykit": RealityKitEngineAdapter(),
    "realitykit_turbo": TurboRealityKitAdapter(),
    "hypermesh_metal": HyperMeshMetalAdapter(),
    "colmap": ColmapEngineAdapter(),
}


def register_adapter(name: str, adapter: BenchmarkEngineAdapter) -> None:
    """Register an engine adapter (e.g. Wave 2 `known_pose_metal` or `streaming_tsdf`)."""
    clean = str(name or "").strip().lower()
    if not clean:
        raise ValueError("Adapter name cannot be empty")
    ADAPTER_REGISTRY[clean] = adapter


def get_adapter(name: str) -> BenchmarkEngineAdapter:
    clean = str(name or "").strip().lower()
    if clean not in ADAPTER_REGISTRY:
        raise KeyError(f"Unknown engine adapter '{name}'. Registered: {', '.join(sorted(ADAPTER_REGISTRY))}")
    return ADAPTER_REGISTRY[clean]
