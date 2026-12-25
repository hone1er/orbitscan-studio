# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unified reconstruction engine adapter contract for Project HyperMesh benchmarks.

Every reconstruction backend (RealityKit, COLMAP, future known-pose Metal, streaming TSDF,
hybrid 2-pass) exposes the identical `EngineRunResult` contract so all engines pass the exact
same deterministic accuracy, topology, speed, and RAM verification gates.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from pathlib import Path
import resource
import subprocess
import sys
import time
from typing import Any, Dict, Optional

from tools.hypermesh_benchmark.gates import collect_host_resource_headroom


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


class RealityKitEngineAdapter(BenchmarkEngineAdapter):
    """Runs Apple Silicon `orbitscan-engine` + `mesh_metrology` calibration and records exact timings."""

    name = "realitykit"

    def __init__(self, engine_bin: Optional[Path] = None) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        self.engine_bin = Path(engine_bin) if engine_bin else (
            repo_root / "swift-engine" / ".build" / "release" / "orbitscan-engine"
        )

    def run(
        self,
        session_dir: Path,
        out_dir: Path,
        *,
        fixture_name: str = "custom",
        options: Optional[Dict[str, Any]] = None,
    ) -> EngineRunResult:
        opts = dict(options or {})
        if not self.engine_bin.is_file():
            raise FileNotFoundError(f"RealityKit engine binary not found: {self.engine_bin}")

        frames_dir = Path(session_dir) / "frames"
        raw_out = Path(out_dir) / "recon_raw"
        final_out = Path(out_dir) / "output"
        raw_out.mkdir(parents=True, exist_ok=True)
        final_out.mkdir(parents=True, exist_ok=True)

        detail = str(opts.get("detail", "full"))
        ordering = str(opts.get("ordering", "sequential"))
        max_dim = int(opts.get("max_image_dim", 4032))
        cmd = [
            str(self.engine_bin),
            "--input-dir",
            str(frames_dir),
            "--output-dir",
            str(raw_out),
            "--detail",
            detail,
            "--ordering",
            ordering,
            "--max-image-dim",
            str(max_dim),
        ]
        if opts.get("use_depth_sidecars"):
            cmd.append("--use-depth-sidecars")
        if opts.get("vision_mask"):
            cmd.extend(["--vision-mask", "true"])

        t0 = time.monotonic()
        proc = subprocess.run(cmd, capture_output=True, text=True, shell=False, check=False)
        t_recon = time.monotonic() - t0
        if proc.returncode != 0:
            raise RuntimeError(f"RealityKit engine failed ({proc.returncode}): {proc.stderr[-600:]}")

        t_post0 = time.monotonic()
        from backend.mesh_metrology import calibrate_and_export_mesh

        calibrate_and_export_mesh(
            raw_out,
            final_out,
            detect_aruco_mat=bool(opts.get("detect_aruco_mat", True)),
        )
        t_post = time.monotonic() - t_post0
        stl_path = final_out / "calibrated_part_mm.stl"
        return EngineRunResult(
            engine=self.name,
            fixture_name=fixture_name,
            stl_path=stl_path,
            stage_timings_s=StageTimings(stage_s=0.0, recon_s=t_recon, post_s=t_post),
            peak_rss_mb=_ru_maxrss_mb(),
            metadata={"detail": detail, "ordering": ordering, "max_image_dim": max_dim},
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
