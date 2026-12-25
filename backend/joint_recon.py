# SPDX-License-Identifier: AGPL-3.0-or-later
"""Joint 2-Pass Masked Reconstruction workspace builder and job runner for OrbitScan Studio.

Pools Pass A and Pass B capture frames into a single strictly-contained reconstruction
workspace so Apple RealityKit Object Capture (with Vision background masking) can solve
both passes in one shared bundle adjustment, eliminating rigid-ICP inter-pass drift.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import inspect
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from backend import process_launcher
from backend.job_runner import HeavyJobRunner, heavy_job_runner
from backend.security import ensure_within_dir

IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff"})
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_DETAIL_LEVELS = frozenset({"preview", "reduced", "medium", "full", "raw"})

JointEngineCallable = Callable[
    [Path, Path, bool, str, Optional[Path]],
    Awaitable[Dict[str, Any]],
]


def _validate_session_id(raw_id: str, label: str = "session_id") -> str:
    clean = str(raw_id or "").strip()
    if (
        not clean
        or ".." in clean
        or "/" in clean
        or "\\" in clean
        or "\x00" in clean
        or not _SAFE_SESSION_ID_RE.fullmatch(clean)
    ):
        raise ValueError(f"Invalid {label}")
    return clean


def _reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}")


def _resolve_session_dir(scans_dir: Path, session_id: str, label: str) -> Path:
    clean = _validate_session_id(session_id, label=label)
    scans_root = Path(scans_dir).resolve()
    raw_dir = scans_root / clean
    _reject_symlink(raw_dir, label)
    sdir = ensure_within_dir(scans_root, raw_dir)
    if not sdir.is_dir() or not (sdir / "session.json").is_file() or (sdir / "session.json").is_symlink():
        raise FileNotFoundError(f"Session '{clean}' not found")
    return sdir


def _collect_safe_frames(session_dir: Path, label: str) -> List[Path]:
    frames_dir_raw = session_dir / "frames"
    _reject_symlink(frames_dir_raw, f"{label} frames directory")
    frames_dir = ensure_within_dir(session_dir, frames_dir_raw)
    if not frames_dir.is_dir():
        return []
    found: List[Path] = []
    for item in sorted(frames_dir.iterdir()):
        if item.is_symlink() or not item.is_file():
            continue
        if item.suffix.lower() not in IMAGE_EXTS:
            continue
        safe_item = ensure_within_dir(frames_dir, item)
        found.append(safe_item)
    return found


def _hardlink_or_copy(src: Path, dst: Path) -> None:
    """Copy or hardlink a regular file inside the workspace (never creates symlinks)."""
    _reject_symlink(src, src.name)
    if dst.is_symlink() or dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def prepare_joint_recon_workspace(
    scans_dir: Path,
    session_id: str,
    pass_b_session_id: str,
    *,
    mask_background: bool = True,
) -> Dict[str, Any]:
    """Validate both passes, refuse symlinks/traversal, and pool Pass A + Pass B frames.

    Returns a dictionary with workspace paths and `joint_recon` metadata ready for
    execution through `heavy_job_runner` + `process_launcher`.
    """
    sid_a = _validate_session_id(session_id, label="session_id")
    sid_b = _validate_session_id(pass_b_session_id, label="pass_b_session_id")
    if sid_a == sid_b:
        raise ValueError("Choose a different session for pass_b_session_id.")

    sdir_a = _resolve_session_dir(scans_dir, sid_a, label="session_id")
    sdir_b = _resolve_session_dir(scans_dir, sid_b, label="pass_b_session_id")

    frames_a = _collect_safe_frames(sdir_a, label="Pass A")
    frames_b = _collect_safe_frames(sdir_b, label="Pass B")
    if not frames_a:
        raise ValueError("Pass A session has no captured photos; capture Pass A frames first or use Dual-Pass Flip Stitch.")
    if not frames_b:
        raise ValueError("Pass B session has no captured photos; capture Pass B frames first or use Dual-Pass Flip Stitch.")

    out_dir_raw = sdir_a / "output"
    _reject_symlink(out_dir_raw, "Pass A output directory")
    out_dir = ensure_within_dir(sdir_a, out_dir_raw)
    out_dir.mkdir(parents=True, exist_ok=True)

    ws_raw = out_dir / "joint_recon_workspace"
    _reject_symlink(ws_raw, "joint reconstruction workspace")
    ws_dir = ensure_within_dir(out_dir, ws_raw)
    if ws_dir.exists():
        shutil.rmtree(ws_dir)
    pooled_dir = ensure_within_dir(ws_dir, ws_dir / "pooled_frames")
    engine_out_dir = ensure_within_dir(ws_dir, ws_dir / "engine_out")
    pooled_dir.mkdir(parents=True, exist_ok=True)
    engine_out_dir.mkdir(parents=True, exist_ok=True)

    pooled_entries: List[Dict[str, Any]] = []
    for pass_tag, src_frames in (("passA", frames_a), ("passB", frames_b)):
        for idx, src_fp in enumerate(src_frames):
            safe_stem = re.sub(r"[^A-Za-z0-9._-]", "_", src_fp.stem)[:64] or f"frame_{idx:04d}"
            ext = src_fp.suffix.lower()
            dst_name = f"{pass_tag}_{idx:04d}_{safe_stem}{ext}"
            dst_fp = ensure_within_dir(pooled_dir, pooled_dir / dst_name)
            _hardlink_or_copy(src_fp, dst_fp)

            has_depth = False
            depth_bin = src_fp.with_name(f"{src_fp.stem}_depth.bin")
            depth_json = src_fp.with_name(f"{src_fp.stem}_depth.json")
            if (
                depth_bin.is_file()
                and not depth_bin.is_symlink()
                and depth_json.is_file()
                and not depth_json.is_symlink()
            ):
                _hardlink_or_copy(depth_bin, ensure_within_dir(pooled_dir, pooled_dir / f"{dst_fp.stem}_depth.bin"))
                _hardlink_or_copy(depth_json, ensure_within_dir(pooled_dir, pooled_dir / f"{dst_fp.stem}_depth.json"))
                has_depth = True

            pooled_entries.append({
                "pass": pass_tag,
                "filename": dst_name,
                "source_filename": src_fp.name,
                "has_depth_sidecar": has_depth,
            })

    manifest = {
        "pass_a_session_id": sid_a,
        "pass_b_session_id": sid_b,
        "mask_background": bool(mask_background),
        "frame_count_a": len(frames_a),
        "frame_count_b": len(frames_b),
        "total_frames": len(frames_a) + len(frames_b),
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "frames": pooled_entries,
    }
    manifest_path = ensure_within_dir(ws_dir, ws_dir / "joint_recon_manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    return {
        "session_dir_a": sdir_a,
        "session_dir_b": sdir_b,
        "output_dir": out_dir,
        "workspace_dir": ws_dir,
        "pooled_frames_dir": pooled_dir,
        "engine_out_dir": engine_out_dir,
        "manifest_path": manifest_path,
        "joint_recon": {
            "pass_a_session_id": sid_a,
            "pass_b_session_id": sid_b,
            "mask_background": bool(mask_background),
            "frame_count_a": len(frames_a),
            "frame_count_b": len(frames_b),
            "total_frames": len(frames_a) + len(frames_b),
            "workspace_rel": ws_dir.relative_to(sdir_a).as_posix(),
        },
    }


_BINARY_FLAG_CACHE: Dict[Tuple[str, int, int], bool] = {}
_MACHO_MAGICS = (
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xfe\xed\xfa\xce",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
)


_MAX_ENGINE_BIN_PROBE_BYTES = 64 * 1024 * 1024  # 64 MB cap before read_bytes()


def _engine_binary_supports_flag(engine_bin: Path, flag: str = "--cad-fast") -> bool:
    """Fast, safe probe checking whether a compiled `orbitscan-engine` binary supports `flag`.

    For compiled Mach-O binaries, inspects the binary string table in <1 ms (cached by
    mtime/size) so older compiled binaries never fail on an unrecognized flag, while
    allowing lightweight script/stub mocks in unit tests to receive the flag cleanly.
    """
    if engine_bin.is_symlink():
        return False
    try:
        st = engine_bin.stat()
    except OSError:
        return False
    if st.st_size > _MAX_ENGINE_BIN_PROBE_BYTES:
        return False
    cache_key = (f"{engine_bin}:{flag}", int(st.st_mtime_ns), int(st.st_size))
    cached = _BINARY_FLAG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        raw = engine_bin.read_bytes()
    except OSError:
        return False
    if len(raw) >= 4 and raw[:4] in _MACHO_MAGICS:
        supported = flag.encode("utf-8") in raw
    else:
        # Script / test stub: check if it explicitly declares flags, or allow by default
        supported = True if (len(raw) == 0 or flag.encode("utf-8") in raw or b"--detail" not in raw) else False
    _BINARY_FLAG_CACHE[cache_key] = supported
    return supported


async def execute_joint_engine(
    pooled_frames_dir: Path,
    engine_out_dir: Path,
    mask_background: bool,
    detail: str,
    engine_bin: Optional[Path] = None,
    *,
    max_image_dim: int = 2048,
    export_usdz: bool = False,
    cad_fast: Optional[bool] = None,
) -> Dict[str, Any]:
    """Run the native RealityKit reconstruction engine via `process_launcher` (mockable in tests)."""
    if engine_bin is None:
        raise FileNotFoundError(
            "Native RealityKit engine binary is unavailable on this host; fall back to Dual-Pass Flip Stitch."
        )
    engine_bin_path = Path(engine_bin)
    _reject_symlink(engine_bin_path, "engine_bin")
    if not engine_bin_path.is_file():
        raise FileNotFoundError(
            "Native RealityKit engine binary is unavailable on this host; fall back to Dual-Pass Flip Stitch."
        )
    detail_clean = str(detail or "medium").strip().lower()
    if detail_clean not in _SAFE_DETAIL_LEVELS:
        detail_clean = "medium"

    cmd = [
        str(engine_bin_path),
        "--input-dir",
        str(pooled_frames_dir),
        "--output-dir",
        str(engine_out_dir),
        "--detail",
        detail_clean,
        "--ordering",
        "unordered",
        "--masking",
        "true" if mask_background else "false",
        "--vision-mask",
        "true" if mask_background else "false",
    ]
    dim_val = int(max_image_dim) if max_image_dim is not None else 0
    if dim_val > 0:
        cmd.extend(["--max-image-dim", str(dim_val)])
    use_cad_fast = (
        bool(cad_fast)
        if cad_fast is not None
        else (not bool(export_usdz) and _engine_binary_supports_flag(engine_bin_path, "--cad-fast"))
    )
    if use_cad_fast and not bool(export_usdz):
        cmd.append("--cad-fast")
    if export_usdz:
        cmd.append("--export-usdz")
    has_depth = any(pooled_frames_dir.glob("*_depth.bin"))
    if has_depth:
        cmd.append("--use-depth-sidecars")

    rc, stdout_b, stderr_b = await process_launcher.run_async_cmd(
        cmd,
        timeout=900.0,
        start_new_session=True,
    )
    if rc != 0:
        err_tail = (stderr_b or stdout_b).decode("utf-8", errors="replace").strip()[-300:]
        raise RuntimeError(f"Joint reconstruction engine exited with code {rc}: {err_tail}")

    return {
        "engine": "realitykit",
        "returncode": rc,
        "output_dir": str(engine_out_dir),
        "max_image_dim": dim_val,
        "cad_fast": bool(use_cad_fast and not export_usdz),
        "export_usdz": bool(export_usdz),
    }


async def run_joint_reconstruction(
    scans_dir: Path,
    session_id: str,
    pass_b_session_id: str,
    *,
    mask_background: bool = True,
    detail: str = "medium",
    engine_bin: Optional[Path] = None,
    runner: Optional[HeavyJobRunner] = None,
    engine_fn: Optional[JointEngineCallable] = None,
    max_image_dim: int = 2048,
    export_usdz: bool = False,
    cad_fast: Optional[bool] = None,
) -> Dict[str, Any]:
    """Prepare the pooled 2-pass workspace and execute joint reconstruction via `heavy_job_runner`."""
    prep = await asyncio.to_thread(
        prepare_joint_recon_workspace,
        scans_dir,
        session_id,
        pass_b_session_id,
        mask_background=mask_background,
    )
    eff_runner = runner or heavy_job_runner
    eff_engine = engine_fn or execute_joint_engine
    job_id = f"joint_recon_{prep['joint_recon']['pass_a_session_id']}"

    async with eff_runner.slot(
        job_id=job_id,
        kind="reconstruction",
        scan_id=prep["joint_recon"]["pass_a_session_id"],
    ):
        sig = inspect.signature(eff_engine)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        opt_kwargs: Dict[str, Any] = {}
        for k, v in (
            ("max_image_dim", max_image_dim),
            ("export_usdz", export_usdz),
            ("cad_fast", cad_fast),
        ):
            if has_var_kw or k in sig.parameters:
                opt_kwargs[k] = v
        engine_result = await eff_engine(
            prep["pooled_frames_dir"],
            prep["engine_out_dir"],
            bool(mask_background),
            detail,
            engine_bin,
            **opt_kwargs,
        )

    meta = {
        **prep["joint_recon"],
        "job_id": job_id,
        "status": "completed",
        "completed_at": datetime.now().isoformat(timespec="seconds"),
        "engine_result": engine_result,
    }
    return {
        "ok": True,
        "job_id": job_id,
        "status": "completed",
        "joint_recon": meta,
    }
