# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan Studio — Single-iPhone Motorized Multi-Angle Precision 3D Scanning Hub.

Provides:
- Local HTTPS FastAPI + WebSocket server for zero-install iOS Safari 48MP capture
- Low-latency WebSocket clock & shutter alignment with motorized ESP32 Lazy Susan
- Real-time optical quality gate (sharpness, specular glare, 6-DoF ArUco pose)
- 1-Phone 4-Ring Multi-Elevation Coverage Radar (Low ~15° · Mid-Low ~30° · Mid-High ~46° · High ~62°)
- Native Apple Silicon RealityKit PhotogrammetrySession & optional COLMAP orchestration
- Automatic Ortho-Mesh ArUco Millimeter Calibration, 2-Pass Flip Stitching & CAD STL export
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
import copy
import functools
import hashlib
import hmac
import importlib
import inspect
import io
import ipaddress
import json
import logging
import math
import os
import re
try:
    import resource
except ImportError:  # pragma: no cover - non-POSIX
    resource = None  # type: ignore[assignment]
import secrets
import shutil
import socket
import subprocess  # noqa: F401 - exposed for unit-test monkeypatching
import sys
import tempfile
import threading
import time
import uuid
import weakref
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Set
import urllib.parse

import qrcode
from fastapi import Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from PIL import Image

from backend.security import (
    SESSION_COOKIE_NAME,
    ensure_within_dir,
    get_api_token,
    get_rig_token,
    load_repo_dotenv,
    make_session_cookie_value,
    make_signed_download_params,
    parse_cors_origins,
    read_upload_limited,
    verify_session_cookie_value,
    verify_signed_download_request,
    verify_token_match,
)
from backend.bonjour import BonjourAdvertiser
from backend import process_launcher
from backend.job_memory_guard import JobMemoryGuard
from backend.part_names import copy_named_after_part, part_slug, project_name, with_part_name
from backend.checkpoints import (
    CHECKPOINT_IDS,
    CHECKPOINT_SPEC_BY_ID,
    CheckpointRequiredError,
    DEFAULT_CHECKPOINTS,
    build_checkpoint_blocked_payload,
    clear_disabled_checkpoint_waits,
    compute_artifact_signature,
    dedupe_pending_actions,
    evaluate_checkpoint_states,
    get_unapproved_gates,
    is_checkpoint_blocking,
    mark_checkpoint_approved,
    normalize_checkpoints_config,
    record_waiting_approval,
    reset_checkpoint,
)
from backend.job_runner import heavy_job_runner, reconcile_on_startup
from backend.schemas import HandoffResponse, SessionResponse
from backend.cad_agent import (
    _require_cad_agent_mutation_gate,
    active_job_ids,
    cancel_jobs_for_scan,
    has_active_job_for_scan,
    router as cad_agent_router,
    set_ws_broadcaster,
)
from backend.cad_agent.prompts import (
    CAD_CONTEXT_FEATURE_FLAGS,
    CAD_CONTEXT_REBUILD_GOALS,
    _normalize_cad_context,
)
from backend.cad_agent.providers import (
    PROVIDER_SPECS,
    _sanitize_model_id,
)
from backend.auth_matrix import (
    MASTER_ONLY_DENIED_DETAIL,
    PAIRED_DEVICE_CAD_EXEC_DENIED_DETAIL,
    RefreshCooldownGuard,
    TIER_LOOPBACK_OR_MASTER,
    TIER_MASTER,
    TIER_PAIRED_DEVICE_CAD_EXEC,
    TIER_PUBLIC,
    is_truthy_refresh_param,
    policy_tier_for_request,
)
from backend.lens_calibration import is_lens_profile_physically_valid
from backend.platter_mask import (
    composite_blurred_exterior_frames,
    generate_platter_cylinder_masks,
    solve_session_joint_aruco_poses,
)
from backend.cad_cleanup import cleanup_scan_for_cad_print
from backend.recon_engine import (
    DEFAULT_PRESET_ID,
    CapturePrestageManager,
    EngineCapabilities,
    LiveMeshBroadcaster,
    LiveVisualHullManager,
    ReconTimings,
    SweepBeaconListener,
    build_live_mesh_response,
    clear_live_mesh_osmb,
    get_host_resources,
    get_recon_preset,
    list_recon_presets,
    load_live_mesh_osmb,
    parse_engine_capabilities,
    recommended_prestage_workers,
    stage_frame_for_recon,
)
from backend import calibration_mat
from backend.calibration_mat import (
    MULTICOLOR_3MF_PRESETS,
    PRESETS,
    XL_PLATTER_WEDGE_COUNT,
    build_xl_multicolor_platter_zip,
    generate_calibration_mat_files,
    generate_center_puck_card_files,
    generate_multicolor_mat_3mf_file,
)
from backend.mesh_preview import (
    build_or_load_viewport_mesh,
    build_viewport_mesh_response,
    compute_stl_etag,
    etag_matches_request,
    prewarm_viewport_mesh_safe,
)
from backend.dual_pass_stitch import stitch_dual_pass_meshes
from backend import extensions
from backend import extensions_advisor
from backend.extensions import (
    parse_inline_query_param,
    router as extensions_router,
    safe_inline_artifact_response,
)
from backend.focus_stack import focus_stack_files
from backend.flip_advisory import assess_flip_recommendation_from_stl
from backend import active_vision_routes
from backend import chat_routes
from backend import chat_stream
from backend import prescan_setup_routes
from backend.hardware_lease import HardwareBusyError, HardwareLeaseManager
from backend import rig_vibration
from backend import geometry_routes
from backend.guides import router as guides_router
from backend.lens_calibration import calibrate_lens_from_mat_images
from backend.mcp_mesh_tools import _CAD_VIEW_ALIGNMENT_VERSION, compute_cad_view_alignment
from backend import mesh_edit_sessions
from backend.mesh_metrology import calibrate_and_export_mesh, rescale_session_mesh
from backend.metrology_pro_engine import check_metrology_pro_tools, run_colmap_metrology_pipeline
from backend import notifier
from backend.notifier import router as notifier_router
from backend.part_models import has_real_size, model_dimensions, pick_part_model
from backend import pipelines
from backend.pipelines import forget_session_runs, router as pipelines_router
from backend.photometric_stereo import process_photometric_stereo_files
from backend.print_kits import (
    detect_local_slicers,
    generate_print_kit_zip,
    generate_single_plate_3mf,
    launch_3mf_in_slicer,
    list_print_kits,
    open_plate_in_local_slicer,
)
from backend.printer_profiles import (
    check_part_fit,
    get_printer_by_id,
    list_printers_payload,
    save_default_printer,
)
from backend.rig_controller import RigController, RigNotHomedError
from backend.rig_pairing import seal_for_rig
from backend.tls_certs import (
    build_reloading_ssl_context,
    cert_public_key_sha256,
    detect_lan_ip,
    detect_network_interfaces,
    ensure_tls_certificate,
    probe_usbmuxd_status,
    read_cert_sans,
)
from backend.vision_pipeline import (
    analyze_frame,
    compute_coverage_radar,
    filter_handheld_frame_outliers,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)


def _format_autoscan_exc(exc: BaseException) -> str:
    msg = str(exc).strip()
    name = type(exc).__name__
    if not msg:
        return name
    return msg if name in msg else f"{name}: {msg}"
_safe_inline_artifact_response = safe_inline_artifact_response
SCANS_DIR = ROOT_DIR / "scans"
_DEFAULT_SCANS_DIR = SCANS_DIR
CALIBRATIONS_DIR = ROOT_DIR / "calibrations"
MATS_DIR = ROOT_DIR / "assets" / "calibration_mats"
CERTS_DIR = ROOT_DIR / ".certs"
FRONTEND_DIR = ROOT_DIR / "frontend"
FRONTEND_ASSETS_DIR = FRONTEND_DIR / "assets"
SWIFT_ENGINE_BIN = ROOT_DIR / "swift-engine" / ".build" / "release" / "orbitscan-engine"
_DEFAULT_SWIFT_ENGINE_BIN = SWIFT_ENGINE_BIN
SWIFT_ENGINE_SRC = ROOT_DIR / "swift-engine" / "Sources" / "OrbitScanEngine" / "main.swift"

_SWIFT_REBUILD_HINT = (
    "Rebuild the Swift engine with `./tools/service/launch_studio.sh` or "
    "`python3 tools/swift_engine_build.py --ensure`."
)


def _is_allowed_swiftpm_release_alias(cur: Path, leaf_path: Path) -> bool:
    """Allow SwiftPM 6.4's own `.build/release -> out/Products/Release` directory alias.

    Still rejects symlinked leaf files, symlinked `.build/`, or any symlink target
    that leaves `.build/` or does not resolve to an existing directory.
    """
    if cur == leaf_path or cur.name != "release" or cur.parent.name != ".build":
        return False
    if cur.parent.is_symlink():
        return False
    try:
        build_res = cur.parent.resolve(strict=True)
        target_res = cur.resolve(strict=True)
    except OSError:
        return False
    return target_res.is_dir() and target_res != build_res and target_res.is_relative_to(build_res)


def _has_symlink_component(path: Path, anchor: Path) -> bool:
    """Return True if `path` or any disallowed ancestor below `anchor` is a symlink."""
    if path.is_symlink():
        return True
    cur = path.parent
    anchor_res = anchor.resolve()
    while True:
        if cur.is_symlink() and not _is_allowed_swiftpm_release_alias(cur, path):
            return True
        if cur == anchor or cur.resolve() == anchor_res or cur.parent == cur:
            break
        cur = cur.parent
    return False


def verify_swift_engine_binary(
    bin_path: Path,
    root_dir: Path = ROOT_DIR,
    *,
    allow_test_scans_dir: Optional[Path] = None,
) -> Path:
    """Verify Swift engine binary containment, symlink safety, and optional build-sidecar SHA-256.

    Never auto-compiles inside an HTTP handler. Raises HTTPException(503) on tampering,
    symlink escape, out-of-root placement, or `orbitscan-engine.build.json` checksum mismatch.
    Gracefully allows binaries without a sidecar when strictly contained and non-symlink.
    """
    cand = Path(bin_path)
    if cand.is_symlink():
        raise HTTPException(
            status_code=503,
            detail=f"Swift photogrammetry engine binary cannot be a symlink. {_SWIFT_REBUILD_HINT}",
        )
    if not cand.exists() or not cand.is_file():
        raise HTTPException(
            status_code=503,
            detail=f"Swift photogrammetry engine binary not built. {_SWIFT_REBUILD_HINT}",
        )

    contained_anchor: Optional[Path] = None
    try:
        ensure_within_dir(root_dir, cand)
        contained_anchor = root_dir
    except ValueError:
        # Allow pytest-monkeypatched mock binaries placed strictly inside a monkeypatched SCANS_DIR
        if (
            allow_test_scans_dir is not None
            and cand != _DEFAULT_SWIFT_ENGINE_BIN
            and allow_test_scans_dir != _DEFAULT_SCANS_DIR
        ):
            try:
                ensure_within_dir(allow_test_scans_dir, cand)
                contained_anchor = allow_test_scans_dir
            except ValueError:
                contained_anchor = None

    if contained_anchor is None or _has_symlink_component(cand, contained_anchor):
        raise HTTPException(
            status_code=503,
            detail=f"Swift photogrammetry engine binary must reside safely inside the repository. {_SWIFT_REBUILD_HINT}",
        )

    sidecar = cand.with_name("orbitscan-engine.build.json")
    if sidecar.is_symlink():
        raise HTTPException(
            status_code=503,
            detail=f"Swift engine build metadata sidecar cannot be a symlink. {_SWIFT_REBUILD_HINT}",
        )
    if sidecar.is_file():
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Swift engine build metadata sidecar is unreadable. {_SWIFT_REBUILD_HINT}",
            ) from exc
        expected_sha = str((meta or {}).get("binary_sha256") or "").strip().lower()
        if not expected_sha:
            raise HTTPException(
                status_code=503,
                detail=f"Swift engine build metadata is missing binary_sha256. {_SWIFT_REBUILD_HINT}",
            )
        actual_sha = hashlib.sha256(cand.read_bytes()).hexdigest().lower()
        if not hmac.compare_digest(actual_sha, expected_sha):
            raise HTTPException(
                status_code=503,
                detail=f"Swift photogrammetry engine binary SHA-256 mismatch against orbitscan-engine.build.json. {_SWIFT_REBUILD_HINT}",
            )
    return cand

SCANS_DIR.mkdir(parents=True, exist_ok=True)
CALIBRATIONS_DIR.mkdir(parents=True, exist_ok=True)
MATS_DIR.mkdir(parents=True, exist_ok=True)


def _now_ms() -> float:
    return time.time() * 1000.0


def _append_connection_log(event: str, **fields: Any) -> None:
    """Append a sanitized connection/WS/auto-scan diagnostic line to `scans/_connection.log`."""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return
    now_iso = datetime.now().isoformat(timespec="seconds")
    parts: List[str] = [now_iso, str(event or "EVENT")]
    for key, val in fields.items():
        if val is None or val == "":
            continue
        clean = re.sub(r"[\r\n\t]+", " ", str(val)).strip()[:120]
        if clean:
            parts.append(f"{key}={clean}")
    try:
        SCANS_DIR.mkdir(parents=True, exist_ok=True)
        with (SCANS_DIR / "_connection.log").open("a", encoding="utf-8") as fh:
            fh.write(" ".join(parts) + "\n")
    except OSError:
        pass


def _ensure_mats_exist() -> None:
    for preset in ("standard", "macro", "xl_450"):
        papers = ("letter", "a4", "poster") if preset == "xl_450" else ("letter", "a4")
        for paper in papers:
            pdf_path = MATS_DIR / f"orbitscan_mat_{preset}_{paper}.pdf"
            if not pdf_path.exists():
                generate_calibration_mat_files(MATS_DIR, preset_name=preset, paper=paper)  # type: ignore[arg-type]
    for paper in ("letter", "a4"):
        puck_pdf = MATS_DIR / f"orbitscan_center_puck_{paper}.pdf"
        if not puck_pdf.exists():
            generate_center_puck_card_files(MATS_DIR, paper=paper)  # type: ignore[arg-type]


ALLOWED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff"})


def _sanitize_token(raw: str, max_len: int = 64) -> str:
    """Restrict form tokens (like pair_id) to safe filename characters."""
    return "".join(ch for ch in str(raw or "") if ch.isalnum() or ch in ("-", "_"))[:max_len]


def _validate_image_extension(filename: Optional[str], default_ext: str = ".jpg") -> str:
    raw = str(filename or "").strip()
    ext = Path(raw).suffix.lower() if raw else ""
    if not ext:
        return default_ext
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported image extension '{ext}'. Allowed: {', '.join(sorted(ALLOWED_IMAGE_EXTS))}",
        )
    return ext


def _validate_safe_filename(filename: str) -> str:
    raw = str(filename or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw or raw.startswith("."):
        raise HTTPException(status_code=400, detail="Invalid filename")
    return raw


def _session_dir(session_id: str) -> Path:
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch in ("-", "_"))
    if not safe or safe != session_id:
        raise HTTPException(status_code=400, detail="Invalid session_id")
    try:
        return ensure_within_dir(SCANS_DIR, SCANS_DIR / safe)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid session_id") from exc


_SESSION_CACHE_LOCK = threading.Lock()
_SESSION_JSON_CACHE: Dict[str, tuple[tuple[int, int, int], Dict[str, Any]]] = {}
_SESSION_SUMMARY_CACHE: Dict[str, tuple[tuple[Any, ...], Dict[str, Any]]] = {}
_SESSION_CACHE_MAX = 96


def _evict_session_cache(session_id: str) -> None:
    with _SESSION_CACHE_LOCK:
        _SESSION_JSON_CACHE.pop(session_id, None)
        _SESSION_SUMMARY_CACHE.pop(session_id, None)


def _load_session_readonly(session_id: str) -> Dict:
    """Stat-validated read-only session.json loader (~15x faster on repeated reads)."""
    sdir = _session_dir(session_id)
    meta_path = sdir / "session.json"
    try:
        st = meta_path.stat()
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Session not found") from exc
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _SESSION_CACHE_LOCK:
        hit = _SESSION_JSON_CACHE.get(session_id)
        if hit is not None and hit[0] == sig:
            return hit[1]
    parsed = json.loads(meta_path.read_text())
    with _SESSION_CACHE_LOCK:
        if len(_SESSION_JSON_CACHE) >= _SESSION_CACHE_MAX:
            _SESSION_JSON_CACHE.pop(next(iter(_SESSION_JSON_CACHE)))
        _SESSION_JSON_CACHE[session_id] = (sig, parsed)
    return parsed


def _load_session(session_id: str) -> Dict:
    sdir = _session_dir(session_id)
    meta_path = sdir / "session.json"
    if not meta_path.exists():
        raise HTTPException(status_code=404, detail="Session not found")
    return json.loads(meta_path.read_text())


def _save_session(session_id: str, data: Dict) -> None:
    sdir = _session_dir(session_id)
    sdir.mkdir(parents=True, exist_ok=True)
    tmp = sdir / f"session.{uuid.uuid4().hex[:8]}.tmp"
    encoded = json.dumps(data, indent=2)
    tmp.write_text(encoded)
    target = sdir / "session.json"
    tmp.replace(target)
    try:
        st = target.stat()
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        with _SESSION_CACHE_LOCK:
            if len(_SESSION_JSON_CACHE) >= _SESSION_CACHE_MAX and session_id not in _SESSION_JSON_CACHE:
                _SESSION_JSON_CACHE.pop(next(iter(_SESSION_JSON_CACHE)))
            _SESSION_JSON_CACHE[session_id] = (sig, json.loads(encoded))
            _SESSION_SUMMARY_CACHE.pop(session_id, None)
    except OSError:
        _evict_session_cache(session_id)


def _make_qr_png(url: str) -> bytes:
    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@functools.lru_cache(maxsize=64)
def _render_qr_png_cached(url: str) -> bytes:
    return _make_qr_png(url)


def _render_qr_png(url: str) -> bytes:
    # Never retain ephemeral single-use pairing codes in the in-memory QR cache.
    if "pair=" in url:
        return _make_qr_png(url)
    return _render_qr_png_cached(url)


def _detect_heic_native_depth(path: Path) -> bool:
    """Return True only if a HEIC/HEIF file actually carries an auxiliary depth image."""
    if path.suffix.lower() not in (".heic", ".heif"):
        return False
    try:
        import pillow_heif

        hf = pillow_heif.open_heif(str(path))
        aux = getattr(hf.info, "get", lambda *_: None)("aux") or {}
        return any("depth" in str(k).lower() for k in aux.keys())
    except Exception:
        return False


_DERIVED_OUTPUT_FILES = (
    "edited_part_mm.stl",
    "print_ready_cad_mm.stl",
    "stitched_full_360_mm.stl",
    "rebuilt_cad_mm.stl",
    "rebuilt_cad_mm.step",
    "rebuilt_cad_mm.3mf",
    "preview.stl",
    "mesh_analysis.json",
    "comparison_views.png",
    "cad_vs_scan_views.png",
    "rebuilt_cad_mm_views.png",
    "scan_only_views.png",
    "agent_handoff.md",
)


def _invalidate_derived_outputs(out_dir: Path, *, keep: tuple[str, ...] = ()) -> List[str]:
    """Delete stale derived meshes/reports whenever the underlying source scan is rescaled, rebuilt, or replaced."""
    removed: List[str] = []
    if not out_dir.is_dir():
        return removed
    keep_set = set(keep)
    for fname in _DERIVED_OUTPUT_FILES:
        if fname in keep_set:
            continue
        p = out_dir / fname
        if p.is_file() or p.is_symlink():
            try:
                p.unlink()
                removed.append(fname)
            except OSError:
                pass
    return removed


def _cad_rebuild_rejected(cad_rebuild: Dict) -> bool:
    """True when the stored CAD attempt did not pass its checks, so nothing may use it as the part.

    A change the user asked for can be accepted with a FAIL grade, because it is meant to differ from the scan.
    """
    if "promoted" in cad_rebuild:
        return not cad_rebuild["promoted"]
    return str((cad_rebuild.get("deviation") or {}).get("grade") or cad_rebuild.get("grade") or "").upper() == "FAIL"


def _compute_pipeline_handoff(session_id: str, data: Dict) -> Dict:
    """Summarize the best current exportable millimeter STL + sharpest reference photos for extension handoff."""
    sdir = _session_dir(session_id)
    out_dir = sdir / "output"
    cad_rb = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else {}
    model = pick_part_model(out_dir, include_cad=not _cad_rebuild_rejected(cad_rb))
    best_stl = None
    if model is not None:
        best_stl = {
            "filename": model.path.name,
            "source": model.source,
            "url": f"/api/sessions/{session_id}/artifacts/{model.path.name}",
            "size_bytes": model.path.stat().st_size,
        }
    dims = model_dimensions(sdir, model.source if model else None, data)

    frames = data.get("frames", [])
    usable = [f for f in frames if f.get("analysis", {}).get("verdict") != "reject"]
    pool = usable if usable else frames
    ranked = sorted(
        pool,
        key=lambda f: (
            int(f.get("analysis", {}).get("quality_score", 0)),
            float(f.get("analysis", {}).get("quality", {}).get("sharpness_global", 0.0)),
        ),
        reverse=True,
    )[:8]

    reference_photos = [
        {
            "id": f.get("id"),
            "filename": f.get("filename"),
            "thumb_url": f.get("thumb_url"),
            "image_url": f.get("image_url"),
            "camera_role": f.get("camera_role"),
            "quality_score": f.get("analysis", {}).get("quality_score"),
        }
        for f in ranked
    ]

    calibrated = bool((data.get("metrology") or {}).get("calibrated", False))
    return {
        "session_id": session_id,
        "session_name": data.get("name"),
        "ready": best_stl is not None,
        "calibrated": calibrated,
        "best_stl": best_stl,
        "dimensions_mm": dims,
        "reference_photos": reference_photos,
        "reference_photo_count": len(reference_photos),
    }


# Camera state a phone may report; phones that don't report it simply lack these keys.
_CAMERA_STATUS_KEYS = (
    "torch_enabled",
    "torch_available",
    "zoom_factor",
    "zoom_stops",
    "truedepth_available",
    "sensor_mode",
    "ae_wb_locked",
    "focus_supported",
    "exposure_bias_supported",
    "focus_position",
    "focus_locked",
    "focus_busy",
    "focus_source",
    "exposure_bias",
    "battery_pct",
    "battery_state",
    "imu_available",
    "imu_source",
)

_FOCUS_SOURCES = frozenset({"auto", "platter", "point", "manual"})
_BATTERY_STATES = frozenset({"charging", "full", "unplugged"})

_CAPTURE_PROFILES = frozenset(
    {
        "standard_rear_1x",
        "close_2x_telephoto",
        "front_truedepth_ir",
        "two_pass_lidar_macro",
        "photometric_4led",
    }
)
_SURFACE_MODES = frozenset({"standard", "smooth_plastic"})
_CANONICAL_DEPTH_SOURCES = frozenset({"truedepth", "lidar", "mvs"})
_PHOTOMETRIC_LED_QUADRANTS = (1, 2, 4, 8)
_PHOTOMETRIC_MIN_FREE_RAM_MB = 3072.0


def _sanitize_short_token(raw: Any, *, max_len: int = 64) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    sv = raw.strip()
    if not sv or len(sv) > max_len:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in sv):
        return None
    return sv


def _normalize_depth_source(raw: Any) -> Optional[str]:
    clean = _sanitize_short_token(raw)
    if clean is None:
        return None
    low = clean.lower()
    return low if low in _CANONICAL_DEPTH_SOURCES else None


def _parse_zoom(raw: Any, low: float, high: float) -> Optional[float]:
    """A zoom factor inside the limits, or None if `raw` is not a finite number."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return round(max(low, min(high, value)), 2) if math.isfinite(value) else None


def _parse_focus_position(raw: Any, *, strict_bounds: bool = True) -> Optional[float | str]:
    """Parse focus lens position: `"auto"` or a finite float in `[0.0, 1.0]`."""
    if isinstance(raw, str):
        return "auto" if raw.strip().lower() == "auto" else None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    if not math.isfinite(value):
        return None
    if strict_bounds:
        return round(value, 4) if 0.0 <= value <= 1.0 else None
    return round(max(0.0, min(1.0, value)), 4)


def _parse_set_focus_command(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Validate Studio → Phone `set_focus` payload (`auto`, `platter`, `point` with x/y, or `[0.0, 1.0]`)."""
    raw = msg.get("focus_position")
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("auto", "platter"):
            return {"type": "set_focus", "focus_position": low}
        if low == "point":
            rx = msg.get("x")
            ry = msg.get("y")
            if (
                isinstance(rx, bool)
                or isinstance(ry, bool)
                or not isinstance(rx, (int, float))
                or not isinstance(ry, (int, float))
            ):
                return None
            try:
                fx = float(rx)
                fy = float(ry)
            except OverflowError:
                return None
            if not (math.isfinite(fx) and math.isfinite(fy) and 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
                return None
            return {
                "type": "set_focus",
                "focus_position": "point",
                "x": round(fx, 4),
                "y": round(fy, 4),
            }
        return None
    focus_pos = _parse_focus_position(raw, strict_bounds=True)
    if focus_pos is None:
        return None
    return {"type": "set_focus", "focus_position": focus_pos}


def _parse_exposure_bias(
    raw: Any,
    *,
    low: float = -2.0,
    high: float = 2.0,
    strict_bounds: bool = True,
) -> Optional[float]:
    """Parse camera exposure bias (EV stops) as a finite float, rejecting booleans and NaN/Inf."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    if not math.isfinite(value):
        return None
    if strict_bounds:
        return round(value, 3) if low <= value <= high else None
    return round(max(low, min(high, value)), 3)


def _parse_battery_pct(raw: Any) -> Optional[int]:
    """Parse phone battery percentage as a strict integer in `[0, 100]`."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    if not math.isfinite(value) or not (0.0 <= value <= 100.0):
        return None
    return int(round(value))


def _update_camera_status(meta: Dict[str, Any], msg: Dict[str, Any]) -> None:
    for key in (
        "torch_enabled",
        "torch_available",
        "truedepth_available",
        "ae_wb_locked",
        "calibration_channel_supported",
        "focus_supported",
        "exposure_bias_supported",
        "focus_locked",
        "focus_busy",
        "imu_available",
    ):
        if isinstance(msg.get(key), bool):
            meta[key] = msg[key]
    imu_source = _sanitize_short_token(msg.get("imu_source"))
    if imu_source is not None:
        meta["imu_source"] = imu_source.lower()
    focus_source = _sanitize_short_token(msg.get("focus_source"))
    if focus_source is not None:
        low_src = focus_source.lower()
        if low_src in _FOCUS_SOURCES:
            meta["focus_source"] = low_src
    sensor_mode = _sanitize_short_token(msg.get("sensor_mode"))
    if sensor_mode is not None:
        meta["sensor_mode"] = sensor_mode
    zoom = _parse_zoom(msg.get("zoom_factor"), 0.25, 20.0)
    if zoom is not None:
        meta["zoom_factor"] = zoom
    focus_pos = _parse_focus_position(msg.get("focus_position"), strict_bounds=False)
    if focus_pos is not None:
        meta["focus_position"] = focus_pos
    ev_bias = _parse_exposure_bias(msg.get("exposure_bias"), low=-4.0, high=4.0, strict_bounds=False)
    if ev_bias is not None:
        meta["exposure_bias"] = ev_bias
    battery_pct = _parse_battery_pct(msg.get("battery_pct"))
    if battery_pct is not None:
        meta["battery_pct"] = battery_pct
    battery_state = _sanitize_short_token(msg.get("battery_state"))
    if battery_state is not None:
        low_batt = battery_state.lower()
        if low_batt in _BATTERY_STATES:
            meta["battery_state"] = low_batt
    stops = msg.get("zoom_stops")
    if isinstance(stops, list):
        parsed = {_parse_zoom(stop, 0.25, 20.0) for stop in stops[:64]} - {None}
        # An empty list means "no zoom", so a list with nothing usable in it must not turn into one.
        if parsed or not stops:
            meta["zoom_stops"] = sorted(parsed)[:8]


class HubState:
    def __init__(self) -> None:
        self.lan_ip: str = detect_lan_ip()
        self.usb_ip: Optional[str] = None
        self.usb_device_connected: bool = False
        self.all_local_ips: List[str] = [self.lan_ip] if self.lan_ip and self.lan_ip != "127.0.0.1" else []
        self.interfaces: List[Dict[str, Any]] = []
        self._net_cache_at: Optional[float] = None
        self._net_refresh_task: Optional[asyncio.Task] = None
        self._fw_probe_cache: Optional[tuple[float, Optional[bool], Optional[bool], Optional[bool], bool]] = None
        self.last_remote_client: Optional[Dict[str, Any]] = None
        self.last_remote_by_transport: Dict[str, Dict[str, Any]] = {}
        self.port: int = int(os.environ.get("ORBITSCAN_PORT", "8443"))
        self.protocol: str = "https"
        # session_id -> set of WebSocket connections with metadata
        self.clients: Dict[str, Dict[WebSocket, Dict]] = {}
        # session_id -> monotonic count of disconnected "single" phone sockets (for mid-upload retry detection)
        self.phone_disconnect_seq: Dict[str, int] = {}
        self.active_jobs: Dict[str, Dict] = {}
        self.active_procs: Dict[str, asyncio.subprocess.Process] = {}
        self.active_tasks: Dict[str, asyncio.Task] = {}
        # One entry per running flip stitch, so two on the same scan both count
        self.active_stitches: List[str] = []
        # Bounded read-only cache for backfilled flip recommendations: (session_id, mtime_ns) -> dict
        self.flip_advisory_cache: Dict[tuple[str, int], Dict[str, Any]] = {}
        self.rig = RigController()
        self.hardware_lease = HardwareLeaseManager(broadcaster=self._broadcast_hardware_lease)
        self.auto_scans: Dict[str, Dict] = {}
        self.auto_scan_tasks: Dict[str, asyncio.Task] = {}
        # (session_id, pair_id) -> list of uploaded frame dicts + asyncio.Event waiter
        self.upload_waiters: Dict[tuple[str, str], tuple[asyncio.Event, List[Dict]]] = {}
        # (session_id, pair_id) -> active-vision cad_inspect upload intercept waiter (bypasses session["frames"])
        self.active_vision_inspect_waiters: Dict[tuple[str, str], Dict[str, Any]] = {}
        # (session_id, pair_id) -> AI pre-scan setup probe upload intercept waiter (bypasses session["frames"])
        self.prescan_probe_waiters: Dict[tuple[str, str], Dict[str, Any]] = {}
        # session_id -> running AI pre-scan setup orchestrator task
        self.prescan_setup_tasks: Dict[str, asyncio.Task] = {}
        # (session_id, pair_id) -> event set immediately when iPhone finishes shutter exposure
        self.shutter_waiters: Dict[tuple[str, str], asyncio.Event] = {}
        # session_id -> event set when iPhone completes a remote/auto focus sweep (`focus_complete`)
        self.focus_waiters: Dict[str, asyncio.Event] = {}
        # (session_id, pair_id) -> rig turntable/arm pose captured when fire_shutter was sent
        self.shot_rig_poses: Dict[tuple[str, str], Dict[str, Any]] = {}
        # Active continuous-sweep 100 Hz UDP beacon listeners keyed by session_id
        self.sweep_beacons: Dict[str, SweepBeaconListener] = {}
        # Dedicated non-project AutoRig kinematic calibration runtime state
        self.calibration_state: Dict[str, Any] = {"active": False, "phase": "idle"}
        self.calibration_waiters: Dict[tuple[str, str], tuple[asyncio.Event, List[Dict]]] = {}
        self.calibration_shutter_waiters: Dict[tuple[str, str], asyncio.Event] = {}
        self.calibration_poses: Dict[tuple[str, str], Dict[str, Any]] = {}
        self.calibration_work_dirs: Dict[str, Path] = {}
        self.calibration_active_run_id: Optional[str] = None
        self.calibration_active_mat_preset: str = "standard"
        self.calibration_active_scale_factor: float = 1.0
        self.calibration_stop_requested: bool = False
        # Arm vibration resonance tuning & bounded live IMU buffers (per phone WS)
        self.vibration_state: Dict[str, Any] = {"active": False, "phase": "idle"}
        self.vibration_stop_requested: bool = False
        self.imu_buffers: Dict[str, deque] = {}
        self.imu_last_rx_mono: Dict[str, float] = {}
        self.imu_recording_target: Optional[List[Dict[str, float]]] = None
        self.imu_recording_max_samples: int = 20000
        # Per-(event_loop, session_id) asyncio locks to serialize session.json read-modify-write safely
        # (session_id, upload_id) -> lock held while that upload is processed, so a phone retry never adds a photo twice
        self.upload_id_locks: "weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock]" = weakref.WeakValueDictionary()
        # Sessions whose live camera view is switched on (frames are relayed only while a Studio page is open)
        self.live_view_sessions: Set[str] = set()
        # Newly created projects waiting to reset the connected phone's camera zoom to 1.0x once
        self.pending_zoom_reset_sessions: Set[str] = set()
        self._session_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()
        # Cached Swift engine --check result: (mtime, checked_monotonic, ready)
        self._swift_check_cache: Optional[tuple[float, float, bool]] = None
        # Cached Swift engine --check capabilities: (bin_str, mtime_ns, size, checked_monotonic, EngineCapabilities)
        self._swift_caps_cache: Optional[tuple[str, int, int, float, EngineCapabilities]] = None
        # Capture-time bounded frame pre-staging, live visual hull & live preview mesh broadcaster (Project HyperMesh)
        self.prestage_manager = CapturePrestageManager()
        self.live_hull_manager = LiveVisualHullManager(publish_every_n=2)
        self.live_mesh_broadcaster = LiveMeshBroadcaster(self.broadcast)
        # Connected SSE queues for /api/rig/events
        self.rig_sse_queues: Set[asyncio.Queue] = set()
        self.rig_pair_code: str = ""  # The pairing code on the rig's screen
        self.rig.add_button_listener(self._on_rig_button_event)
        self.rig.add_status_listener(self._on_rig_status_event)

    def refresh_network_state(self, force: bool = False) -> Dict[str, Any]:
        """Refresh active Wi-Fi / Ethernet / USB-C network state with a 2.0s monotonic TTL."""
        now = time.monotonic()
        if not force and self._net_cache_at is not None and (now - self._net_cache_at) < 2.0:
            return {
                "lan_ip": self.lan_ip,
                "usb_ip": self.usb_ip,
                "usb_device_connected": self.usb_device_connected,
                "all_local_ips": list(self.all_local_ips),
                "interfaces": list(self.interfaces),
            }
        net = detect_network_interfaces()
        self.lan_ip = str(net.get("lan_ip") or detect_lan_ip())
        self.usb_ip = net.get("usb_ip")
        self.usb_device_connected = bool(net.get("usb_device_connected", False))
        self.all_local_ips = list(net.get("all_local_ips") or [])
        self.interfaces = list(net.get("interfaces") or [])
        self._net_cache_at = time.monotonic()
        return net

    def _is_self_or_loopback_ip(self, raw_ip: str) -> bool:
        ip = str(raw_ip or "").strip().lower()
        if ip.startswith("::ffff:"):
            ip = ip[7:]
        if not ip or ip in ("127.0.0.1", "::1", "localhost", "testclient"):
            return True
        own_ips = {str(x).strip().lower() for x in self.all_local_ips if x}
        if self.lan_ip:
            own_ips.add(str(self.lan_ip).strip().lower())
        if self.usb_ip:
            own_ips.add(str(self.usb_ip).strip().lower())
        return ip in own_ips

    def _classify_remote_transport(self, remote_ip: str, host_hdr: str = "") -> str:
        ip = remote_ip.strip().lower()
        host_only = _extract_host_without_port(host_hdr) if host_hdr else ""
        if ip.startswith("169.254.") or host_only.startswith("169.254."):
            return "usb"
        if self.usb_ip:
            if host_only == self.usb_ip.lower():
                return "usb"
            usb_parts = self.usb_ip.split(".")
            ip_parts = ip.split(".")
            if len(usb_parts) == 4 and len(ip_parts) == 4 and usb_parts[:3] == ip_parts[:3]:
                return "usb"
        return "wifi"

    def record_remote_client(
        self,
        raw_ip: str,
        path: str = "",
        host_hdr: str = "",
        *,
        persist_log: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Track the latest non-local phone/device that actually reached this Mac (never counts Mac's own IPs)."""
        ip = str(raw_ip or "").strip()
        if ip.lower().startswith("::ffff:"):
            ip = ip[7:]
        if self._is_self_or_loopback_ip(ip):
            return None
        transport = self._classify_remote_transport(ip, host_hdr)
        now_iso = datetime.now().isoformat(timespec="seconds")
        now_ep = time.time()
        prev = self.last_remote_by_transport.get(transport)
        rec = {
            "ip": ip,
            "transport": transport,
            "path": str(path or "")[:120],
            "seen_at": now_iso,
            "seen_epoch": now_ep,
        }
        self.last_remote_client = rec
        self.last_remote_by_transport[transport] = rec
        # Append first contact or periodic (>60s) sightings to persistent scans/_connection.log across restarts
        if persist_log and "PYTEST_CURRENT_TEST" not in os.environ:
            should_log = prev is None or prev.get("ip") != ip or (now_ep - float(prev.get("seen_epoch") or 0)) >= 60.0
            if should_log:
                try:
                    SCANS_DIR.mkdir(parents=True, exist_ok=True)
                    log_path = SCANS_DIR / "_connection.log"
                    with log_path.open("a", encoding="utf-8") as fh:
                        fh.write(f"{now_iso} REMOTE_CLIENT transport={transport} ip={ip} path={rec['path']}\n")
                except OSError:
                    pass
        return rec

    async def _push_rig_sse(self, event_name: str, payload: Dict) -> None:
        msg = (event_name, json.dumps(payload))
        dead: List[asyncio.Queue] = []
        for q in list(self.rig_sse_queues):
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(msg)
            except Exception:
                dead.append(q)
        for q in dead:
            self.rig_sse_queues.discard(q)

    def active_autoscan_session(self) -> Optional[str]:
        """Return session_id if any Auto-Scan is actively running or paused waiting for the next ring."""
        for sid, task in list(self.auto_scan_tasks.items()):
            if task and not task.done():
                return sid
        for sid, st in list(self.auto_scans.items()):
            if isinstance(st, dict) and st.get("status") in ("running", "waiting_for_arm"):
                return sid
        return None

    def active_auto_scan_session(self) -> Optional[str]:
        """Alias for `active_autoscan_session()`."""
        return self.active_autoscan_session()

    async def _broadcast_hardware_lease(
        self,
        session_id: Optional[str],
        payload: Dict[str, Any],
    ) -> None:
        targets = set(self.clients.keys())
        if session_id:
            targets.add(session_id)
        for sid in targets:
            try:
                await self.broadcast(sid, payload)
            except Exception:
                pass

    async def emergency_stop_rig(
        self,
        attempts: int = 3,
        session_id: Optional[str] = None,
        timeout_s: float = 1.8,
    ) -> Dict:
        """Issue emergency rig stop with fast timeout; alert immediately on first failure while retrying."""
        await self.hardware_lease.preempt_estop(session_id=session_id)
        last_exc: Optional[Exception] = None
        alerted = False
        for idx in range(max(1, int(attempts))):
            try:
                stop_params = inspect.signature(self.rig.stop).parameters
                if "timeout_s" in stop_params:
                    st = await self.rig.stop(timeout_s=timeout_s)
                else:
                    st = await self.rig.stop()
                # Clear any prior stop_failed banner/state on successful stop (R3 Item 11)
                had_failure = alerted
                for sid, scan_st in list(self.auto_scans.items()):
                    if isinstance(scan_st, dict) and (session_id is None or sid == session_id):
                        if scan_st.get("stop_failed") or scan_st.get("status") == "stop_failed":
                            had_failure = True
                            scan_st["stop_failed"] = False
                            scan_st["stop_error"] = None
                            scan_st["error"] = None
                            if scan_st.get("status") == "stop_failed":
                                scan_st["status"] = "stopped"
                                _attach_autoscan_resume_context(scan_st)
                                scan_st["message"] = "Rig emergency stop confirmed — halted safely."
                if had_failure:
                    await self._broadcast_stop_recovered(session_id)
                return st
            except Exception as exc:
                last_exc = exc
                if not alerted:
                    alerted = True
                    # Warn operator on the FIRST failure (~1.8 s) rather than waiting 15 s (R3 Item 11)
                    await self._broadcast_stop_failure(_format_autoscan_exc(exc), session_id)
                if idx + 1 < attempts:
                    await asyncio.sleep(0.15)
        assert last_exc is not None
        raise last_exc

    async def _broadcast_stop_recovered(self, session_id: Optional[str] = None) -> None:
        ev = {
            "type": "rig_stop_recovered",
            "session_id": session_id,
            "message": "Rig emergency stop confirmed — halted safely.",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        await self._push_rig_sse("rig_stop_recovered", ev)
        targets = set(self.clients.keys())
        if session_id:
            targets.add(session_id)
        for sid in targets:
            await self.broadcast(sid, ev)

    async def _broadcast_stop_failure(self, err_text: str, session_id: Optional[str] = None) -> None:
        alert = {
            "type": "rig_stop_failed",
            "session_id": session_id,
            "error": err_text,
            "message": "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!",
            "timestamp": datetime.now().isoformat(timespec="seconds"),
        }
        await self._push_rig_sse("rig_stop_failed", alert)
        targets = set(self.clients.keys())
        if session_id:
            targets.add(session_id)
        for sid in targets:
            await self.broadcast(sid, alert)

    def end_rig_pair_code(self) -> None:
        """The code on the rig's screen, if there is one, opens nothing any more."""
        _consume_pair_code(self.rig_pair_code)
        self.rig_pair_code = ""

    async def _show_pairing_code_at_rig(self, request: int) -> None:
        """Someone chose "Pair phone" at the rig. SECURITY.md describes who can do that, and what protects the code."""
        await asyncio.to_thread(self.refresh_network_state)  # The address may have changed since a page was open
        if not self.rig.pairing_allowed:
            await self.rig.answer_pairing_request(request, {"line1": "Allow this first in", "line2": "OrbitScan Studio."})
            return
        host = self.lan_ip if (self.lan_ip and self.lan_ip != "127.0.0.1") else _mdns_hostname()
        page = f"{self.protocol}://{host}:{self.port}/phone"
        self.end_rig_pair_code()  # Only the newest one works
        code, seconds = _create_pair_code() if get_api_token() else ("", int(_PAIR_CODE_TTL_S))
        self.rig_pair_code = code
        try:
            # Without the other addresses of Studio, so that the code stays small. The phone asks for them later.
            link = _append_qr_fragment(page, primary_host=host, pair_code=code, with_alternatives=False)
            key, sealed = seal_for_rig(link, self.rig.pairing_key, request)
            # The rig counts from when it gets the code, and must not show it any longer than it works
            await self.rig.answer_pairing_request(request, {"key": key, "sealed": sealed, "expires_in_s": seconds - 3})
        except Exception:
            _consume_pair_code(code)  # Nobody can see it
            raise

    async def _on_rig_button_event(self, event: Dict) -> None:
        action = str(event.get("action") or "").strip().lower()
        if action == "pair_phone":
            try:
                await self._show_pairing_code_at_rig(event["seq"])
            except Exception as exc:
                logger.warning("The rig did not take the answer to its pairing request: %s", exc)
            return
        # Handle physical start_scan server-side when a Manual Arm scan is paused waiting for the next ring,
        # OR headlessly when zero Studio browser tabs are connected to the open project!
        if action == "start_scan":
            rig_plan = _scan_plan_for_photos(event.get("photos"))
            if rig_plan is not None:
                event["scan_plan"] = rig_plan
            waiting_sid: Optional[str] = None
            for sid, state in list(self.auto_scans.items()):
                if (
                    isinstance(state, dict)
                    and state.get("manual_arm") is True
                    and state.get("status") == "waiting_for_arm"
                ):
                    waiting_sid = sid
                    break
            if waiting_sid is not None:
                try:
                    await _start_manual_arm_ring(waiting_sid)
                    event["handled_by_server"] = True
                    event["handled_action"] = "next_ring"
                    event["session_id"] = waiting_sid
                except Exception as exc:
                    logger.warning("Physical rig button failed to advance Manual Arm ring for %s: %s", waiting_sid, exc)
            elif self.active_autoscan_session() is None:
                target_sid = _open_project_id()
                has_studio_client = bool(
                    target_sid
                    and any(
                        m.get("role") == "studio"
                        for m in self.clients.get(target_sid, {}).values()
                    )
                )
                if target_sid and not has_studio_client:
                    active_recon = hub.active_jobs.get(target_sid)
                    if (
                        isinstance(active_recon, dict)
                        and active_recon.get("status") in ("running", "queued")
                    ) or target_sid in hub.active_stitches:
                        logger.info("Physical rig button skipped headless start for %s: reconstruction/stitch active", target_sid)
                    else:
                        try:
                            target_data = _load_session(target_sid)
                            auto_pl = _normalize_auto_pipeline(target_data.get("auto_pipeline"))
                            btn_scan_payload: Dict[str, Any] = {
                                **(rig_plan or _SCAN_RECIPES[auto_pl["scan_recipe"]]),
                                "auto_reconstruct": True,
                                "detail": auto_pl["recon_detail"],
                            }
                            if auto_pl.get("recon_max_polys", 0) > 0:
                                btn_scan_payload["max_polys"] = auto_pl["recon_max_polys"]
                            await start_auto_scan(
                                target_sid,
                                btn_scan_payload,
                            )
                            event["handled_by_server"] = True
                            event["handled_action"] = "start_scan"
                            event["session_id"] = target_sid
                        except Exception as exc:
                            logger.warning("Physical rig button headless Auto-Scan failed for %s: %s", target_sid, exc)
        # Handle physical emergency abort directly on the server even when ZERO browser tabs are open!
        elif action == "abort_scan":
            affected_sids: List[str] = []
            for sid, state in list(self.auto_scans.items()):
                if isinstance(state, dict) and state.get("status") in ("running", "waiting_for_arm"):
                    was_waiting = state.get("status") == "waiting_for_arm"
                    state["stop_requested"] = True
                    state["next_suggested_deg"] = None
                    if was_waiting:
                        state["status"] = "stopped"
                        _attach_autoscan_resume_context(state)
                        state["message"] = "Physical abort button pressed — Manual Arm scan stopped."
                    else:
                        state["message"] = "Physical abort button pressed — stopping Auto-Scan immediately..."
                    affected_sids.append(sid)
            stop_err: Optional[str] = None
            try:
                await self.emergency_stop_rig(attempts=3, session_id=affected_sids[0] if affected_sids else None)
            except Exception as exc:
                stop_err = str(exc)
                for sid in affected_sids:
                    st_obj = self.auto_scans.get(sid)
                    if isinstance(st_obj, dict):
                        st_obj["stop_failed"] = True
                        st_obj["stop_error"] = stop_err
                        st_obj["status"] = "stop_failed"
                        st_obj["error"] = f"STOP FAILED — CUT POWER IMMEDIATELY: {stop_err}"
                        st_obj["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            rig_st = self.rig.status_dict()
            for sid, state in list(self.auto_scans.items()):
                if isinstance(state, dict) and (state.get("stop_requested") or state.get("stop_failed")):
                    await self.broadcast(sid, {"type": "autoscan_update", "auto_scan": state, "rig": rig_st})
        await self._push_rig_sse("rig_button", event)
        for sid in list(self.clients.keys()):
            await self.broadcast(sid, {"type": "rig_button", "event": event})

    async def _on_rig_status_event(self, st: Dict) -> None:
        await self._push_rig_sse("rig_status", st)
        for sid in list(self.clients.keys()):
            await self.broadcast(sid, {"type": "rig_updated", "rig": st}, roles={"studio"})

    def session_lock(self, session_id: str) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        loop_locks = self._session_locks.get(loop)
        if loop_locks is None:
            loop_locks = {}
            self._session_locks[loop] = loop_locks
        lock = loop_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            loop_locks[session_id] = lock
        return lock

    async def probe_swift_engine_capabilities(self) -> EngineCapabilities:
        """Probe `orbitscan-engine --check` JSON capabilities, cached per binary (mtime_ns, size)."""
        try:
            verify_swift_engine_binary(
                SWIFT_ENGINE_BIN,
                ROOT_DIR,
                allow_test_scans_dir=SCANS_DIR,
            )
        except HTTPException:
            return EngineCapabilities(ready=False)
        try:
            st = SWIFT_ENGINE_BIN.stat()
            cache_key = (str(SWIFT_ENGINE_BIN), int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return EngineCapabilities(ready=False)
        now = time.monotonic()
        cached = self._swift_caps_cache
        if (
            cached is not None
            and cached[0] == cache_key[0]
            and cached[1] == cache_key[1]
            and cached[2] == cache_key[2]
            and (now - cached[3]) < 60.0
        ):
            return cached[4]

        caps = EngineCapabilities(ready=False)
        try:
            proc = await process_launcher.create_async_proc(
                [str(SWIFT_ENGINE_BIN), "--check"],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_b, _stderr_b = await asyncio.wait_for(proc.communicate(), timeout=8.0)
            rc_ok = proc.returncode == 0
            parsed_json: Any = None
            raw_txt = (stdout_b or b"").decode("utf-8", errors="replace").strip()
            for line in reversed(raw_txt.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        parsed_json = json.loads(line)
                        break
                    except ValueError:
                        continue
            caps = parse_engine_capabilities(parsed_json, ready_fallback=rc_ok)
            if not rc_ok and parsed_json is None:
                caps = EngineCapabilities(ready=False)
        except Exception:
            caps = EngineCapabilities(ready=False)

        self._swift_caps_cache = (cache_key[0], cache_key[1], cache_key[2], now, caps)
        self._swift_check_cache = (float(st.st_mtime), now, bool(caps.ready))
        return caps

    async def check_swift_engine_ready(self) -> bool:
        caps = await self.probe_swift_engine_capabilities()
        return bool(caps.ready)

    def connected_devices(self, session_id: str) -> List[Dict]:
        conns = self.clients.get(session_id, {})
        devices = []
        for meta in conns.values():
            if meta.get("role") == "single":
                devices.append({
                    "client_id": meta["client_id"],
                    "role": "single",
                    "device_name": meta.get("device_name", "iPhone"),
                    "rtt_ms": meta.get("rtt_ms"),
                    "clock_offset_ms": meta.get("clock_offset_ms"),
                    "resolution": meta.get("resolution"),
                    "ready": meta.get("ready", False),
                    "supports_live_view": bool(meta.get("supports_live_view")),
                    "supports_continuous_sweep": bool(meta.get("supports_continuous_sweep")),
                    "calibration_channel_supported": bool(meta.get("calibration_channel_supported")),
                    "pending_uploads": int(meta.get("pending_uploads") or 0),
                    **{key: meta[key] for key in _CAMERA_STATUS_KEYS if key in meta},
                })
        return devices

    def find_calibration_phone_ws(self) -> Optional[tuple[str, WebSocket, Dict[str, Any]]]:
        """Locate an active camera phone WebSocket, preferring the dedicated `_rig_calibration` channel."""
        cal_conns = self.clients.get(RIG_CALIBRATION_WS_ID, {})
        for ws, meta in list(cal_conns.items()):
            if meta.get("role") == "single":
                return (RIG_CALIBRATION_WS_ID, ws, meta)
        for sid, conns in list(self.clients.items()):
            if sid == RIG_CALIBRATION_WS_ID:
                continue
            for ws, meta in list(conns.items()):
                if meta.get("role") == "single":
                    return (sid, ws, meta)
        return None

    async def broadcast_rig_calibration_update(self, payload: Dict[str, Any]) -> None:
        """Broadcast live AutoRig calibration progress across all connected Studio & phone WebSockets."""
        msg = json.dumps({"type": "rig_calibration_update", "calibration_run": payload})
        for sid, conns in list(self.clients.items()):
            dead: List[tuple[WebSocket, Dict]] = []
            for ws, meta in list(conns.items()):
                try:
                    await self._send_text_locked(ws, meta, msg, timeout=5.0)
                except Exception:
                    dead.append((ws, meta))
            for ws, meta in dead:
                await self._close_and_evict_ws(sid, ws, meta, code=1011, reason="cal_broadcast_failed")

    async def broadcast_rig_vibration_update(self, payload: Dict[str, Any]) -> None:
        """Broadcast live arm vibration calibration progress across connected Studio WebSockets."""
        msg = json.dumps({"type": "rig_vibration_update", "vibration_run": payload})
        for sid, conns in list(self.clients.items()):
            dead: List[tuple[WebSocket, Dict]] = []
            for ws, meta in list(conns.items()):
                try:
                    await self._send_text_locked(ws, meta, msg, timeout=5.0)
                except Exception:
                    dead.append((ws, meta))
            for ws, meta in dead:
                await self._close_and_evict_ws(sid, ws, meta, code=1011, reason="vib_broadcast_failed")

    async def set_phone_imu_stream(self, enabled: bool, *, rate_hz: int = 100, run_id: str = "") -> int:
        """Ask connected phone capture WebSockets to start/stop streaming high-rate IMU batches."""
        msg = json.dumps({
            "type": "imu_stream_control",
            "enabled": bool(enabled),
            "rate_hz": max(20, min(100, int(rate_hz))),
            "run_id": str(run_id or "")[:64],
        })
        sent = 0
        for _sid, conns in list(self.clients.items()):
            for ws, meta in list(conns.items()):
                if meta.get("role") != "single":
                    continue
                try:
                    await self._send_text_locked(ws, meta, msg, timeout=2.5)
                    sent += 1
                except Exception:
                    pass
        return sent

    def has_live_imu(self, max_age_s: float = 0.8) -> bool:
        now = time.monotonic()
        return any((now - ts) <= max_age_s for ts in list(self.imu_last_rx_mono.values()))

    def get_live_imu_gyro_rms(
        self,
        *,
        window_ms: float = 150.0,
        max_age_s: float = 0.6,
    ) -> tuple[Optional[float], Optional[str]]:
        """Return `(gyro_rms_deg_s, channel)` from the freshest live phone IMU buffer, or `(None, None)`."""
        now = time.monotonic()
        best_key: Optional[str] = None
        best_ts = -1.0
        for key, ts in list(self.imu_last_rx_mono.items()):
            if (now - ts) <= max_age_s and ts > best_ts:
                buf = self.imu_buffers.get(key)
                if buf:
                    best_key = key
                    best_ts = ts
        if best_key is None:
            return None, None
        buf = self.imu_buffers.get(best_key)
        if not buf:
            return None, None
        rms = rig_vibration.compute_window_gyro_rms(list(buf), window_ms=window_ms)
        return rms, best_key

    async def broadcast_devices(self, session_id: str) -> None:
        await self.broadcast(session_id, {
            "type": "devices_updated",
            "devices": self.connected_devices(session_id),
            "live_view": session_id in self.live_view_sessions,
        })

    def upload_id_lock(self, session_id: str, upload_id: str) -> asyncio.Lock:
        key = (session_id, upload_id)
        lock = self.upload_id_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self.upload_id_locks[key] = lock
        return lock

    def studio_addresses(self) -> List[str]:
        """Every base URL a paired phone can use to reach this Studio (USB-C first, then Wi-Fi, then .local)."""
        hosts: List[str] = []
        for host in (self.usb_ip, self.lan_ip, _mdns_hostname()):
            if host and host not in ("127.0.0.1", "localhost") and host not in hosts:
                hosts.append(host)
        return [f"{self.protocol}://{host}:{self.port}" for host in hosts]

    def refresh_network_soon(self, max_age_s: float = 30.0) -> None:
        """Re-check Wi-Fi/USB-C addresses in the background, so phones hear about them with no Studio page open."""
        fresh = self._net_cache_at is not None and time.monotonic() - self._net_cache_at < max_age_s
        if fresh or (self._net_refresh_task is not None and not self._net_refresh_task.done()):
            return
        self._net_refresh_task = asyncio.create_task(asyncio.to_thread(self.refresh_network_state))

    @staticmethod
    async def _send_text_locked(ws: WebSocket, meta: Dict, text: str, *, timeout: float = 8.0) -> None:
        send_lock = meta.get("send_lock")
        if send_lock is None:
            send_lock = asyncio.Lock()
            meta["send_lock"] = send_lock
        async with send_lock:
            await asyncio.wait_for(ws.send_text(text), timeout=timeout)

    def record_phone_disconnect(self, session_id: str, meta: Optional[Dict]) -> None:
        """Increment per-session disconnect counter once per disconnected phone socket."""
        if not isinstance(meta, dict) or meta.get("role") != "single":
            return
        if meta.get("disconnect_seq_counted"):
            return
        meta["disconnect_seq_counted"] = True
        self.phone_disconnect_seq[session_id] = self.phone_disconnect_seq.get(session_id, 0) + 1

    async def _close_and_evict_ws(
        self,
        session_id: str,
        ws: WebSocket,
        meta: Optional[Dict] = None,
        *,
        code: int = 1011,
        reason: str = "",
    ) -> bool:
        """Actively close a broken/replaced socket BEFORE popping it from `self.clients`."""
        target_meta = meta or self.clients.get(session_id, {}).get(ws)
        send_lock = target_meta.get("send_lock") if isinstance(target_meta, dict) else None
        lock_acquired = False
        if send_lock is not None:
            try:
                await asyncio.wait_for(send_lock.acquire(), timeout=0.5)
                lock_acquired = True
            except Exception:
                lock_acquired = False
        try:
            try:
                if reason:
                    await asyncio.wait_for(ws.close(code=code, reason=reason), timeout=1.0)
                else:
                    await asyncio.wait_for(ws.close(code=code), timeout=1.0)
            except TypeError:
                try:
                    await asyncio.wait_for(ws.close(code=code), timeout=1.0)
                except Exception:
                    pass
            except Exception:
                pass
        finally:
            if lock_acquired and send_lock is not None:
                send_lock.release()
        popped = self.clients.get(session_id, {}).pop(ws, None)
        target_meta = popped or target_meta
        if isinstance(target_meta, dict):
            self.record_phone_disconnect(session_id, target_meta)
            live_task = target_meta.get("live_task")
            if live_task is not None:
                live_task.cancel()
            if not target_meta.get("disconnect_logged"):
                target_meta["disconnect_logged"] = True
                _append_connection_log(
                    "WS_DISCONNECT",
                    role=target_meta.get("role", "unknown"),
                    session=session_id,
                    ip=target_meta.get("client_ip", "unknown"),
                    code=code,
                    reason=reason or "send_failed",
                )
        return popped is not None

    async def evict_revoked_device(self, device_id: str) -> List[str]:
        """Immediately close (`code=1008`, reason `"device_revoked"`) all live sockets for a revoked device."""
        matches: List[tuple[str, WebSocket, Dict]] = []
        for sid, conns in list(self.clients.items()):
            for ws, meta in list(conns.items()):
                if meta.get("auth_device_id") == device_id:
                    matches.append((sid, ws, meta))
        affected_sids: List[str] = []
        for sid, ws, meta in matches:
            meta["evicted_code"] = 1008
            meta["evicted_reason"] = "device_revoked"
            await self._close_and_evict_ws(sid, ws, meta, code=1008, reason="device_revoked")
            if sid not in affected_sids:
                affected_sids.append(sid)
        for sid in affected_sids:
            await self.broadcast_devices(sid)
            await self.sync_live_view(sid)
        return affected_sids

    async def evict_duplicate_instance(self, instance_id: str, keep_ws: WebSocket) -> List[str]:
        """Close (`code=4000`, reason `"replaced"`) and evict any older socket with the same `instance_id`."""
        matches: List[tuple[str, WebSocket, Dict]] = []
        for sid, conns in list(self.clients.items()):
            for old_ws, old_meta in list(conns.items()):
                if old_ws is keep_ws:
                    continue
                if old_meta.get("instance_id") == instance_id:
                    matches.append((sid, old_ws, old_meta))
        affected_sids: List[str] = []
        for sid, old_ws, old_meta in matches:
            old_meta["evicted_code"] = 4000
            old_meta["evicted_reason"] = "replaced"
            await self._close_and_evict_ws(sid, old_ws, old_meta, code=4000, reason="replaced")
            if sid not in affected_sids:
                affected_sids.append(sid)
        return affected_sids

    def live_view_active(self, session_id: str) -> bool:
        """Live view runs only when switched on AND someone has the Studio page open to watch it."""
        return session_id in self.live_view_sessions and any(
            meta.get("role") == "studio" for meta in self.clients.get(session_id, {}).values()
        )

    async def sync_live_view(self, session_id: str) -> None:
        """Tell each phone that supports live view to start or stop, only when its instruction changes."""
        active = self.live_view_active(session_id)
        text = json.dumps({"type": "set_live_view", "enabled": active})
        dead: List[tuple[WebSocket, Dict]] = []
        for ws, meta in list(self.clients.get(session_id, {}).items()):
            if not meta.get("supports_live_view") or meta.get("live_view_sent") == active:
                continue
            meta["live_view_sent"] = active
            try:
                await self._send_text_locked(ws, meta, text, timeout=5.0)
            except Exception:
                meta["live_view_sent"] = None
                dead.append((ws, meta))
        evicted = False
        for ws, meta in dead:
            if await self._close_and_evict_ws(session_id, ws, meta, code=1011, reason="sync_live_view_failed"):
                evicted = True
        if evicted and self.clients.get(session_id):
            await self.broadcast_devices(session_id)

    def relay_live_frame(self, session_id: str, frame: bytes) -> None:
        """Hand the newest preview frame to each Studio page. Slow pages skip frames; nothing is queued or saved."""
        for ws, meta in list(self.clients.get(session_id, {}).items()):
            if meta.get("role") != "studio":
                continue
            meta["live_latest"] = frame
            task = meta.get("live_task")
            if task is None or task.done():
                meta["live_task"] = asyncio.create_task(self._send_live_frames(ws, meta))

    @staticmethod
    async def _send_live_frames(ws: WebSocket, meta: Dict) -> None:
        send_lock = meta.get("send_lock")
        if send_lock is None:
            send_lock = asyncio.Lock()
            meta["send_lock"] = send_lock
        while (frame := meta.pop("live_latest", None)) is not None:
            if send_lock.locked():
                return
            try:
                async with send_lock:
                    await asyncio.wait_for(ws.send_bytes(frame), timeout=2.5)
            except Exception:
                return

    async def broadcast(
        self,
        session_id: str,
        payload: Dict,
        roles: Optional[Set[str]] = None,
        *,
        _from_eviction: bool = False,
    ) -> None:
        conns = list(self.clients.get(session_id, {}).items())
        dead: List[tuple[WebSocket, Dict]] = []
        text = json.dumps(payload)

        async def _send_one(ws: WebSocket, meta: Dict) -> None:
            try:
                await self._send_text_locked(ws, meta, text, timeout=5.0)
            except Exception:
                dead.append((ws, meta))

        targets = [(ws, meta) for ws, meta in conns if roles is None or meta.get("role") in roles]
        if targets:
            await asyncio.gather(*(_send_one(ws, meta) for ws, meta in targets))
        evicted = False
        for ws, meta in dead:
            if await self._close_and_evict_ws(session_id, ws, meta, code=1011, reason="broadcast_failed"):
                evicted = True
        if evicted and not _from_eviction:
            if self.clients.get(session_id):
                await self.broadcast(
                    session_id,
                    {
                        "type": "devices_updated",
                        "devices": self.connected_devices(session_id),
                        "live_view": session_id in self.live_view_sessions,
                    },
                    _from_eviction=True,
                )
            await self.sync_live_view(session_id)


hub = HubState()
set_ws_broadcaster(hub.broadcast)
pipelines.set_ws_broadcaster(hub.broadcast)
heavy_job_runner.set_scans_dir_getter(lambda: SCANS_DIR)
hub.rig._names_path_getter = lambda: SCANS_DIR / "_rig_names.json"
hub.rig._state_path_getter = lambda: SCANS_DIR / "_rig_state.json"
bonjour = BonjourAdvertiser()


def _rig_callback_url() -> str:
    return f"{hub.protocol}://{hub.lan_ip}:{hub.port}/api/rig/button-trigger"


async def _broadcast_rig_updated(st: Dict) -> None:
    for sid in list(hub.clients.keys()):
        await hub.broadcast(sid, {"type": "rig_updated", "rig": st})


def _compute_scan_coaching(data: Dict, connected_devices: List[Dict]) -> Dict:
    """Compute a plain-English 1-Phone guided next-step prompt (Low → Mid-Low → Mid-High → High → Build)."""
    frames = data.get("frames", [])
    usable = [f for f in frames if f.get("analysis", {}).get("verdict") != "reject"]
    cov = data.get("coverage") or {}
    low_pct = float(cov.get("coverage_pct_low_el", 0.0))
    mid_low_pct = float(cov.get("coverage_pct_mid_low_el", cov.get("coverage_pct_mid_el", 0.0)))
    mid_high_pct = float(cov.get("coverage_pct_mid_high_el", cov.get("coverage_pct_mid_el", 0.0)))
    high_pct = float(cov.get("coverage_pct_high_el", 0.0))
    metrology = data.get("metrology")
    has_model = bool(metrology)
    frames_with_mat = sum(
        1 for f in frames
        if f.get("analysis", {}).get("pose", {}).get("detected_markers", 0) >= 2
    )
    is_handheld_mode = len(usable) > 0 and frames_with_mat == 0

    if has_model:
        is_cal = bool(isinstance(metrology, dict) and metrology.get("calibrated"))
        cal_method = str(metrology.get("calibration_method") or "") if isinstance(metrology, dict) else ""
        if cal_method == "imported_mesh_native_units":
            return {
                "step": 3,
                "ready_to_build": True,
                "tone": "success",
                "headline": "Imported 3D Mesh Ready (Native Millimeters)",
                "hint": "Inspect your imported mesh on the 10 mm grid, send it straight to AI Mesh → CAD, or use 'Set 1 Known Dimension (mm)' if the file used inches or meters.",
            }
        if is_cal:
            return {
                "step": 3,
                "ready_to_build": True,
                "tone": "success",
                "headline": "Calibrated Millimeter 3D Model Ready",
                "hint": "Inspect your part on the 10 mm grid, use the 3D Caliper tool to verify key dimensions, or download calibrated_part_mm.stl.",
            }
        return {
            "step": 3,
            "ready_to_build": True,
            "tone": "info",
            "headline": "Handheld 3D Model Ready — Set 1 Known Dimension (mm)",
            "hint": "Watertight foreground mesh extracted without an ArUco mat. Enter 1 known dimension in millimeters to lock exact 1:1 CAD scale.",
        }

    if len(usable) == 0:
        if len(connected_devices) == 0:
            return {
                "step": 1,
                "ready_to_build": False,
                "tone": "info",
                "headline": "Connect your iPhone (or import 48MP photos)",
                "hint": "Scan the QR code with your iPhone, or click '+ Import 48MP Photos' to drop photos from AirDrop.",
            }
        return {
            "step": 2,
            "ready_to_build": False,
            "tone": "info",
            "headline": "iPhone connected — start your 360° multi-angle scan!",
            "hint": "Press the physical Start button on your Lazy Susan (or click Start Motorized 360° Scan), or orbit handheld at low, mid, and high angles.",
        }

    if is_handheld_mode:
        if len(usable) < 12:
            return {
                "step": 2,
                "ready_to_build": len(usable) >= 6,
                "tone": "info",
                "headline": f"Handheld Mode (No Mat): {len(usable)} sharp shots captured",
                "hint": "Orbit smoothly 360° around your part at low, mid, and high angles (24–45 shots recommended for crisp watertight geometry).",
            }
        if len(usable) < 24:
            return {
                "step": 2,
                "ready_to_build": True,
                "tone": "info",
                "headline": f"Handheld Mode: {len(usable)} sharp shots — ready to build or add high angles",
                "hint": "Add a few steep top-down shots for crisp details, or click 'Build 3D Model' now and lock mm scale with 1 known dimension.",
            }
        return {
            "step": 3,
            "ready_to_build": True,
            "tone": "success",
            "headline": f"Handheld Mode Ready! {len(usable)} sharp multi-angle shots captured",
            "hint": "Click 'Build 3D Model' for automatic background removal & watertight STL closure, then set 1 known dimension (mm) to lock exact scale.",
        }

    if low_pct < 75.0 and len(usable) < 20:
        return {
            "step": 2,
            "ready_to_build": len(usable) >= 12,
            "tone": "info",
            "headline": f"Pass 1 (Low ~15°): {int(low_pct)}% around 360° ({len(usable)} sharp shots)",
            "hint": "Fill the outer cyan ring around the circle, keeping the perimeter ArUco markers visible.",
        }
    if mid_low_pct < 65.0 and len(usable) < 36:
        return {
            "step": 2,
            "ready_to_build": len(usable) >= 14,
            "tone": "info",
            "headline": f"Pass 2 (Mid-Low ~30°): Raise your iPhone! ({int(mid_low_pct)}% ring 2)",
            "hint": "Tilt up to ~30° and orbit around 360° to fill the amber ring for clean lower sidewalls and bevels.",
        }
    if mid_high_pct < 65.0 and len(usable) < 52:
        return {
            "step": 2,
            "ready_to_build": len(usable) >= 16,
            "tone": "info",
            "headline": f"Pass 3 (Mid-High ~46°): Raise your iPhone! ({int(mid_high_pct)}% ring 3)",
            "hint": "Tilt up to ~46° and orbit around 360° to fill the violet ring for clean upper shoulders and faces.",
        }
    if high_pct < 65.0:
        return {
            "step": 2,
            "ready_to_build": len(usable) >= 16,
            "tone": "warn",
            "headline": f"Pass 4 (High ~62°): Steep top-down ring! ({int(high_pct)}% high ring)",
            "hint": "Tilt up to ~60–65° and orbit around 360° to fill the inner emerald ring for crisp top faces & screw holes.",
        }

    return {
        "step": 3,
        "ready_to_build": True,
        "tone": "success",
        "headline": f"Excellent 4-ring coverage! {len(usable)} sharp locked views ready",
        "hint": "Click 'Build Calibrated Millimeter 3D Model' to run Apple Silicon GPU reconstruction + ArUco metrology.",
    }


MAX_WS_CONNECTIONS = 32
MAX_LIVE_FRAME_BYTES = 512 * 1024
MIN_LIVE_FRAME_INTERVAL_S = 0.05
_UPLOAD_ID_RE = re.compile(r"[A-Za-z0-9-]{8,64}")
_INSTANCE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
MAX_SSE_SUBSCRIBERS = 32
MAX_RIG_DISCOVER_EXTRA_URLS = 16
DEFAULT_REPO_URL = "https://github.com/hone1er/orbitscan-studio"

# Ephemeral single-use QR pairing codes & per-device revocable tokens
_PAIR_CODE_TTL_S = 120.0
_PAIR_CODE_MAX_ACTIVE = 5
_PAIR_EXCHANGE_WINDOW_S = 60.0
_PAIR_EXCHANGE_MAX_FAILS = 5
_PAIR_EXCHANGE_MAX_TRACKED_IPS = 1024
_DEVICE_ID_RE = re.compile(r"^dev_[0-9a-f]{16}$")
_PAIR_CODES_LOCK = threading.Lock()
_PAIR_CODES: Dict[str, float] = {}  # sha256_hex(code) -> monotonic expiry
_PAIR_EXCHANGE_FAILS_LOCK = threading.Lock()
_PAIR_EXCHANGE_FAILS: Dict[str, List[float]] = {}
_PAIRED_DEVICES_LOCK = threading.Lock()
_PAIRED_DEVICES_CACHE: Optional[tuple[Path, tuple[int, int, int], List[Dict[str, Any]]]] = None
_MODEL_REFRESH_COOLDOWN = RefreshCooldownGuard(cooldown_s=8.0, max_keys=256)


def _hash_secret_sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _evict_expired_pair_codes_locked(now: float) -> None:
    expired = [k for k, exp in _PAIR_CODES.items() if exp <= now]
    for k in expired:
        _PAIR_CODES.pop(k, None)


def _create_pair_code(ttl_s: float = _PAIR_CODE_TTL_S) -> tuple[str, int]:
    code = secrets.token_urlsafe(24)
    digest = _hash_secret_sha256(code)
    now = time.monotonic()
    with _PAIR_CODES_LOCK:
        _evict_expired_pair_codes_locked(now)
        while len(_PAIR_CODES) >= _PAIR_CODE_MAX_ACTIVE:
            oldest = min(_PAIR_CODES.items(), key=lambda item: item[1])[0]
            _PAIR_CODES.pop(oldest, None)
        _PAIR_CODES[digest] = now + float(ttl_s)
    return code, int(round(ttl_s))


def _has_active_pair_code(code: Optional[str]) -> bool:
    clean = str(code or "").strip()
    if not clean:
        return False
    digest = _hash_secret_sha256(clean)
    now = time.monotonic()
    with _PAIR_CODES_LOCK:
        _evict_expired_pair_codes_locked(now)
        matched = False
        for key in list(_PAIR_CODES.keys()):
            if hmac.compare_digest(digest, key):
                matched = True
        return matched


def _consume_pair_code(code: Optional[str]) -> bool:
    clean = str(code or "").strip()
    if not clean:
        return False
    digest = _hash_secret_sha256(clean)
    now = time.monotonic()
    with _PAIR_CODES_LOCK:
        _evict_expired_pair_codes_locked(now)
        matched_key: Optional[str] = None
        for key in list(_PAIR_CODES.keys()):
            if hmac.compare_digest(digest, key):
                matched_key = key
        if matched_key is not None:
            _PAIR_CODES.pop(matched_key, None)
            return True
        return False


def _prune_pair_exchange_fails_locked(now: float) -> None:
    cutoff = now - _PAIR_EXCHANGE_WINDOW_S
    expired_ips: List[str] = []
    for key, raw_attempts in list(_PAIR_EXCHANGE_FAILS.items()):
        fresh = [ts for ts in raw_attempts if ts > cutoff]
        if fresh:
            _PAIR_EXCHANGE_FAILS[key] = fresh
        else:
            expired_ips.append(key)
    for key in expired_ips:
        _PAIR_EXCHANGE_FAILS.pop(key, None)
    if len(_PAIR_EXCHANGE_FAILS) > _PAIR_EXCHANGE_MAX_TRACKED_IPS:
        overflow = len(_PAIR_EXCHANGE_FAILS) - _PAIR_EXCHANGE_MAX_TRACKED_IPS
        oldest = sorted(_PAIR_EXCHANGE_FAILS.items(), key=lambda item: item[1][-1])[:overflow]
        for key, _ in oldest:
            _PAIR_EXCHANGE_FAILS.pop(key, None)


def _is_pair_exchange_rate_limited(client_ip: str) -> bool:
    ip = str(client_ip or "unknown").strip() or "unknown"
    now = time.monotonic()
    cutoff = now - _PAIR_EXCHANGE_WINDOW_S
    with _PAIR_EXCHANGE_FAILS_LOCK:
        if len(_PAIR_EXCHANGE_FAILS) > _PAIR_EXCHANGE_MAX_TRACKED_IPS:
            _prune_pair_exchange_fails_locked(now)
        attempts = [ts for ts in _PAIR_EXCHANGE_FAILS.get(ip, []) if ts > cutoff]
        if attempts:
            _PAIR_EXCHANGE_FAILS[ip] = attempts
        else:
            _PAIR_EXCHANGE_FAILS.pop(ip, None)
        return len(attempts) >= _PAIR_EXCHANGE_MAX_FAILS


def _record_pair_exchange_failure(client_ip: str) -> None:
    ip = str(client_ip or "unknown").strip() or "unknown"
    now = time.monotonic()
    cutoff = now - _PAIR_EXCHANGE_WINDOW_S
    with _PAIR_EXCHANGE_FAILS_LOCK:
        attempts = [ts for ts in _PAIR_EXCHANGE_FAILS.get(ip, []) if ts > cutoff]
        attempts.append(now)
        _PAIR_EXCHANGE_FAILS[ip] = attempts
        if len(_PAIR_EXCHANGE_FAILS) > _PAIR_EXCHANGE_MAX_TRACKED_IPS:
            _prune_pair_exchange_fails_locked(now)


def _paired_devices_path() -> Path:
    return CERTS_DIR / "paired_devices.json"


def _load_paired_devices_locked() -> List[Dict[str, Any]]:
    global _PAIRED_DEVICES_CACHE
    path = _paired_devices_path()
    try:
        st = path.stat()
    except OSError:
        _PAIRED_DEVICES_CACHE = None
        return []
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    if _PAIRED_DEVICES_CACHE is not None and _PAIRED_DEVICES_CACHE[0] == path and _PAIRED_DEVICES_CACHE[1] == sig:
        return [dict(item) for item in _PAIRED_DEVICES_CACHE[2]]
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        raw_devices = parsed.get("devices") if isinstance(parsed, dict) else []
        devices = [dict(d) for d in raw_devices if isinstance(d, dict)]
    except Exception:
        devices = []
    _PAIRED_DEVICES_CACHE = (path, sig, [dict(d) for d in devices])
    return devices


def _save_paired_devices_locked(devices: List[Dict[str, Any]]) -> None:
    global _PAIRED_DEVICES_CACHE
    path = _paired_devices_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".paired_devices.{uuid.uuid4().hex[:8]}.tmp"
    encoded = json.dumps({"devices": devices}, indent=2)
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        fh = os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise
    with fh:
        fh.write(encoded)
    _PAIRED_DEVICES_CACHE = None
    tmp_path.replace(path)
    try:
        st = path.stat()
        _PAIRED_DEVICES_CACHE = (path, (st.st_mtime_ns, st.st_size, st.st_ino), [dict(d) for d in devices])
    except OSError:
        _PAIRED_DEVICES_CACHE = None


def _sanitize_paired_device_name(raw: Optional[str]) -> str:
    clean = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or "")).strip()
    clean = re.sub(r"\s+", " ", clean)
    return clean[:64] or "Paired iPhone"


def _lookup_device_token(provided: Optional[str]) -> Optional[str]:
    tok = str(provided or "").strip()
    if not tok.startswith("osd_") or len(tok) < 16:
        return None
    digest = _hash_secret_sha256(tok)
    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
    matched_id: Optional[str] = None
    for dev in devices:
        stored = str(dev.get("token_sha256") or "")
        if len(stored) == 64 and hmac.compare_digest(digest, stored):
            matched_id = str(dev.get("device_id") or "") or None
    return matched_id


def _verify_device_token(provided: Optional[str]) -> bool:
    return _lookup_device_token(provided) is not None


def _make_device_session_cookie(api_token: str, device_id: str) -> str:
    mac = hmac.new(
        api_token.encode("utf-8"),
        f"dev-sess-v2|{device_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"dev.{device_id}.{mac}"


def _verify_device_session_cookie(cookie_val: Optional[str], api_token: str) -> Optional[str]:
    raw = str(cookie_val or "").strip()
    parts = raw.split(".")
    if len(parts) != 3 or parts[0] != "dev":
        return None
    device_id, provided_mac = parts[1], parts[2]
    if not _DEVICE_ID_RE.fullmatch(device_id) or len(provided_mac) != 64:
        return None
    expected_mac = hmac.new(
        api_token.encode("utf-8"),
        f"dev-sess-v2|{device_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(provided_mac, expected_mac):
        return None
    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
    if any(str(d.get("device_id") or "") == device_id for d in devices):
        return device_id
    return None


def _sanitize_instance_id(raw: Optional[str]) -> Optional[str]:
    if raw is None or raw == "":
        return None
    val = str(raw).strip()
    if _INSTANCE_ID_RE.fullmatch(val):
        return val
    return None


async def _fetch_jobs_for_status_watcher() -> List[Dict]:
    """Poll jobs across any live configured extensions for optional status notifications."""
    exts = await extensions.discover_extensions()
    live = [e for e in exts if e.get("connected") and e.get("url")]
    if not live:
        return []
    jobs: List[Dict] = []
    for ext in live:
        try:
            res = await extensions.api_extension_jobs(ext["id"])
            for j in res.get("jobs") or []:
                if isinstance(j, dict):
                    jobs.append(j)
        except Exception:
            continue
    return jobs


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    await asyncio.to_thread(_ensure_mats_exist)
    bg_enabled = (
        os.environ.get("ORBITSCAN_DISABLE_BG_LOOPS") != "1"
        and "PYTEST_CURRENT_TEST" not in os.environ
    )
    startup_reconnect_task: Optional[asyncio.Task[Any]] = None
    memory_guard: Optional[JobMemoryGuard] = None
    if bg_enabled:
        memory_guard = JobMemoryGuard(int(get_host_resources()["ram_total_mb"] * 1024 * 1024))
        memory_guard.start()
        await asyncio.to_thread(reconcile_on_startup, SCANS_DIR)
        hub.rig.load_saved_state()
        notifier.start_status_watcher(_fetch_jobs_for_status_watcher, poll_interval_s=30.0)
        hub.rig.start_monitor(
            studio_callback_url_getter=_rig_callback_url,
            on_reconnected=_broadcast_rig_updated,
        )

        async def _startup_reconnect_rig() -> None:
            try:
                st = await hub.rig.auto_reconnect_saved(
                    studio_callback_url=_rig_callback_url(),
                    timeout_s=2.5,
                )
                if st is not None:
                    await _broadcast_rig_updated(st)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

        startup_reconnect_task = asyncio.create_task(_startup_reconnect_rig(), name="orbitscan-rig-startup-reconnect")
        bonjour.start(
            port=hub.port,
            protocol=hub.protocol,
            version=APP_VERSION,
            auth_required=bool(get_api_token()),
            public_key_sha256=(
                cert_public_key_sha256(CERTS_DIR / "orbitscan.crt")
                if hub.protocol == "https"
                else None
            ),
            hostname=_mdns_hostname(),
        )
    try:
        yield
    finally:
        if startup_reconnect_task is not None and not startup_reconnect_task.done():
            startup_reconnect_task.cancel()
            try:
                await startup_reconnect_task
            except asyncio.CancelledError:
                pass
        if memory_guard is not None:
            await asyncio.to_thread(memory_guard.stop)
        bonjour.stop()
        await hub.rig.stop_monitor()
        await notifier.stop_status_watcher()
        await hub.rig.disconnect()


APP_VERSION = "0.3.0"

app = FastAPI(title="OrbitScan Studio", version=APP_VERSION, lifespan=_lifespan)


@app.exception_handler(CheckpointRequiredError)
async def _checkpoint_required_handler(_request: Request, exc: CheckpointRequiredError) -> JSONResponse:
    return JSONResponse(status_code=409, content=exc.payload)


_cors_origins = parse_cors_origins()
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-OrbitScan-Token"],
    )


def _extract_request_token(request: Request) -> Optional[str]:
    """Extract bearer/header token only (never query string, so secrets stay out of access logs)."""
    hdr = request.headers.get("x-orbitscan-token")
    if hdr:
        return hdr.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def _resolve_request_auth(request: Request, api_token: str) -> tuple[bool, bool, Optional[str]]:
    """Return `(authed, is_master, device_id)`. Fails closed when an explicit token header is invalid."""
    provided = _extract_request_token(request)
    if provided:
        if verify_token_match(provided, api_token):
            return True, True, None
        dev_id = _lookup_device_token(provided)
        if dev_id:
            return True, False, dev_id
        return False, False, None
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_val:
        if verify_session_cookie_value(cookie_val, api_token):
            return True, True, None
        dev_id = _verify_device_session_cookie(cookie_val, api_token)
        if dev_id:
            return True, False, dev_id
    return False, False, None


def _is_authenticated_request(request: Request, api_token: str) -> bool:
    return _resolve_request_auth(request, api_token)[0]


def _is_device_paired(device_id: str) -> bool:
    clean_id = str(device_id or "").strip()
    if not clean_id:
        return False
    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
    return any(str(d.get("device_id") or "") == clean_id for d in devices)


def _device_allows_cad_exec(device_id: Optional[str]) -> bool:
    clean_id = str(device_id or "").strip()
    if not clean_id:
        return False
    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
    for dev in devices:
        if str(dev.get("device_id") or "") == clean_id:
            return dev.get("allow_cad_exec") is True
    return False


def _is_master_only_api_request(path: str, method: str) -> bool:
    """Routes reserved for the Mac master API token (backed by declarative `backend.auth_matrix`)."""
    return policy_tier_for_request(path, method) in (TIER_MASTER, TIER_LOOPBACK_OR_MASTER)


_DRAIN_STATUS_PATH = "/api/ops/drain-status"
_PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-real-ip")


def _is_direct_local_request(request: Request) -> bool:
    """True for a program on this Mac. A proxy also connects from this Mac, so forwarded requests don't count."""
    return _is_loopback_client(request) and not any(h in request.headers for h in _PROXY_HEADERS)


def _offers_login(request: Request) -> bool:
    return (
        any(h in request.headers for h in ("authorization", "x-orbitscan-token"))
        or SESSION_COOKIE_NAME in request.cookies
    )


def _require_master_auth(request: Request) -> None:
    api_token = get_api_token()
    if not api_token:
        return
    authed, is_master, _ = _resolve_request_auth(request, api_token)
    if not authed:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: valid session cookie, X-OrbitScan-Token, or Bearer token required.",
        )
    if not is_master:
        raise HTTPException(
            status_code=403,
            detail="Master Studio API token required for device pairing administration.",
        )


def _is_from_owner(request: Request) -> bool:
    """Not from a paired device. Without an API token everybody on the network counts as the owner."""
    api_token = get_api_token()
    return not api_token or _resolve_request_auth(request, api_token)[1]


def _is_allowed_ws_origin(ws: WebSocket) -> bool:
    """Validate browser WebSocket Origin header to mitigate Cross-Site WebSocket Hijacking (CSWSH)."""
    origin = ws.headers.get("origin")
    if not origin:
        # Native clients (iOS companion, CLI, TestClient) do not send an Origin header.
        return True
    try:
        parsed = urllib.parse.urlparse(origin.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False

    norm_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    allowed_cors = {o.rstrip("/").lower() for o in parse_cors_origins()}
    if norm_origin in allowed_cors:
        return True

    host_hdr = (ws.headers.get("host") or "").strip().lower()
    if not host_hdr:
        return False
    origin_host = parsed.netloc.lower()
    if origin_host == host_hdr:
        return True
    # Normalize explicit default port (:443 for https, :80 for http)
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    origin_port = parsed.port or default_port
    if ":" in host_hdr and not host_hdr.startswith("["):
        req_host, req_port_s = host_hdr.rsplit(":", 1)
        try:
            req_port = int(req_port_s)
        except ValueError:
            return False
    else:
        req_host = host_hdr.strip("[]")
        req_port = default_port
    return (parsed.hostname or "").lower() == req_host and origin_port == req_port


def _is_valid_tcp_port(port_s: str) -> bool:
    if not port_s or not port_s.isascii() or not port_s.isdigit():
        return False
    port_num = int(port_s)
    return 1 <= port_num <= 65535


def _extract_host_without_port(host_hdr: str) -> str:
    raw_in = str(host_hdr or "")
    if not raw_in:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in (" ", "@", "/", "?", "#") for ch in raw_in):
        return ""
    raw = raw_in.lower()
    if raw.startswith("["):
        end = raw.find("]")
        if end <= 1:
            return ""
        inner = raw[1:end]
        rest = raw[end + 1:]
        if rest:
            if not rest.startswith(":") or not _is_valid_tcp_port(rest[1:]):
                return ""
        if "%" in inner:
            addr_part, zone_part = inner.split("%", 1)
            if not zone_part:
                return ""
        else:
            addr_part = inner
        try:
            ipaddress.IPv6Address(addr_part)
        except ValueError:
            return ""
        return addr_part

    if "]" in raw:
        return ""

    colon_count = raw.count(":")
    if colon_count == 0:
        if "%" in raw:
            return ""
        return raw
    if colon_count == 1:
        host_part, port_s = raw.split(":", 1)
        if not host_part or "%" in host_part or not _is_valid_tcp_port(port_s):
            return ""
        return host_part

    # Bare IPv6 literal (with optional %zone)
    if "%" in raw:
        addr_part, zone_part = raw.split("%", 1)
        if not zone_part:
            return ""
    else:
        addr_part = raw
    try:
        ipaddress.IPv6Address(addr_part)
    except ValueError:
        return ""
    return addr_part


def _allowed_hosts_set() -> Set[str]:
    allowed: Set[str] = {
        "localhost",
        "127.0.0.1",
        "::1",
        hub.lan_ip.lower(),
        _mdns_hostname().lower(),
    }
    if hub.usb_ip:
        allowed.add(hub.usb_ip.lower())
    for lip in hub.all_local_ips:
        if lip:
            allowed.add(lip.lower())
    raw_sys_host = socket.gethostname().strip().lower()
    if raw_sys_host:
        allowed.add(raw_sys_host)
    for extra in os.environ.get("ORBITSCAN_ALLOWED_HOSTS", "").split(","):
        clean = _extract_host_without_port(extra.strip())
        if clean:
            allowed.add(clean)
    return allowed


_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")


def _is_cgnat_peer(client_host: str) -> bool:
    """Return True if `client_host` is an RFC 6598 CGNAT / Tailscale overlay IP (100.64.0.0/10)."""
    raw = str(client_host or "").strip()
    if not raw:
        return False
    try:
        ip_obj = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET


def _is_trusted_host(host_hdr: str, client_host: str = "") -> bool:
    """Enforce Host-header allowlist to mitigate DNS rebinding (especially in ORBITSCAN_NO_TLS=1 mode)."""
    hostname = _extract_host_without_port(host_hdr)
    if not hostname:
        return False
    if hostname in ("testserver", "test") and (client_host == "testclient" or "PYTEST_CURRENT_TEST" in os.environ):
        return True
    allowed = _allowed_hosts_set()
    if hostname in allowed:
        return True
    # If an IP literal arrives (e.g. newly plugged USB-C iPhone 172.20.10.x), refresh network interfaces respecting TTL
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return False
    hub.refresh_network_state()
    return hostname in _allowed_hosts_set()


def _normalize_origin_tuple(raw: str) -> Optional[tuple[str, str, int]]:
    """Parse an Origin URL into (scheme, lowercase_host, effective_port)."""
    try:
        parsed = urllib.parse.urlparse(raw.strip())
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").strip().lower()
        if scheme not in ("http", "https") or not host:
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
        return (scheme, host, int(port))
    except ValueError:
        return None


def _configured_cors_origin_tuples() -> Set[tuple[str, str, int]]:
    out: Set[tuple[str, str, int]] = set()
    for raw in os.environ.get("ORBITSCAN_CORS_ORIGINS", "").split(","):
        if not raw.strip():
            continue
        tup = _normalize_origin_tuple(raw)
        if tup is not None:
            out.add(tup)
    return out


def _extract_host_and_port(host_hdr: str, scheme: str) -> tuple[str, int]:
    default_port = 443 if scheme == "https" else 80
    raw = (host_hdr or "").strip()
    if not raw:
        return ("", default_port)
    try:
        parsed = urllib.parse.urlparse(f"{scheme}://{raw}")
        host = (parsed.hostname or "").strip().lower()
        port = parsed.port or default_port
        return (host, int(port))
    except ValueError:
        return (_extract_host_without_port(raw), default_port)


def _is_loopback_client(request: Request) -> bool:
    """True when the direct socket peer is this machine. Never trusts X-Forwarded-For."""
    return (request.client.host if request.client else "") in ("127.0.0.1", "::1", "localhost")


_SIGNED_PLATE_PATH_RE = re.compile(r"/api/printers/kits/[A-Za-z0-9_-]+/plate/\d+\.3mf")


def _is_signed_3mf_download_request(request: Request, api_token: str) -> bool:
    """Accept a signed link for one single-plate `.3mf` download, and for nothing else."""
    if request.method.upper() not in ("GET", "HEAD"):
        return False
    path = request.url.path
    is_kit_plate = _SIGNED_PLATE_PATH_RE.fullmatch(path) is not None
    is_single_mat = (
        path == "/api/calibration-mat/3mf"
        and str(request.query_params.get("plate") or "1").strip().lower() != "all"
    )
    if not (is_kit_plate or is_single_mat):
        return False
    return verify_signed_download_request(api_token, path, list(request.query_params.multi_items()))


@app.middleware("http")
async def security_and_auth_middleware(request: Request, call_next):
    host_hdr = request.headers.get("host", "")
    client_host = (request.client.host if request.client else "") or ""
    if host_hdr and not _is_trusted_host(host_hdr, client_host):
        return JSONResponse(status_code=400, content={"detail": "Invalid Host header"})
    hub.record_remote_client(client_host, request.url.path, host_hdr)

    # Cross-site request forgery (CSRF) protection on all mutating HTTP methods (M6: exact scheme/host/port + CORS allowlist)
    if request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        origin_hdr = (request.headers.get("origin") or "").strip()
        cors_allowed = _configured_cors_origin_tuples()
        origin_tup = _normalize_origin_tuple(origin_hdr) if origin_hdr and origin_hdr.lower() != "null" else None
        explicitly_allowed_cors = origin_tup is not None and origin_tup in cors_allowed

        if not explicitly_allowed_cors:
            if sec_fetch_site == "cross-site":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Cross-site mutating request rejected (Sec-Fetch-Site: cross-site)."},
                )
            if origin_hdr:
                if origin_hdr.lower() == "null" or origin_tup is None:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-site mutating request rejected (invalid or null Origin)."},
                    )
                o_scheme, o_host, o_port = origin_tup
                req_scheme = (request.url.scheme or "http").lower()
                req_host, req_port = _extract_host_and_port(host_hdr, req_scheme)
                origin_ok = _is_trusted_host(o_host, client_host)
                if origin_ok and req_host:
                    same_host = o_host == req_host
                    if not same_host:
                        loopbacks = {"localhost", "127.0.0.1", "::1"}
                        same_host = o_host in loopbacks and req_host in loopbacks
                    same_port = o_port == req_port
                    same_scheme = o_scheme == req_scheme
                    if not (same_host and same_port and same_scheme):
                        origin_ok = False
                if not origin_ok:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Cross-site mutating request rejected (untrusted Origin header)."},
                    )

    path = request.url.path
    # Optional API token authentication (open on local LAN when ORBITSCAN_API_TOKEN is unset)
    api_token = get_api_token()
    if (
        not api_token
        and request.method != "OPTIONS"
        and path.startswith("/api/")
        and path not in ("/api/health", "/api/config/public")
        and _is_cgnat_peer(client_host)
    ):
        resp = JSONResponse(
            status_code=403,
            content={
                "detail": "CGNAT / Tailscale (100.64.0.0/10) peers require ORBITSCAN_API_TOKEN to be set."
            },
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
        return resp
    if api_token and request.method != "OPTIONS" and path.startswith("/api/"):
        policy_tier = policy_tier_for_request(path, request.method)
        # A login that is offered is always checked, so a paired phone is refused on every route to this Mac.
        local_drain_check = (
            policy_tier == TIER_LOOPBACK_OR_MASTER
            and request.method == "GET"
            and _is_direct_local_request(request)
            and not _offers_login(request)
        )
        local_extension_advisor_call = (
            policy_tier == TIER_LOOPBACK_OR_MASTER
            and request.method == "POST"
            and path == "/api/extensions/internal/agent-advise"
            and _is_direct_local_request(request)
            and not _offers_login(request)
            and extensions_advisor.peek_advisor_token(
                request.headers.get("x-orbitscan-advisor-token") or ""
            )
        )
        local_extension_printer_call = (
            policy_tier == TIER_LOOPBACK_OR_MASTER
            and request.method == "POST"
            and path == "/api/extensions/internal/printer-dispatch"
            and _is_direct_local_request(request)
            and not _offers_login(request)
            and extensions_advisor.peek_printer_dispatch_token(
                request.headers.get("x-orbitscan-printer-token") or ""
            )
        )
        if (
            policy_tier != TIER_PUBLIC
            and not local_drain_check
            and not local_extension_advisor_call
            and not local_extension_printer_call
        ):
            allowed, is_master, auth_device_id = _resolve_request_auth(request, api_token)
            if not allowed and path == "/api/rig/button-trigger":
                rig_tok = get_rig_token()
                provided = _extract_request_token(request)
                if rig_tok:
                    if verify_token_match(provided, rig_tok):
                        allowed = True
                elif hub.rig.connected and not hub.rig.is_simulated:
                    peer = ((request.client.host if request.client else "") or "").strip()
                    if peer.startswith("::ffff:"):
                        peer = peer[7:]
                    allowed_rig_peers = set()
                    if hub.rig.ip:
                        allowed_rig_peers.add(str(hub.rig.ip).strip())
                    if hub.rig.url:
                        try:
                            url_host = (urllib.parse.urlparse(hub.rig.url).hostname or "").strip()
                            if url_host:
                                allowed_rig_peers.add(url_host)
                        except ValueError:
                            pass
                    if peer and peer in allowed_rig_peers:
                        allowed = True
                elif not hub.rig.connected and not hub.rig._user_disconnected:
                    if not (hub.rig.saved_ip or hub.rig.saved_url):
                        hub.rig.load_saved_state()
                    peer = ((request.client.host if request.client else "") or "").strip()
                    if peer.startswith("::ffff:"):
                        peer = peer[7:]
                    saved_peers = set()
                    if hub.rig.saved_ip:
                        saved_peers.add(str(hub.rig.saved_ip).strip())
                    if hub.rig.saved_url and not str(hub.rig.saved_url).startswith("mock://"):
                        try:
                            saved_host = (urllib.parse.urlparse(str(hub.rig.saved_url)).hostname or "").strip()
                            if saved_host:
                                saved_peers.add(saved_host)
                        except ValueError:
                            pass
                    if peer and peer in saved_peers:
                        allowed = True
                        request.state.rig_saved_ip_wake = True
            if not allowed and _is_signed_3mf_download_request(request, api_token):
                allowed = True
            if not allowed:
                resp = JSONResponse(
                    status_code=401,
                    content={"detail": "Unauthorized: valid session cookie, X-OrbitScan-Token, or Bearer token required."},
                )
                resp.headers["X-Content-Type-Options"] = "nosniff"
                resp.headers["X-Frame-Options"] = "SAMEORIGIN"
                resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
                return resp
            if not is_master and policy_tier in (TIER_MASTER, TIER_LOOPBACK_OR_MASTER):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": MASTER_ONLY_DENIED_DETAIL},
                )
                resp.headers["X-Content-Type-Options"] = "nosniff"
                resp.headers["X-Frame-Options"] = "SAMEORIGIN"
                resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
                return resp
            if not is_master and policy_tier == TIER_PAIRED_DEVICE_CAD_EXEC and not _device_allows_cad_exec(auth_device_id):
                resp = JSONResponse(
                    status_code=403,
                    content={"detail": PAIRED_DEVICE_CAD_EXEC_DENIED_DETAIL},
                )
                resp.headers["X-Content-Type-Options"] = "nosniff"
                resp.headers["X-Frame-Options"] = "SAMEORIGIN"
                resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
                return resp
            request.state.is_master = is_master
            request.state.auth_device_id = auth_device_id

    if (
        request.method == "GET"
        and path.rstrip("/") == "/api/cad-agent/models"
        and is_truthy_refresh_param(request.query_params.get("refresh"))
    ):
        prov_key = str(request.query_params.get("provider") or "default").strip().lower()[:64]
        cooldown_key = f"{client_host or 'unknown'}:{prov_key}"
        refresh_ok, retry_after = _MODEL_REFRESH_COOLDOWN.check_and_record(cooldown_key)
        if not refresh_ok:
            resp = JSONResponse(
                status_code=429,
                content={
                    "detail": (
                        f"Model refresh cooldown active. Wait {retry_after:.1f}s before forcing another live refresh."
                    )
                },
            )
            resp.headers["Retry-After"] = str(max(1, int(math.ceil(retry_after))))
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["X-Frame-Options"] = "SAMEORIGIN"
            resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            resp.headers["Permissions-Policy"] = "camera=(self), microphone=(), geolocation=()"
            return resp

    response = await call_next(request)
    if "dl_sig" in request.query_params:
        response.headers["Cache-Control"] = "private, no-store"
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    return response


@app.exception_handler(HardwareBusyError)
async def _hardware_busy_exception_handler(_request: Request, exc: HardwareBusyError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "error_code": exc.error_code,
            "current_lease": exc.current_lease,
        },
    )


app.include_router(extensions_router)
app.include_router(guides_router)
app.include_router(pipelines_router)
app.include_router(notifier_router)
app.include_router(cad_agent_router)
mesh_edit_sessions.bind(session_dir=_session_dir, broadcast=hub.broadcast)
app.include_router(mesh_edit_sessions.router)
geometry_routes.bind(
    get_scans_dir=lambda: SCANS_DIR,
    get_swift_engine_bin=lambda: SWIFT_ENGINE_BIN,
    session_dir=_session_dir,
    load_session=_load_session,
    save_session=_save_session,
    session_lock=hub.session_lock,
    broadcast=hub.broadcast,
    resolve_cad_paths=lambda *a, **kw: _resolve_cad_view_alignment_paths(*a, **kw),
    on_scan_changed=mesh_edit_sessions.scan_changed,
)
app.include_router(geometry_routes.router)
active_vision_routes.bind(
    get_hub=lambda: hub,
    get_scans_dir=lambda: SCANS_DIR,
    session_dir=_session_dir,
    load_session=_load_session,
    save_session=_save_session,
    now_ms=_now_ms,
    load_global_rig_calibration=lambda: _load_global_rig_calibration(),
)
app.include_router(active_vision_routes.router)
prescan_setup_routes.configure_context(
    get_hub=lambda: hub,
    get_scans_dir=lambda: SCANS_DIR,
    session_dir=_session_dir,
    load_session=_load_session,
    save_session=_save_session,
    now_ms=_now_ms,
    start_auto_scan=lambda sid, pl: start_auto_scan(sid, pl),
    load_global_rig_calibration=lambda: _load_global_rig_calibration(),
    valid_capture_profiles=_CAPTURE_PROFILES,
)
app.include_router(prescan_setup_routes.router)
chat_stream.bind_broadcaster(hub.broadcast)
chat_stream.bind_session_io(
    load_session=_load_session,
    save_session=_save_session,
    session_lock=hub.session_lock,
)
chat_routes.configure_context(
    get_hub=lambda: hub,
    load_session=_load_session,
    save_session=_save_session,
    approve_checkpoint=lambda sid, gate, pl=None: approve_session_checkpoint(sid, gate, pl),
    reset_checkpoint=lambda sid, gate: reset_session_checkpoint(sid, gate),
    device_allows_cad_exec=_device_allows_cad_exec,
)
app.include_router(chat_routes.router)


@app.get("/api/health")
async def health_check() -> Dict:
    """Lightweight liveness check for OrbitScan Studio."""
    return {"ok": True, "status": "ok", "version": APP_VERSION}


@app.post("/api/auth/session")
async def create_auth_session(
    request: Request,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Response:
    """Exchange a valid ORBITSCAN_API_TOKEN or paired device_token for an HttpOnly SameSite=Strict session cookie."""
    api_token = get_api_token()
    if not api_token:
        return JSONResponse({"ok": True, "auth_required": False})
    token = str((payload or {}).get("token") or "").strip()
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    if verify_token_match(token, api_token):
        cookie_value = make_session_cookie_value(api_token)
    else:
        dev_id = _lookup_device_token(token)
        if not dev_id:
            raise HTTPException(status_code=401, detail="Invalid API token")
        cookie_value = _make_device_session_cookie(api_token, dev_id)
    resp = JSONResponse({"ok": True, "auth_required": True})
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=cookie_value,
        httponly=True,
        samesite="strict",
        secure=is_https,
        path="/",
    )
    return resp


@app.post("/api/auth/logout")
async def clear_auth_session() -> Response:
    """Clear the HttpOnly OrbitScan session cookie."""
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


@app.post("/api/auth/pair-code")
async def create_ephemeral_pair_code(request: Request) -> Dict[str, Any]:
    """Mint a short-lived (120s), single-use pairing code for on-screen session QR codes (master-only)."""
    _require_master_auth(request)
    if not get_api_token():
        return {"auth_required": False, "code": None, "expires_in": 0}
    code, expires_in = _create_pair_code(_PAIR_CODE_TTL_S)
    return {"auth_required": True, "code": code, "expires_in": expires_in}


@app.post("/api/auth/pair-exchange")
async def exchange_ephemeral_pair_code(
    request: Request,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Response:
    """Exchange a single-use QR pair code for a revocable per-device token + HttpOnly session cookie."""
    client_ip = (request.client.host if request.client else "") or "unknown"
    if _is_pair_exchange_rate_limited(client_ip):
        raise HTTPException(
            status_code=429,
            detail="Too many failed pairing attempts. Try again in 60 seconds.",
        )

    body = payload or {}
    code = str(body.get("code") or "").strip()
    valid = _consume_pair_code(code)
    from_rig = valid and code == hub.rig_pair_code
    if not valid or (from_rig and not hub.rig.pairing_allowed):  # Only while that rig is connected and may show codes
        _record_pair_exchange_failure(client_ip)
        raise HTTPException(status_code=401, detail="Invalid or expired pairing code")

    clean_name = _sanitize_paired_device_name(body.get("device_name"))
    device_id = f"dev_{secrets.token_hex(8)}"
    device_token = f"osd_{secrets.token_urlsafe(32)}"
    token_sha256 = _hash_secret_sha256(device_token)
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
        devices.append(
            {
                "device_id": device_id,
                "token_sha256": token_sha256,
                "device_name": clean_name,
                "created_at": created_at,
                "allow_cad_exec": False,
            }
        )
        _save_paired_devices_locked(devices)

    if from_rig:
        _push_rig_lcd("Phone Paired!", "Ready to scan", ttl_s=8.0)
        for sid in list(hub.clients.keys()):
            await hub.broadcast(sid, {"type": "paired_at_rig", "device_name": clean_name}, roles={"studio"})

    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    resp = JSONResponse(
        {
            "ok": True,
            "device_id": device_id,
            "device_token": device_token,
            "device_name": clean_name,
        },
        headers={"Cache-Control": "no-store"},
    )
    api_token = get_api_token()
    if api_token:
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=_make_device_session_cookie(api_token, device_id),
            httponly=True,
            samesite="strict",
            secure=is_https,
            path="/",
        )
    return resp


@app.get("/api/auth/devices")
async def list_paired_devices(request: Request) -> Dict[str, Any]:
    """List paired devices without ever exposing token hashes or secrets (master-only)."""
    _require_master_auth(request)
    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
    return {
        "devices": [
            {
                "device_id": str(d.get("device_id") or ""),
                "device_name": str(d.get("device_name") or "Paired iPhone"),
                "created_at": str(d.get("created_at") or ""),
                "allow_cad_exec": d.get("allow_cad_exec") is True,
            }
            for d in devices
            if d.get("device_id")
        ]
    }


@app.delete("/api/auth/devices/{device_id}")
async def revoke_paired_device(device_id: str, request: Request) -> Dict[str, Any]:
    """Immediately revoke a paired device's token, cookie, and live WebSockets (master-only)."""
    _require_master_auth(request)
    target = str(device_id or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="Invalid device_id")
    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
        remaining = [d for d in devices if str(d.get("device_id") or "") != target]
        if len(remaining) == len(devices):
            raise HTTPException(status_code=404, detail="Paired device not found")
        _save_paired_devices_locked(remaining)
    await hub.evict_revoked_device(target)
    return {"ok": True, "revoked": target}


@app.patch("/api/pairing/devices/{device_id}/capabilities")
async def update_paired_device_capabilities(
    device_id: str,
    request: Request,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Update per-device capability flags (e.g. `allow_cad_exec`) for a paired device (master-only)."""
    _require_master_auth(request)
    target = str(device_id or "").strip()
    if not target or not _DEVICE_ID_RE.fullmatch(target):
        raise HTTPException(status_code=400, detail="Invalid device_id")
    if not isinstance(payload, dict) or "allow_cad_exec" not in payload:
        raise HTTPException(status_code=400, detail="Request body must include boolean 'allow_cad_exec'.")
    extra_keys = sorted(str(k) for k in payload if k != "allow_cad_exec")
    if extra_keys:
        raise HTTPException(status_code=400, detail=f"Unsupported capability field(s): {', '.join(extra_keys)}")
    raw_allow = payload.get("allow_cad_exec")
    if not isinstance(raw_allow, bool):
        raise HTTPException(status_code=400, detail="allow_cad_exec must be a JSON boolean (true or false).")
    with _PAIRED_DEVICES_LOCK:
        devices = _load_paired_devices_locked()
        updated = False
        for dev in devices:
            if str(dev.get("device_id") or "") == target:
                dev["allow_cad_exec"] = raw_allow
                updated = True
                break
        if not updated:
            raise HTTPException(status_code=404, detail="Paired device not found")
        _save_paired_devices_locked(devices)
    return {"ok": True, "device_id": target, "capabilities": {"allow_cad_exec": raw_allow}}


@app.get("/api/config/public")
async def public_config() -> Dict:
    """Safe, unauthenticated public configuration for the OrbitScan Studio UI."""
    repo_url = os.environ.get("ORBITSCAN_REPO_URL", "").strip() or DEFAULT_REPO_URL
    return {
        "project_name": "OrbitScan Studio",
        "version": APP_VERSION,
        "license": "AGPL-3.0-or-later",
        "hardware_license": "CERN-OHL-S-v2",
        "repo_url": repo_url,
        "donation_url": os.environ.get("ORBITSCAN_DONATION_URL", "").strip(),
        "auth_required": bool(get_api_token()),
        "hardware_button_supported": True,
    }


@app.get("/", response_class=HTMLResponse)
async def studio_index() -> HTMLResponse:
    html_path = FRONTEND_DIR / "index.html"
    if not html_path.exists():
        return HTMLResponse("<h1>OrbitScan Studio frontend missing</h1>", status_code=500)
    return HTMLResponse(html_path.read_text())


@app.get("/phone", response_class=HTMLResponse)
async def phone_capture_page() -> HTMLResponse:
    html_path = FRONTEND_DIR / "phone.html"
    if not html_path.exists():
        return HTMLResponse("<h1>OrbitScan Phone UI missing</h1>", status_code=500)
    return HTMLResponse(html_path.read_text())


_SAFE_FRONTEND_ASSET_TYPES: Dict[str, str] = {
    ".svg": "image/svg+xml",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".png": "image/png",
}


def _find_frontend_asset(asset_path: str) -> Optional[Path]:
    """The file for a path under `/assets/`, or None for anything hidden, linked or outside that folder."""
    # Split by hand: PurePosixPath quietly drops "." and empty segments, which must be refused.
    segments = asset_path.split("/")
    if "\\" in asset_path or any(not s or s.startswith(".") for s in segments):
        return None
    path = FRONTEND_ASSETS_DIR
    try:
        for segment in segments:
            path = path / segment
            # Checked before resolving, because a resolved path is never a link itself
            if path.is_symlink():
                return None
        safe = ensure_within_dir(FRONTEND_ASSETS_DIR, path)
        return safe if safe.is_file() else None
    except (OSError, ValueError):
        return None


@app.get("/assets/{asset_path:path}")
async def serve_frontend_asset(asset_path: str) -> FileResponse:
    suffix = Path(asset_path).suffix.lower()
    media_type = _SAFE_FRONTEND_ASSET_TYPES.get(suffix)
    asset = _find_frontend_asset(asset_path) if media_type else None
    if asset is None:
        raise HTTPException(status_code=404, detail="Asset not found")
    if asset_path.startswith("vendor/"):
        cache = "public, max-age=86400"
    elif suffix in (".js", ".mjs"):
        cache = "no-cache"  # our own modules must match the page after an update
    else:
        cache = "public, max-age=300"
    return FileResponse(asset, media_type=media_type, headers={"Cache-Control": cache})


def _swift_engine_stale() -> bool:
    """True when the engine's source is newer than its built program, so it should be built again."""
    try:
        return SWIFT_ENGINE_SRC.stat().st_mtime > SWIFT_ENGINE_BIN.stat().st_mtime
    except OSError:
        return False


def _mdns_hostname() -> str:
    host = socket.gethostname().strip()
    if not host:
        return "localhost"
    return host if host.endswith(".local") else f"{host}.local"


@app.get("/api/system")
async def system_info() -> Dict:
    await asyncio.to_thread(hub.refresh_network_state)
    fw_enabled, stealth_mode, python_fw_allowed, pf_custom_anchors = await asyncio.to_thread(
        _get_cached_firewall_probe, False
    )
    likely_wifi_cause = select_likely_wifi_cause(
        pf_custom_anchors=pf_custom_anchors,
        firewall_enabled=fw_enabled,
        stealth_mode=stealth_mode,
        python_fw_allowed=python_fw_allowed,
        port=hub.port,
    )
    engine_ready = await hub.check_swift_engine_ready()
    base_url = f"{hub.protocol}://{hub.lan_ip}:{hub.port}"
    mdns_host = _mdns_hostname()
    mdns_url = f"{hub.protocol}://{mdns_host}:{hub.port}"
    usb_phone_url = f"{hub.protocol}://{hub.usb_ip}:{hub.port}/phone" if hub.usb_ip else None
    lens_profiles = sorted(p.stem for p in CALIBRATIONS_DIR.glob("*.json"))
    wifi_hotspot_active = bool(hub.lan_ip and hub.lan_ip.startswith("172.20.10."))
    return {
        "server_epoch": time.time(),
        "host_resources": get_host_resources(),
        "swift_engine_stale": _swift_engine_stale(),
        "lan_ip": hub.lan_ip,
        "usb_ip": hub.usb_ip,
        "usb_phone_url": usb_phone_url,
        "usb_device_connected": hub.usb_device_connected,
        "wifi_hotspot_active": wifi_hotspot_active,
        "last_remote_client": hub.last_remote_client,
        "last_remote_by_transport": dict(hub.last_remote_by_transport),
        "phone_reached_over_wifi": "wifi" in hub.last_remote_by_transport,
        "phone_reached_over_usb": "usb" in hub.last_remote_by_transport,
        "firewall_enabled": fw_enabled,
        "stealth_mode": stealth_mode,
        "python_fw_allowed": python_fw_allowed,
        "pf_custom_anchors": pf_custom_anchors,
        "likely_wifi_cause": likely_wifi_cause,
        "all_local_ips": list(hub.all_local_ips),
        "interfaces": list(hub.interfaces),
        "port": hub.port,
        "protocol": hub.protocol,
        "base_url": base_url,
        "mdns_url": mdns_url,
        "bench_phone_url": f"{mdns_url}/phone",
        "bench_phone_ip_url": f"{base_url}/phone",
        "transports": {
            "wifi": {
                "available": bool(hub.lan_ip and hub.lan_ip != "127.0.0.1"),
                "host": hub.lan_ip,
                "phone_url": f"{base_url}/phone",
                "qr_url": "/api/bench-qr?transport=wifi",
            },
            "usb": {
                "available": bool(hub.usb_ip),
                "device_connected": bool(hub.usb_device_connected),
                "host": hub.usb_ip,
                "phone_url": usb_phone_url,
                "qr_url": "/api/bench-qr?transport=usb",
            },
            "mdns": {
                "available": True,
                "host": mdns_host,
                "phone_url": f"{mdns_url}/phone",
                "qr_url": "/api/bench-qr?transport=mdns",
            },
        },
        "swift_engine_ready": engine_ready,
        "swift_engine_path": "swift-engine/.build/release/orbitscan-engine",
        "rig_calibration": _load_global_rig_calibration(),
        "metrology_pro": check_metrology_pro_tools(),
        "lens_profiles": lens_profiles,
        "default_printer": get_printer_by_id(),
        "presets": {k: {"label": v.label, "description": v.description, "part_zone_diameter_mm": v.part_zone_diameter_mm, "caliper_bar_mm": v.caliper_bar_mm} for k, v in PRESETS.items()},
    }


def _probe_tcp_listener(host: str, port: int, timeout_s: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout_s):
            return True
    except OSError:
        return False


def _parse_socketfilterfw_app_allowed(listapps_output: str, executable_paths: List[str]) -> Optional[bool]:
    """Check whether any candidate executable path (or its enclosing .app bundle) is allowed in socketfilterfw."""
    cands = [os.path.normpath(p) for p in executable_paths if p]
    if not cands or not listapps_output:
        return None
    lines = listapps_output.splitlines()
    for idx, line in enumerate(lines):
        m = re.match(r"^\s*\d+\s*:\s*(.+?)\s*$", line)
        if not m:
            continue
        app_path = os.path.normpath(m.group(1).strip())
        matched = any(c == app_path or c.startswith(app_path + os.sep) for c in cands)
        if not matched:
            continue
        state_line = lines[idx + 1].strip().lower() if (idx + 1) < len(lines) else ""
        if "allow incoming" in state_line:
            return True
        if "block incoming" in state_line:
            return False
    return None


def _probe_macos_firewall() -> tuple[Optional[bool], Optional[bool], Optional[bool]]:
    if sys.platform != "darwin":
        return None, None, None
    fw_bin = "/usr/libexec/ApplicationFirewall/socketfilterfw"
    if not Path(fw_bin).exists():
        return None, None, None
    try:
        res = process_launcher.run_cmd(
            [fw_bin, "--getglobalstate", "--getstealthmode"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        out = (res.stdout or "") + "\n" + (res.stderr or "")
        fw_enabled: Optional[bool] = None
        stealth: Optional[bool] = None
        for line in out.splitlines():
            low = line.strip().lower()
            if not low:
                continue
            if "stealth" in low:
                if "is on" in low or "enabled" in low or "state = 1" in low or "state = 2" in low:
                    stealth = True
                elif "is off" in low or "disabled" in low or "state = 0" in low:
                    stealth = False
            elif "firewall" in low or "globalstate" in low or "state =" in low:
                if "is on" in low or "enabled" in low or "state = 1" in low or "state = 2" in low:
                    fw_enabled = True
                elif "is off" in low or "disabled" in low or "state = 0" in low:
                    fw_enabled = False

        python_allowed: Optional[bool] = None
        if fw_enabled is True:
            try:
                apps_res = process_launcher.run_cmd(
                    [fw_bin, "--listapps"],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                )
                apps_out = (apps_res.stdout or "") + "\n" + (apps_res.stderr or "")
                exe_cands = [
                    os.path.abspath(sys.executable),
                    os.path.realpath(sys.executable),
                ]
                # On macOS framework Python builds (Homebrew / python.org), socketfilterfw tracks
                # `<base_prefix>/Resources/Python.app` rather than `<base_prefix>/bin/python3.x`.
                fw_app = Path(sys.base_prefix) / "Resources" / "Python.app"
                if fw_app.exists():
                    exe_cands.extend([os.path.abspath(str(fw_app)), os.path.realpath(str(fw_app))])
                python_allowed = _parse_socketfilterfw_app_allowed(apps_out, list(dict.fromkeys(exe_cands)))
            except Exception:
                python_allowed = None
        return fw_enabled, stealth, python_allowed
    except Exception:
        return None, None, None


def _probe_macos_pf_custom_anchors(pf_conf_path: Path = Path("/etc/pf.conf")) -> bool:
    """Detect non-Apple custom anchors in world-readable /etc/pf.conf without reading anchor contents or leaking names."""
    if sys.platform != "darwin" or not pf_conf_path.is_file():
        return False
    try:
        for raw_line in pf_conf_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            m = re.match(r'^(?:load\s+)?anchor\s+"([^"]+)"', line)
            if m:
                anchor_name = m.group(1).strip()
                if anchor_name and not anchor_name.startswith("com.apple"):
                    return True
    except OSError:
        return False
    return False


def _get_cached_firewall_probe(
    force: bool = False,
) -> tuple[Optional[bool], Optional[bool], Optional[bool], bool]:
    """Cache firewall + pf probe briefly for /api/system polling; always refresh when force=True."""
    now = time.monotonic()
    cached = hub._fw_probe_cache
    if not force and cached is not None and (now - cached[0]) < 20.0:
        return cached[1], cached[2], cached[3], cached[4]
    fw_enabled, stealth_mode, python_fw_allowed = _probe_macos_firewall()
    pf_custom_anchors = _probe_macos_pf_custom_anchors()
    hub._fw_probe_cache = (now, fw_enabled, stealth_mode, python_fw_allowed, pf_custom_anchors)
    return fw_enabled, stealth_mode, python_fw_allowed, pf_custom_anchors


def select_likely_wifi_cause(
    *,
    pf_custom_anchors: bool = False,
    firewall_enabled: Optional[bool] = None,
    stealth_mode: Optional[bool] = None,
    python_fw_allowed: Optional[bool] = None,
    port: int = 8443,
) -> Dict[str, str]:
    """Return ONE most likely Wi-Fi stall cause in strict priority order:
    1. Custom macOS pf anchors
    2. macOS Application Firewall blocking Python (or Stealth Mode on)
    3. Guest / isolated Wi-Fi network
    Always uses tentative wording ("may") and never advises disabling a firewall.
    """
    if pf_custom_anchors:
        return {
            "id": "macos_pf_firewall",
            "title": "Custom macOS packet filter (pf) may block Wi-Fi",
            "summary": (
                f"A custom pf firewall is configured in /etc/pf.conf and may block port {port}. "
                "Turning off the macOS Application Firewall does not affect it."
            ),
            "next_step": (
                f"Allow inbound TCP port {port} from your iPhone in your pf rules "
                f"(for example: pass in quick on en0 inet proto tcp from <phone-ip> to (en0) port {port} flags S/SA keep state), "
                "or switch to USB-C."
            ),
        }
    if stealth_mode is True or (firewall_enabled is True and python_fw_allowed is not True):
        return {
            "id": "macos_firewall",
            "title": "macOS Firewall may block Python on Wi-Fi",
            "summary": (
                f"macOS Firewall or Stealth Mode may block incoming Wi-Fi connections to Python on port {port}."
            ),
            "next_step": (
                "Allow incoming connections for Python in System Settings -> Network -> Firewall "
                "(and turn Stealth Mode off if enabled), or switch to USB-C."
            ),
        }
    return {
        "id": "wifi_client_isolation",
        "title": "Guest or isolated Wi-Fi may block device-to-device traffic",
        "summary": (
            f"Your Wi-Fi network may have Guest mode or AP/Client Isolation enabled, which prevents your iPhone from reaching port {port}."
        ),
        "next_step": (
            "Connect both devices to your main (non-guest) Wi-Fi network or your iPhone's Personal Hotspot, "
            "or switch to USB-C."
        ),
    }


def _busy(ids: List[str]) -> Dict[str, Any]:
    return {"count": len(ids), "ids": sorted(ids)}


@app.get(_DRAIN_STATUS_PATH)
async def drain_status(request: Request) -> Dict[str, Any]:
    """Say whether Studio can be restarted without losing work. Only for this Mac or the master token."""
    api_token = get_api_token()
    # With a token set, the middleware has already turned away everyone else.
    if not api_token and not _is_direct_local_request(request):
        raise HTTPException(status_code=403, detail="Only available on the Studio computer.")

    def running(tasks: Dict[str, asyncio.Task]) -> Set[str]:
        return {sid for sid, task in tasks.items() if task and not task.done()}

    captures = running(hub.auto_scan_tasks) | {
        sid for sid, state in hub.auto_scans.items()
        if isinstance(state, dict) and state.get("status") in ("running", "waiting_for_arm")
    } | {
        sid for sid in hub.clients if any(d["pending_uploads"] > 0 for d in hub.connected_devices(sid))
    }
    reconstructions = running(hub.active_tasks) | {
        sid for sid, job in hub.active_jobs.items() if job.get("status") in ("queued", "running")
    } | {sid for sid, proc in hub.active_procs.items() if proc is not None and proc.returncode is None} | {
        jid.removeprefix("recon_") for jid in heavy_job_runner.active_ids_by_kind("reconstruction")
    }
    stitches = list(
        set(hub.active_stitches)
        | {jid.removeprefix("stitch_") for jid in heavy_job_runner.active_ids_by_kind("stitch")}
    )
    active = {
        "captures": _busy(list(captures)),
        "reconstructions": _busy(list(reconstructions)),
        "stitches": _busy(stitches),
        "cad_jobs": _busy(active_job_ids()),
    }
    return {
        "safe_to_restart": all(group["count"] == 0 for group in active.values()),
        "active": active,
        "server_pid": os.getpid(),
    }


@app.get("/api/network/diagnostics")
async def network_diagnostics() -> Dict[str, Any]:
    """Run non-blocking local listener, TLS SAN, macOS firewall, remote-client, and USB-C diagnostics."""
    await asyncio.to_thread(hub.refresh_network_state, True)

    probe_hosts: List[str] = ["127.0.0.1"]
    for h in (hub.lan_ip, hub.usb_ip):
        if h and h not in probe_hosts:
            probe_hosts.append(h)

    def _run_probes() -> Dict[str, bool]:
        return {h: _probe_tcp_listener(h, hub.port, 0.35) for h in probe_hosts}

    listener_probes = await asyncio.to_thread(_run_probes)
    cert_sans = read_cert_sans(CERTS_DIR / "orbitscan.crt") if hub.protocol == "https" else []
    missing_cert_sans = [
        ip for ip in hub.all_local_ips if cert_sans and ip not in cert_sans
    ]
    fw_enabled, stealth_mode, python_fw_allowed, pf_custom_anchors = await asyncio.to_thread(
        _get_cached_firewall_probe, True
    )
    usbmuxd_available, _ = await asyncio.to_thread(probe_usbmuxd_status)

    phone_reached_wifi = "wifi" in hub.last_remote_by_transport
    phone_reached_usb = "usb" in hub.last_remote_by_transport
    wifi_hotspot_active = bool(hub.lan_ip and hub.lan_ip.startswith("172.20.10."))
    fw_needs_attention = bool(stealth_mode is True or (fw_enabled is True and python_fw_allowed is not True))
    likely_wifi_cause = select_likely_wifi_cause(
        pf_custom_anchors=pf_custom_anchors,
        firewall_enabled=fw_enabled,
        stealth_mode=stealth_mode,
        python_fw_allowed=python_fw_allowed,
        port=hub.port,
    )

    recommendations: List[Dict[str, str]] = []
    if missing_cert_sans:
        recommendations.append(
            {
                "id": "cert_sans_mismatch",
                "severity": "warn",
                "title": "TLS Certificate Missing New Network IP",
                "detail": (
                    f"Restart OrbitScan Studio so the local HTTPS certificate regenerates with SANs for: {', '.join(missing_cert_sans)}."
                ),
            }
        )

    if pf_custom_anchors:
        recommendations.append(
            {
                "id": "macos_pf_firewall",
                "severity": "warn",
                "title": "Custom macOS packet filter (pf) may block Wi-Fi",
                "detail": (
                    f"A custom pf firewall is configured in /etc/pf.conf and may block port {hub.port}. "
                    f"Turning off the macOS Application Firewall does not affect it. "
                    f"Example allow rule: pass in quick on en0 inet proto tcp from <phone-ip> to (en0) port {hub.port} flags S/SA keep state — "
                    f"or use USB-C Direct."
                ),
            }
        )

    if not phone_reached_wifi:
        recommendations.append(
            {
                "id": "no_wifi_phone_yet",
                "severity": "warn",
                "title": "No Phone Has Reached This Mac Over Wi-Fi Yet",
                "detail": (
                    f"Local listener checks only confirm this Mac is listening on {hub.protocol}://{hub.lan_ip}:{hub.port} — "
                    "they cannot verify inbound reachability from your iPhone. If Safari stalls over Wi-Fi, check the primary cause above or switch to USB-C Direct."
                ),
            }
        )

    if fw_enabled is True and python_fw_allowed is True and stealth_mode is not True:
        fw_detail = (
            f"macOS Firewall is on, Stealth Mode is off, and the running Python binary is already allowed on port {hub.port}."
        )
    elif fw_needs_attention:
        fw_detail = (
            f"macOS Firewall or Stealth Mode may block incoming Wi-Fi connections to Python on port {hub.port}. "
            "Allow incoming connections for Python in System Settings -> Network -> Firewall (and turn Stealth Mode off if enabled)."
        )
    else:
        fw_detail = (
            f"macOS Firewall is not blocking the running Python binary on port {hub.port}."
        )

    recommendations.extend([
        {
            "id": "macos_firewall",
            "severity": "warn" if fw_needs_attention else "info",
            "title": "macOS Firewall may block Python on Wi-Fi" if fw_needs_attention else "macOS Application Firewall & Stealth Mode",
            "detail": fw_detail,
        },
        {
            "id": "wifi_client_isolation",
            "severity": "warn" if likely_wifi_cause["id"] == "wifi_client_isolation" else "info",
            "title": "Guest or isolated Wi-Fi may block device-to-device traffic",
            "detail": (
                "Your Wi-Fi network may have Guest mode or AP/Client Isolation enabled, preventing your iPhone from reaching your Mac. "
                "Connect both devices to your main (non-guest) Wi-Fi network or your iPhone's Personal Hotspot, or switch to USB-C Direct."
            ),
        },
        {
            "id": "usb_c_direct",
            "severity": "info" if hub.usb_ip else ("warn" if hub.usb_device_connected else "info"),
            "title": "USB-C Direct Link Fallback (Zero Wi-Fi)",
            "detail": (
                f"USB-C iPhone link is active at {hub.usb_ip} — select 'USB-C Direct' in the QR switcher for direct tethered capture."
                if hub.usb_ip
                else (
                    "iPhone detected over USB-C! Tap 'Trust This Computer' on your iPhone for an automatic 169.254.x.x USB-C Ethernet link, or enable Personal Hotspot (172.20.10.x)."
                    if hub.usb_device_connected
                    else "Plug your iPhone directly into your Mac via USB-C and tap Trust (automatic 169.254.x.x link) or enable Personal Hotspot (172.20.10.x) for a reliable connection even on isolated Wi-Fi."
                )
            ),
        },
    ])

    primary_id = likely_wifi_cause["id"]
    recommendations.sort(key=lambda r: (0 if r["id"] == primary_id else 1))

    return {
        "ok": True,
        "server_epoch": time.time(),
        "wifi_verified": phone_reached_wifi,
        "protocol": hub.protocol,
        "port": hub.port,
        "lan_ip": hub.lan_ip,
        "usb_ip": hub.usb_ip,
        "usb_device_connected": hub.usb_device_connected,
        "wifi_hotspot_active": wifi_hotspot_active,
        "usbmuxd_available": usbmuxd_available,
        "all_local_ips": list(hub.all_local_ips),
        "interfaces": list(hub.interfaces),
        "listener_probes": listener_probes,
        "last_remote_client": hub.last_remote_client,
        "last_remote_by_transport": dict(hub.last_remote_by_transport),
        "phone_reached_over_wifi": phone_reached_wifi,
        "phone_reached_over_usb": phone_reached_usb,
        "cert_sans": cert_sans,
        "missing_cert_sans": missing_cert_sans,
        "firewall_enabled": fw_enabled,
        "stealth_mode": stealth_mode,
        "python_fw_allowed": python_fw_allowed,
        "pf_custom_anchors": pf_custom_anchors,
        "likely_wifi_cause": likely_wifi_cause,
        "primary_recommendation_id": primary_id,
        "recommendations": recommendations,
    }


@app.get("/api/printers")
async def get_printers() -> Dict:
    """List curated popular 3D printer profiles plus persisted default printer."""
    return list_printers_payload()


@app.post("/api/printers/default")
async def set_default_printer(payload: Dict) -> Dict:
    """Persist the user's default target 3D printer (including optional custom build volume)."""
    printer_id = str(payload.get("printer_id") or "").strip()
    if not printer_id:
        raise HTTPException(status_code=400, detail="printer_id is required")
    try:
        return save_default_printer(printer_id, custom_volume_mm=payload.get("custom_volume_mm"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/printers/connections")
async def get_printer_connections() -> Dict:
    """List saved LAN 3D printer connections (secrets redacted) and detected local slicer CLIs."""
    from backend import printer_bridge

    return await asyncio.to_thread(printer_bridge.list_connections_payload)


@app.post("/api/printers/connections")
async def save_printer_connection(payload: Dict = Body(...)) -> Dict:
    """Create or update a LAN 3D printer connection with 0600 credential storage and SSRF validation."""
    from backend import printer_bridge

    try:
        return await printer_bridge.upsert_connection(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/printers/connections/{conn_id}")
async def remove_printer_connection(conn_id: str) -> Dict:
    """Remove a saved LAN 3D printer connection."""
    from backend import printer_bridge

    try:
        return await asyncio.to_thread(printer_bridge.delete_connection, conn_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/printers/connections/{conn_id}/test")
async def test_printer_connection(conn_id: str) -> Dict:
    """Probe live LAN status (online/idle/temps/progress) for a saved 3D printer connection."""
    from backend import printer_bridge

    conn = printer_bridge.get_connection_raw(conn_id)
    if conn is None:
        raise HTTPException(status_code=404, detail=f"Printer connection '{conn_id}' not found")
    status = await printer_bridge.probe_printer_status(conn)
    refreshed = printer_bridge.get_connection_raw(conn_id) or conn
    return {
        "ok": bool(status.get("connected")),
        "connection": printer_bridge.sanitize_connection_public(refreshed),
        "status": status,
    }


@app.get("/api/printers/filaments")
async def get_synced_printer_filaments(connection_id: Optional[str] = None) -> Dict:
    """Return cached synced printer filaments (AMS, AMS HT, external spool) without network I/O."""
    from backend import printer_bridge

    return await asyncio.to_thread(printer_bridge.list_synced_filaments_payload, connection_id)


@app.post("/api/printers/connections/{conn_id}/sync-filaments")
async def sync_printer_connection_filaments(conn_id: str) -> Dict:
    """Query a saved Bambu LAN printer over MQTT TLS to refresh loaded AMS and external spool filaments."""
    from backend import printer_bridge

    try:
        return await printer_bridge.sync_printer_filaments(conn_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Filament sync failed: {str(exc)[:240]}") from exc


@app.get("/api/sessions/{session_id}/printer/dispatch-status")
async def get_session_printer_dispatch_status(session_id: str) -> Dict:
    """Return active printer summary, per-run auto-print arm state, live gate checklist, and last dispatch."""
    from backend import cad_agent, printer_bridge

    sdir = _session_dir(session_id)
    data = _load_session(session_id)
    conn = printer_bridge.get_active_connection_raw()
    latest_job: Optional[Dict[str, Any]] = None
    cad_ref = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else None
    if cad_ref and cad_ref.get("job_id"):
        latest_job = cad_agent._JOBS.get(str(cad_ref["job_id"]))
    if latest_job is None:
        matches = [
            j for j in cad_agent._JOBS.values()
            if isinstance(j, dict) and str(j.get("scan_id") or "") == session_id
        ]
        if matches:
            latest_job = max(matches, key=lambda j: float(j.get("last_activity_epoch") or 0.0))
    if latest_job is None and cad_ref:
        latest_job = {
            "status": "completed" if cad_ref.get("promoted") else "failed",
            "promoted": bool(cad_ref.get("promoted")),
            "review_passed": bool(cad_ref.get("review_passed", True)),
            "verified_export": bool(cad_ref.get("promoted")),
            "printability": {
                "watertight": cad_ref.get("watertight"),
                "printable": cad_ref.get("printable"),
                "extents_mm": cad_ref.get("dimensions_mm"),
                "fits_build_plate": True,
            },
            "deviation": cad_ref.get("deviation") or {"grade": cad_ref.get("grade")},
        }
    gate_eval = printer_bridge.evaluate_cad_print_gates(data, latest_job, conn, sdir=sdir)
    return {
        "session_id": session_id,
        "connection": printer_bridge.sanitize_connection_public(conn) if conn else None,
        "auto_print_arm": data.get("auto_print_arm") or {"armed": False},
        "last_printer_dispatch": data.get("last_printer_dispatch"),
        "gates": gate_eval["gates"],
        "all_gates_passed": gate_eval["all_gates_passed"],
        "auto_print_eligible": gate_eval["auto_print_eligible"],
        "blocking": gate_eval["blocking"],
        "base_blocking": gate_eval["base_blocking"],
        "auto_print_blocking": gate_eval["auto_print_blocking"],
        "detected_slicers": printer_bridge.detect_slicer_clis(),
    }


@app.post("/api/sessions/{session_id}/printer/arm")
async def arm_session_auto_print(session_id: str, payload: Dict = Body(...)) -> Dict:
    """Set or clear the per-run one-shot Bed Clear & Armed latch for automatic printing."""
    from backend import printer_bridge

    _session_dir(session_id)
    armed = _parse_strict_bool(payload, "armed", False)
    conn_id = str(payload.get("connection_id") or "").strip()
    mode = str(payload.get("mode") or "upload_and_print").strip().lower()
    if mode not in ("upload_only", "upload_and_print"):
        raise HTTPException(status_code=400, detail="mode must be 'upload_only' or 'upload_and_print'")
    conn = printer_bridge.get_active_connection_raw(conn_id or None)
    if armed and conn is None:
        raise HTTPException(status_code=400, detail="Connect a 3D printer before arming auto-print.")
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        if armed and conn is not None:
            arm_state = {
                "armed": True,
                "session_id": session_id,
                "connection_id": str(conn["id"]),
                "connection_name": str(conn["name"]),
                "mode": mode,
                "armed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        else:
            arm_state = {"armed": False, "disarmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        data["auto_print_arm"] = arm_state
        _save_session(session_id, data)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"ok": True, "auto_print_arm": arm_state}


@app.post("/api/sessions/{session_id}/printer/dispatch")
async def dispatch_session_model_to_printer(session_id: str, payload: Dict = Body(default={})) -> Dict:
    """Manually slice (if available) and upload or print a session model to a connected LAN 3D printer."""
    from backend import cad_agent, printer_bridge

    sdir = _session_dir(session_id)
    data = _load_session(session_id)
    conn_id = str(payload.get("connection_id") or "").strip() or None
    start_print = _parse_strict_bool(payload, "start_print", False)
    confirm_bed_clear = _parse_strict_bool(payload, "confirm_bed_clear", False)
    version = str(payload.get("version") or "best").strip().lower()
    filament_slot = str(payload.get("filament_slot") or "").strip() or None
    if version not in ("best", "cad", "scan"):
        raise HTTPException(status_code=400, detail="version must be 'best', 'cad', or 'scan'")
    if start_print and not confirm_bed_clear:
        raise HTTPException(status_code=400, detail="confirm_bed_clear must be true before starting a print.")

    pending_dispatch_action = {
        "kind": "printer_dispatch",
        "auto_triggered": False,
        "conn_id": conn_id,
        "start_print": start_print,
        "confirm_bed_clear": confirm_bed_clear,
        "version": version,
        "filament_slot": filament_slot,
        "label": "Send to 3D Printer" if not start_print else "Start 3D Print",
    }
    prereq_gates = ("print_approval",) if version == "scan" else ("cad_approval", "print_approval")
    unapproved = get_unapproved_gates(data, prereq_gates)
    if unapproved:
        first_gate = unapproved[0]
        if len(unapproved) > 1:
            gate_labels = " & ".join(CHECKPOINT_SPEC_BY_ID[g]["short_label"] for g in unapproved)
            reason = f"Human approval for {gate_labels} is required before sending or starting a print."
        else:
            reason = CHECKPOINT_SPEC_BY_ID[first_gate]["default_block_reason"]
        await _pause_at_checkpoint(
            session_id,
            first_gate,
            reason=reason,
            pending_action=pending_dispatch_action,
            required_gates=unapproved,
            notify=False,
        )
        raise CheckpointRequiredError(
            build_checkpoint_blocked_payload(
                _load_session(session_id),
                first_gate,
                reason=reason,
                unapproved_gates=unapproved,
            )
        )

    latest_job: Optional[Dict[str, Any]] = None
    cad_ref = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else None
    if cad_ref and cad_ref.get("job_id"):
        latest_job = cad_agent._JOBS.get(str(cad_ref["job_id"]))

    try:
        res = await printer_bridge.dispatch_session_to_printer(
            session_id,
            sdir,
            data,
            conn_id=conn_id,
            job=latest_job,
            start_print=start_print,
            auto_triggered=False,
            confirm_bed_clear=confirm_bed_clear,
            version=version,
            filament_slot=filament_slot,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await hub.broadcast(session_id, {"type": "printer_dispatch_updated", "dispatch": res})
    return res


@app.post("/api/printers/check-fit")
async def check_printer_fit(payload: Dict) -> Dict:
    """Evaluate exact 3D flat (0°/90°) and rotated XY diagonal print-bed fit for a scanned part."""
    dims = payload.get("dimensions_mm")
    if dims is None:
        raise HTTPException(status_code=400, detail="dimensions_mm is required")
    try:
        return check_part_fit(
            dims,
            printer_id=payload.get("printer_id"),
            custom_volume_mm=payload.get("custom_volume_mm"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/printers/kits")
async def get_printer_kits(
    printer_id: Optional[str] = Query(None),
    bed_x_mm: Optional[float] = Query(None),
    bed_y_mm: Optional[float] = Query(None),
    bed_z_mm: Optional[float] = Query(None),
    multicolor_platter: bool = Query(False),
) -> Dict:
    """List ready-to-print multi-plate .3mf kits dynamically packed for the selected 3D printer."""
    try:
        return await asyncio.to_thread(
            list_print_kits,
            printer_id=printer_id,
            bed_x_mm=bed_x_mm,
            bed_y_mm=bed_y_mm,
            bed_z_mm=bed_z_mm,
            multicolor_platter=multicolor_platter,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/printers/kits/{variant_id}/plate/{plate_num}.3mf")
async def download_printer_kit_plate(
    variant_id: str,
    plate_num: int,
    printer_id: Optional[str] = Query(None),
    bed_x_mm: Optional[float] = Query(None),
    bed_y_mm: Optional[float] = Query(None),
    bed_z_mm: Optional[float] = Query(None),
    multicolor_platter: bool = Query(False),
) -> Response:
    """Stream a single pre-arranged multi-object .3mf build plate for the chosen hardware variant."""
    try:
        filename, raw = await asyncio.to_thread(
            generate_single_plate_3mf,
            variant_id,
            plate_num,
            printer_id=printer_id,
            bed_x_mm=bed_x_mm,
            bed_y_mm=bed_y_mm,
            bed_z_mm=bed_z_mm,
            multicolor_platter=multicolor_platter,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (IndexError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return Response(
        content=raw,
        media_type="model/3mf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


_SIGNED_DOWNLOAD_TTL_S = 120
_DEEP_LINK_SLICERS: List[Dict[str, str]] = [
    {
        "id": "bambu_studio",
        "name": "Bambu Studio",
        "scheme_macos": "bambustudioopen://",
        "scheme_other": "bambustudio://open?file=",
    }
]


def _parse_launch_mode(payload: Dict) -> str:
    mode = str(payload.get("launch_mode") or "auto").strip().lower()
    if mode not in ("auto", "local", "deep_link"):
        raise HTTPException(status_code=400, detail="launch_mode must be 'auto', 'local' or 'deep_link'")
    return mode


async def _wants_deep_link(request: Request, launch_mode: str, slicer_id: str) -> bool:
    """Decide whether the caller's own computer should open the file instead of this host."""
    if launch_mode != "auto":
        return launch_mode == "deep_link"
    if slicer_id.lower() not in ("", "auto", "bambu_studio"):
        return False
    if not _is_loopback_client(request):
        return True
    return not any(s["installed"] for s in await asyncio.to_thread(detect_local_slicers))


def _build_download_urls(path: str, query_items: List[tuple[str, str]]) -> Dict[str, str]:
    """Return relative plain and short-lived signed URLs for the same `.3mf` download."""

    def with_query(items: List[tuple[str, str]]) -> str:
        return f"{path}?{urllib.parse.urlencode(items)}" if items else path

    signature = make_signed_download_params(get_api_token(), path, query_items, ttl_seconds=_SIGNED_DOWNLOAD_TTL_S)
    return {
        "download_url": with_query(query_items),
        "signed_download_url": with_query([*query_items, *signature.items()]),
    }


def _deep_link_response(filename: str, urls: Dict[str, str]) -> Dict[str, Any]:
    return {
        "ok": True,
        "launched": False,
        "launch_mode": "deep_link",
        "slicer": "Bambu Studio",
        "filename": filename,
        **urls,
        "expires_in_seconds": _SIGNED_DOWNLOAD_TTL_S,
        "message": f"Handing off {filename} to Bambu Studio on this computer.",
    }


@app.get("/api/printers/slicers")
async def get_installed_slicers(request: Request) -> Dict:
    """List slicers installed on this host, and those the caller's own computer can open by link."""
    return {
        "slicers": await asyncio.to_thread(detect_local_slicers),
        "client_is_local": _is_loopback_client(request),
        "deep_link_slicers": _DEEP_LINK_SLICERS,
    }


@app.post("/api/printers/kits/{variant_id}/open-in-slicer", dependencies=[Depends(_require_cad_agent_mutation_gate)])
async def open_printer_kit_in_slicer(request: Request, variant_id: str, payload: Dict = Body(...)) -> Dict:
    """Open a .3mf build plate in a slicer on this host, or hand it to Bambu Studio on the caller's computer."""
    try:
        plate_num = int(payload.get("plate") or 1)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="plate must be an integer") from exc
    slicer_id = str(payload.get("slicer") or "auto").strip()
    launch_mode = _parse_launch_mode(payload)
    plate_args = {
        "printer_id": payload.get("printer_id"),
        "bed_x_mm": payload.get("bed_x_mm"),
        "bed_y_mm": payload.get("bed_y_mm"),
        "bed_z_mm": payload.get("bed_z_mm"),
        "multicolor_platter": bool(payload.get("multicolor_platter", False)),
    }
    deep_link = await _wants_deep_link(request, launch_mode, slicer_id)
    if not deep_link and not _is_loopback_client(request):
        raise HTTPException(
            status_code=403,
            detail="A slicer on the Studio computer can only be opened from that computer. Download the file instead.",
        )
    try:
        if deep_link:
            filename, _ = await asyncio.to_thread(generate_single_plate_3mf, variant_id, plate_num, **plate_args)
        else:
            result = await asyncio.to_thread(
                open_plate_in_local_slicer,
                variant_id,
                plate_num,
                slicer_id=slicer_id,
                scans_dir=SCANS_DIR,
                **plate_args,
            )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (IndexError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # An explicit bed wins over printer_id when plates are packed, so the link must carry the same choice.
    bed_keys = ("bed_x_mm", "bed_y_mm", "bed_z_mm")
    has_bed = plate_args["bed_x_mm"] is not None and plate_args["bed_y_mm"] is not None
    query_keys = bed_keys if has_bed else ("printer_id",)
    query_items = [(k, str(plate_args[k])) for k in query_keys if plate_args[k] is not None]
    if plate_args["multicolor_platter"]:
        query_items.append(("multicolor_platter", "true"))
    plate_path = f"/api/printers/kits/{urllib.parse.quote(variant_id, safe='')}/plate/{plate_num}.3mf"
    urls = _build_download_urls(plate_path, query_items)
    if deep_link:
        return _deep_link_response(filename, urls)
    return {**result, "launch_mode": "local", **urls}


@app.get("/api/printers/kits/{variant_id}/download")
async def download_printer_kit_zip(
    variant_id: str,
    printer_id: Optional[str] = Query(None),
    bed_x_mm: Optional[float] = Query(None),
    bed_y_mm: Optional[float] = Query(None),
    bed_z_mm: Optional[float] = Query(None),
    include_stls: bool = Query(True),
    include_mat: bool = Query(True),
    multicolor_platter: bool = Query(False),
) -> Response:
    """Stream an all-in-one Print-Ready .zip kit (.3mf plates + exact STLs + PRINT_GUIDE.md + mat PDF)."""
    try:
        filename, raw = await asyncio.to_thread(
            generate_print_kit_zip,
            variant_id,
            printer_id=printer_id,
            bed_x_mm=bed_x_mm,
            bed_y_mm=bed_y_mm,
            bed_z_mm=bed_z_mm,
            include_stls=include_stls,
            include_mat=include_mat,
            multicolor_platter=multicolor_platter,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return Response(
        content=raw,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _resolve_transport_host(transport: str, *, auto_host: str) -> str:
    mode = str(transport or "auto").strip().lower()
    if mode == "auto":
        return auto_host
    if mode == "wifi":
        await asyncio.to_thread(hub.refresh_network_state)
        return hub.lan_ip
    if mode == "mdns":
        return _mdns_hostname()
    if mode == "usb":
        await asyncio.to_thread(hub.refresh_network_state)
        if not hub.usb_ip:
            raise HTTPException(
                status_code=400,
                detail="USB-C iPhone network interface not active yet. Plug in USB-C and tap Trust on your iPhone (auto 169.254.x.x) or enable Personal Hotspot (172.20.10.x).",
            )
        return hub.usb_ip
    raise HTTPException(
        status_code=400,
        detail=f"Unknown transport '{transport}'. Expected auto, wifi, usb, or mdns.",
    )


def _append_qr_fragment(
    base_url: str,
    *,
    primary_host: str,
    pair_code: Optional[str] = None,
    with_alternatives: bool = True,
) -> str:
    """Append verified `#pk=...&alt=...` (and optional `&pair=...`) fragment metadata for native/Safari QR scans."""
    frag_parts: List[str] = []
    if hub.protocol == "https":
        pk = cert_public_key_sha256(CERTS_DIR / "orbitscan.crt")
        if pk:
            frag_parts.append(f"pk={pk}")

    primary_host_low = str(primary_host or "").strip().lower()
    alts: List[str] = []
    seen_alts: Set[str] = set()
    for addr in hub.studio_addresses() if with_alternatives else ():
        try:
            parsed = urllib.parse.urlparse(addr)
        except ValueError:
            continue
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            continue
        cand_host = parsed.hostname.strip().lower()
        if not cand_host or cand_host == primary_host_low or cand_host in ("127.0.0.1", "localhost"):
            continue
        norm_addr = f"{parsed.scheme}://{parsed.netloc}"
        if norm_addr not in seen_alts:
            seen_alts.add(norm_addr)
            alts.append(norm_addr)
        if len(alts) >= 4:
            break

    if alts:
        frag_parts.append("alt=" + ",".join(urllib.parse.quote(a, safe="") for a in alts))
    if pair_code:
        frag_parts.append(f"pair={urllib.parse.quote(pair_code, safe='')}")
    if not frag_parts:
        return base_url
    return f"{base_url}#{'&'.join(frag_parts)}"


@app.get("/api/bench-qr")
async def permanent_bench_qr(
    use_ip: bool = Query(True),
    transport: str = Query("auto"),
) -> Response:
    """Permanent QR code sticker for the Lazy Susan bench (never embeds ephemeral pair codes)."""
    auto_host = (hub.lan_ip if (use_ip and hub.lan_ip and hub.lan_ip != "127.0.0.1") else _mdns_hostname())
    host = await _resolve_transport_host(transport, auto_host=auto_host)
    url = _append_qr_fragment(f"{hub.protocol}://{host}:{hub.port}/phone", primary_host=host)
    png_bytes = _render_qr_png(url)
    return Response(content=png_bytes, media_type="image/png")


@app.get("/api/qr")
async def qr_code_image(
    request: Request,
    session_id: str = Query(...),
    role: Optional[str] = Query(None),  # Accepted for backwards compatibility; always single-phone
    transport: str = Query("auto"),
    pair: bool = Query(False),
    nonce: Optional[str] = Query(None),  # Cache-buster ignored by server
) -> Response:
    _session_dir(session_id)
    _ = nonce
    valid_pair: Optional[str] = None
    if pair and get_api_token():
        _require_master_auth(request)
        valid_pair, _ = _create_pair_code(_PAIR_CODE_TTL_S)
    auto_host = hub.lan_ip if (hub.lan_ip and hub.lan_ip != "127.0.0.1") else _mdns_hostname()
    host = await _resolve_transport_host(transport, auto_host=auto_host)
    url = _append_qr_fragment(
        f"{hub.protocol}://{host}:{hub.port}/phone?session={session_id}",
        primary_host=host,
        pair_code=valid_pair,
    )
    png_bytes = _render_qr_png(url)
    headers = {"Cache-Control": "private, no-store"} if valid_pair else None
    return Response(content=png_bytes, media_type="image/png", headers=headers)


async def _serve_calibration_mat(preset: str, paper: str) -> FileResponse:
    if preset == "center_puck":
        if paper not in ("letter", "a4"):
            raise HTTPException(status_code=400, detail="paper must be letter or a4 for center_puck")
        try:
            pdf_path = ensure_within_dir(MATS_DIR, MATS_DIR / f"orbitscan_center_puck_{paper}.pdf")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid calibration mat path") from exc
        if not pdf_path.exists():
            await asyncio.to_thread(generate_center_puck_card_files, MATS_DIR, paper)  # type: ignore[arg-type]
        return FileResponse(pdf_path, media_type="application/pdf", filename=pdf_path.name)
    if preset not in PRESETS:
        raise HTTPException(status_code=404, detail="Unknown mat preset")
    if paper not in ("letter", "a4", "poster"):
        raise HTTPException(status_code=400, detail="paper must be letter, a4, or poster")
    try:
        pdf_path = ensure_within_dir(MATS_DIR, MATS_DIR / f"orbitscan_mat_{preset}_{paper}.pdf")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid calibration mat path") from exc
    if not pdf_path.exists():
        await asyncio.to_thread(generate_calibration_mat_files, MATS_DIR, preset, paper)  # type: ignore[arg-type]
    return FileResponse(pdf_path, media_type="application/pdf", filename=pdf_path.name)


def _resolve_multicolor_3mf_path(preset: str, plate: int = 1) -> tuple[Path, Path]:
    """Return ``(cache_dir, target_path)`` for a validated multi-color `.3mf` preset & plate."""
    # Never MATS_DIR: the copies there are tracked in git, and every rebuild writes slightly different bytes.
    cache_dir = SCANS_DIR / "_print_plates" / "multicolor_aruco"
    if preset in ("standard", "macro"):
        fname = f"orbitscan_mat_{preset}_multicolor.3mf"
    elif preset == "xl_platter":
        if plate < 1 or plate > XL_PLATTER_WEDGE_COUNT:
            raise HTTPException(
                status_code=400,
                detail=f"plate must be between 1 and {XL_PLATTER_WEDGE_COUNT} (or 'all' for the 8-wedge .zip).",
            )
        fname = f"orbitscan_xl_platter_wedge_{plate}_multicolor.3mf"
    else:
        fname = f"orbitscan_{preset}_multicolor.3mf"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        mat_3mf_path = ensure_within_dir(cache_dir, cache_dir / fname)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid calibration mat path") from exc
    return cache_dir, mat_3mf_path


def _is_multicolor_cache_fresh(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        src_mtime = Path(calibration_mat.__file__).stat().st_mtime
        return path.stat().st_mtime >= src_mtime
    except OSError:
        return True


@app.get("/api/calibration-mat/3mf")
async def download_calibration_mat_3mf(
    preset: str = Query("standard"),
    plate: str = Query("1"),
) -> Response:
    """Download a pre-colored Bambu Studio / AMS `.3mf` ArUco plate or built-in scanner platter (Matte White + Matte Black)."""
    preset = str(preset or "standard").strip().lower()
    if preset not in MULTICOLOR_3MF_PRESETS:
        raise HTTPException(
            status_code=400,
            detail=f"Multi-color .3mf calibration plates support {', '.join(MULTICOLOR_3MF_PRESETS)} presets.",
        )
    plate_str = str(plate or "1").strip().lower()
    if preset == "xl_platter" and plate_str == "all":
        cache_dir = SCANS_DIR / "_print_plates" / "multicolor_aruco"
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Invalidate any stale cached XL wedge before bundling
        for w_idx in range(1, XL_PLATTER_WEDGE_COUNT + 1):
            wp = cache_dir / f"orbitscan_xl_platter_wedge_{w_idx}_multicolor.3mf"
            if wp.is_file() and not _is_multicolor_cache_fresh(wp):
                wp.unlink(missing_ok=True)
        zip_bytes = await asyncio.to_thread(build_xl_multicolor_platter_zip, cache_dir)
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="orbitscan_xl_platter_multicolor_8_wedges.zip"'},
        )
    try:
        plate_num = int(plate_str)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="plate must be an integer (1..8) or 'all'") from exc
    cache_dir, mat_3mf_path = _resolve_multicolor_3mf_path(preset, plate_num)
    if not _is_multicolor_cache_fresh(mat_3mf_path):
        await asyncio.to_thread(generate_multicolor_mat_3mf_file, cache_dir, preset, plate=plate_num)
    return FileResponse(mat_3mf_path, media_type="model/3mf", filename=mat_3mf_path.name)


@app.post("/api/calibration-mat/open-in-slicer", dependencies=[Depends(_require_cad_agent_mutation_gate)])
async def open_calibration_mat_in_slicer(request: Request, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Open a pre-colored `.3mf` ArUco plate in a slicer on this host, or hand it to Bambu Studio on the caller's computer."""
    payload = payload or {}
    launch_mode = _parse_launch_mode(payload)
    preset = str(payload.get("preset") or "standard").strip().lower()
    slicer_id = str(payload.get("slicer") or "auto").strip().lower()
    if preset not in MULTICOLOR_3MF_PRESETS:
        raise HTTPException(
            status_code=400,
            detail=f"Multi-color .3mf calibration plates support {', '.join(MULTICOLOR_3MF_PRESETS)} presets.",
        )
    try:
        plate_num = int(payload.get("plate") or 1)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="plate must be an integer (1..8)") from exc
    deep_link = await _wants_deep_link(request, launch_mode, slicer_id)
    if not deep_link and not _is_loopback_client(request):
        raise HTTPException(
            status_code=403,
            detail="A slicer on the Studio computer can only be opened from that computer. Download the file instead.",
        )
    cache_dir, mat_3mf_path = _resolve_multicolor_3mf_path(preset, plate_num)
    if not _is_multicolor_cache_fresh(mat_3mf_path):
        await asyncio.to_thread(generate_multicolor_mat_3mf_file, cache_dir, preset, plate=plate_num)
    urls = _build_download_urls("/api/calibration-mat/3mf", [("preset", preset), ("plate", str(plate_num))])
    if deep_link:
        return _deep_link_response(mat_3mf_path.name, urls)
    result = await asyncio.to_thread(launch_3mf_in_slicer, mat_3mf_path, slicer_id=slicer_id)
    return {**result, "launch_mode": "local", **urls}


@app.get("/api/calibration-mat")
async def download_calibration_mat_query(
    preset: str = Query("standard"),
    paper: str = Query("letter"),
) -> FileResponse:
    return await _serve_calibration_mat(preset, paper)


@app.get("/api/calibration-mat/{preset}/{paper}")
async def download_calibration_mat(preset: str, paper: str = "letter") -> FileResponse:
    return await _serve_calibration_mat(preset, paper)


def _dir_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def _list_sessions_sync() -> List[Dict]:
    items = []
    seen_dirs: Set[str] = set()
    for p in sorted(SCANS_DIR.iterdir(), reverse=True):
        if not p.is_dir() or p.name.startswith("_"):
            continue
        meta_path = p / "session.json"
        try:
            st = meta_path.stat()
        except OSError:
            continue
        seen_dirs.add(p.name)
        try:
            frames_dir = p / "frames"
            out_dir = p / "output"
            thumbs_dir = p / "thumbs"
            cad_job_dir = p / "cad_job"
            summary_sig = (
                st.st_mtime_ns,
                st.st_size,
                st.st_ino,
                _dir_mtime_ns(frames_dir),
                _dir_mtime_ns(out_dir),
                _dir_mtime_ns(thumbs_dir),
                _dir_mtime_ns(cad_job_dir),
            )
            with _SESSION_CACHE_LOCK:
                cached_entry = _SESSION_SUMMARY_CACHE.get(p.name)
            if cached_entry is not None and cached_entry[0] == summary_sig:
                base_item = cached_entry[1]
                sid = base_item["id"]
                activity = _project_activity(sid)
                has_pending = any(meta.get("pending_uploads") for meta in hub.clients.get(sid, {}).values())
                row = dict(base_item)
                row["activity"] = activity
                row["is_empty"] = bool(base_item["_static_empty"] and activity is None and not has_pending)
                row.pop("_static_empty", None)
                items.append(row)
                continue

            data = _load_session_readonly(p.name)
            sid = data["id"]
            handoff = _compute_pipeline_handoff(sid, data)
            thumb_url: Optional[str] = None
            for art_name in ("rebuilt_cad_mm_views.png", "cad_vs_scan_views.png", "comparison_views.png"):
                if (out_dir / art_name).is_file():
                    thumb_url = f"/api/sessions/{sid}/artifacts/{art_name}"
                    break
            if not thumb_url:
                frames = data.get("frames") or []
                if frames and isinstance(frames[0], dict):
                    t_name = str(frames[0].get("thumb") or "").strip()
                    if t_name and (thumbs_dir / Path(t_name).name).is_file():
                        thumb_url = f"/api/sessions/{sid}/thumbs/{Path(t_name).name}"
                if not thumb_url and thumbs_dir.is_dir():
                    first_t = next((f.name for f in sorted(thumbs_dir.iterdir()) if f.is_file()), None)
                    if first_t:
                        thumb_url = f"/api/sessions/{sid}/thumbs/{first_t}"
            cad_rb = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else {}
            cad_job_id = str(cad_rb.get("job_id") or "").strip() or None
            if not cad_job_id and cad_job_dir.is_dir():
                job_dirs = sorted((d.name for d in cad_job_dir.iterdir() if d.is_dir()), reverse=True)
                if job_dirs:
                    cad_job_id = job_dirs[0]
            static_empty = not (
                any(
                    data.get(k)
                    for k in (
                        "frames",
                        "metrology",
                        "reference_photos",
                        "cad_rebuild",
                        "cad_cleanup",
                        "dual_pass_stitch",
                        "photometric_stereo",
                    )
                )
                or any(d.is_dir() and any(d.iterdir()) for d in (frames_dir, out_dir, cad_job_dir))
            )
            base_item = {
                "id": sid,
                "name": data["name"],
                "created_at": data["created_at"],
                "mat_preset": data.get("mat_preset", "standard"),
                "frame_count": len(data.get("frames", [])),
                "has_model": bool(data.get("metrology")) or handoff["ready"],
                "has_cad_rebuild": bool(cad_rb) or (out_dir / "rebuilt_cad_mm.stl").is_file(),
                "cad_grade": cad_rb.get("grade"),
                "cad_job_id": cad_job_id,
                "cad_adapter": cad_rb.get("cad_adapter"),
                "revision_count": int(cad_rb.get("revision_count") or 0),
                "thumbnail_url": thumb_url,
                "reference_photo_count": len(data.get("reference_photos") or []),
                "best_stl_filename": handoff["best_stl"]["filename"] if handoff["best_stl"] else None,
                "dimensions_mm": handoff["dimensions_mm"],
                "calibrated": handoff["calibrated"],
                "_static_empty": static_empty,
            }
            with _SESSION_CACHE_LOCK:
                if len(_SESSION_SUMMARY_CACHE) >= _SESSION_CACHE_MAX and p.name not in _SESSION_SUMMARY_CACHE:
                    _SESSION_SUMMARY_CACHE.pop(next(iter(_SESSION_SUMMARY_CACHE)))
                _SESSION_SUMMARY_CACHE[p.name] = (summary_sig, base_item)

            activity = _project_activity(sid)
            has_pending = any(meta.get("pending_uploads") for meta in hub.clients.get(sid, {}).values())
            row = dict(base_item)
            row["activity"] = activity
            row["is_empty"] = bool(static_empty and activity is None and not has_pending)
            row.pop("_static_empty", None)
            items.append(row)
        except Exception:
            continue
    with _SESSION_CACHE_LOCK:
        for stale in list(_SESSION_SUMMARY_CACHE.keys()):
            if stale not in seen_dirs:
                _SESSION_SUMMARY_CACHE.pop(stale, None)
    return items


@app.get("/api/sessions", response_model=List[SessionResponse], response_model_exclude_unset=True)
async def list_sessions() -> List[Dict]:
    return await asyncio.to_thread(_list_sessions_sync)


# Angles of the arm, and photos per turn of the table
_SCAN_RECIPES: Dict[str, Dict[str, Any]] = {
    "fast": {"elevation_angles": [18.0, 50.0], "shots_per_ring": 18},
    "high": {"elevation_angles": [15.0, 30.0, 46.0, 62.0], "shots_per_ring": 18},
    "ultra": {"elevation_angles": [18.0, 34.0, 50.0, 65.0], "shots_per_ring": 24},
    "maximum": {"elevation_angles": [15.0, 27.0, 39.0, 51.0, 64.0], "shots_per_ring": 36},
}


def _scan_plan_for_photos(photos: Any) -> Optional[Dict[str, Any]]:
    """The recipe with this many photos. The menu of the rig only knows them by that number."""
    if type(photos) is not int:
        return None
    for recipe in _SCAN_RECIPES.values():
        if photos == len(recipe["elevation_angles"]) * recipe["shots_per_ring"]:
            return {**recipe, "elevation_angles": list(recipe["elevation_angles"])}
    return None


_AUTOPILOT_RECON_DETAILS = ("preview", "reduced", "medium", "full")
_MIN_POLY_BUDGET = 25_000
_MAX_POLY_BUDGET = 10_000_000


def _normalize_poly_budget(raw: Any) -> int:
    """Normalize a polygon budget: 0 means Auto/preset default; positive ints clamp to 25K..10M."""
    if isinstance(raw, bool) or raw is None or raw == "":
        return 0
    try:
        iv = int(round(float(raw)))
    except (TypeError, ValueError):
        return 0
    if iv <= 0:
        return 0
    return max(_MIN_POLY_BUDGET, min(_MAX_POLY_BUDGET, iv))


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, iv))


_CAD_CONTEXT_KEY_ALIASES: Dict[str, str] = {
    "goal": "rebuild_goal",
    "purpose": "part_function",
    "caliper_dims": "critical_measurements",
}


def _coerce_cad_context(raw_ctx: Any, *, strict: bool = False) -> Optional[Dict[str, Any]]:
    """Map alias keys (`goal`, `purpose`, `caliper_dims`) to canonical cad_context keys and validate."""
    if raw_ctx is None:
        return None
    if not isinstance(raw_ctx, dict):
        if strict:
            raise ValueError("cad_context must be a JSON object")
        return None
    mapped: Dict[str, Any] = {}
    for k, v in raw_ctx.items():
        if not isinstance(k, str):
            if strict:
                raise ValueError("cad_context keys must be strings")
            return None
        canon = _CAD_CONTEXT_KEY_ALIASES.get(k, k)
        if k in _CAD_CONTEXT_KEY_ALIASES and canon in mapped:
            continue
        mapped[canon] = v
    try:
        return _normalize_cad_context(mapped)
    except ValueError:
        if strict:
            raise
        return None


def _sanitize_preflight_confirmed_at(raw: Any) -> Optional[str]:
    if not isinstance(raw, str):
        return None
    cleaned = "".join(ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127).strip()
    if not cleaned:
        return None
    return cleaned[:40]


_MANUAL_ARM_SHOTS = (12, 18, 24, 36)

# Pre-flight "Support Material": print the supports that touch the part in a second material that lets go easily.
# "off" keeps one material; "auto" pairs PLA with PETG. "SUPPORT" is a dedicated support spool.
SUPPORT_MATERIAL_CHOICES: tuple[str, ...] = ("off", "auto", "PLA", "PETG", "SUPPORT")


def _normalize_support_material(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    return next((choice for choice in SUPPORT_MATERIAL_CHOICES if choice.lower() == text), "off")


def _normalize_multi_material(raw: Any) -> Dict[str, Any]:
    """The project's multi-material choices. A dict, so that part colors can be added beside the supports later."""
    raw = raw if isinstance(raw, dict) else {}
    return {"support": _normalize_support_material(raw.get("support"))}


def _normalize_auto_pipeline(raw: Optional[Dict]) -> Dict:
    from backend.printer_bridge import _normalize_selected_filament_slot

    raw = raw if isinstance(raw, dict) else {}
    fields = raw.get("fields") if isinstance(raw.get("fields"), dict) else {}
    scan_recipe = str(raw.get("scan_recipe") or "high").strip().lower()
    if scan_recipe not in _SCAN_RECIPES:
        scan_recipe = "high"
    manual_shots = _clamp_int(raw.get("manual_shots_per_ring"), 18, 1, 72)
    recon_detail = str(raw.get("recon_detail") or "full").strip().lower()
    if recon_detail not in _AUTOPILOT_RECON_DETAILS:
        recon_detail = "full"
    cad_context = _coerce_cad_context(raw.get("cad_context"), strict=False)
    raw_cad_goal = raw.get("cad_goal")
    if isinstance(raw_cad_goal, str) and raw_cad_goal.strip() in CAD_CONTEXT_REBUILD_GOALS:
        cad_goal = raw_cad_goal.strip()
    elif isinstance(cad_context, dict) and cad_context.get("rebuild_goal") in CAD_CONTEXT_REBUILD_GOALS:
        cad_goal = str(cad_context["rebuild_goal"])
    else:
        cad_goal = "exact_replica"
    raw_cad_provider = raw.get("cad_ai_provider")
    cad_ai_provider = (
        raw_cad_provider.strip().lower()
        if isinstance(raw_cad_provider, str) and raw_cad_provider.strip().lower() in PROVIDER_SPECS
        else ""
    )
    cad_model = _sanitize_model_id(raw.get("cad_model")) if isinstance(raw.get("cad_model"), str) else ""
    if isinstance(raw.get("pipeline_overrides"), dict):
        pipeline_overrides = pipelines.normalize_pipeline_overrides(raw.get("pipeline_overrides"), strict=False)
    else:
        pipeline_overrides = {
            "mode": "none" if raw.get("skip_auto_pipelines") is True else "auto",
            "include_ids": [],
            "exclude_ids": [],
        }
    skip_auto_pipelines = pipeline_overrides["mode"] == "none"
    return {
        "enabled": raw.get("enabled") is True,
        "extension_id": str(raw.get("extension_id") or "").strip(),
        "pipeline_id": str(raw.get("pipeline_id") or "").strip(),
        "fields": dict(fields),
        "notes": str(raw.get("notes") or "").strip(),
        "material": str(raw.get("material") or "PETG").strip() or "PETG",
        "filament_slot": _normalize_selected_filament_slot(raw.get("filament_slot")),
        "multi_material": _normalize_multi_material(raw.get("multi_material")),
        "checkpoints": normalize_checkpoints_config(raw.get("checkpoints")),
        "skip_auto_pipelines": skip_auto_pipelines,
        "pipeline_overrides": pipeline_overrides,
        "dry_run": raw.get("dry_run") is True,
        "ai_prescan_setup": raw.get("ai_prescan_setup") is True,
        "prescan_optics_plan": (
            prescan_setup_routes._normalize_plan_dict(raw.get("prescan_optics_plan"), strict=False)
            if isinstance(raw.get("prescan_optics_plan"), dict)
            else None
        ),
        "ai_nbv_infill": raw.get("ai_nbv_infill") is True,
        "nbv_max_views": _clamp_int(raw.get("nbv_max_views"), 6, 1, 24),
        "nbv_min_views_threshold": _clamp_int(raw.get("nbv_min_views_threshold"), 2, 1, 20),
        "clean_mesh": raw.get("clean_mesh") is not False,
        "auto_cad": raw.get("auto_cad") is True,
        "cad_include_scan_photos": raw.get("cad_include_scan_photos") is not False,
        "cad_scan_photo_count": _clamp_int(raw.get("cad_scan_photo_count"), 8, 4, 16),
        "cad_require_review": raw.get("cad_require_review") is not False,
        "cad_goal": cad_goal,
        "cad_ai_provider": cad_ai_provider,
        "cad_model": cad_model,
        "cad_context": cad_context,
        "preflight_confirmed_at": _sanitize_preflight_confirmed_at(raw.get("preflight_confirmed_at")),
        "quiet_until_final": raw.get("quiet_until_final") is True,
        "scan_recipe": scan_recipe,
        "manual_shots_per_ring": manual_shots if manual_shots in _MANUAL_ARM_SHOTS else 18,
        "recon_detail": recon_detail,
        "recon_max_polys": _normalize_poly_budget(raw.get("recon_max_polys")),
    }


async def _update_autopilot_stage(
    session_id: str,
    stage: str,
    message: str,
    **extra: Any,
) -> Dict[str, Any]:
    state: Dict[str, Any] = {
        "stage": stage,
        "message": message,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        **extra,
    }
    async with hub.session_lock(session_id):
        d = _load_session(session_id)
        d["autopilot_state"] = state
        ap_ev = chat_stream.append_project_chat_event(
            d,
            {
                "id": f"autopilot:{stage}:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                "source": "active_vision" if stage.startswith("nbv") else "system",
                "sender": "Active Vision" if stage.startswith("nbv") else "Autopilot",
                "type": "milestone",
                "stage": stage,
                "status": "running",
                "text": message,
                "tone": "info",
            },
        )
        ap_seq = int(d.get("project_chat_seq") or 0)
        _save_session(session_id, d)
    await chat_stream.broadcast_project_chat_event(session_id, ap_ev, ap_seq)
    await hub.broadcast(session_id, {"type": "autopilot_update", "autopilot_state": state})
    return state


# ---------------------------------------------------------------------------
# Projects: one scan session = one project, and exactly one project is open at a time.
# Every Studio page and every paired phone follows the open project.
# ---------------------------------------------------------------------------
def _workspace_path() -> Path:
    return SCANS_DIR / "_workspace.json"


def _open_project_id() -> Optional[str]:
    try:
        project_id = json.loads(_workspace_path().read_text(encoding="utf-8")).get("open_project_id")
        return project_id if (_session_dir(str(project_id or "")) / "session.json").is_file() else None
    except (OSError, ValueError, AttributeError, HTTPException):
        return None


def _set_open_project_id(project_id: Optional[str]) -> None:
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SCANS_DIR / f"_workspace.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps({"open_project_id": project_id}), encoding="utf-8")
    tmp.replace(_workspace_path())


def _project_activity(project_id: str) -> Optional[str]:
    """What is running for this project right now, so background work stays visible in the Projects list."""
    if hub.active_autoscan_session() == project_id:
        return "scanning"
    if (hub.active_jobs.get(project_id) or {}).get("status") == "running":
        return "building"
    if has_active_job_for_scan(project_id):
        return "cad"
    return None


def _project_is_empty(project_id: str, data: Dict) -> bool:
    """True only when nothing was ever captured, imported or produced, and no phone still holds photos for it."""
    if any(data.get(k) for k in (
        "frames", "metrology", "reference_photos", "cad_rebuild", "cad_cleanup", "dual_pass_stitch", "photometric_stereo",
    )):
        return False
    if _project_activity(project_id):
        return False
    if any(meta.get("pending_uploads") for meta in hub.clients.get(project_id, {}).values()):
        return False
    sdir = _session_dir(project_id)
    return not any(d.is_dir() and any(d.iterdir()) for d in (sdir / "frames", sdir / "output", sdir / "cad_job"))


def _require_rig_idle_for_switch(project_id: Optional[str]) -> None:
    scanning = hub.active_autoscan_session()
    if scanning and scanning != project_id:
        st = hub.auto_scans.get(scanning)
        if isinstance(st, dict) and st.get("status") == "waiting_for_arm":
            raise HTTPException(
                status_code=409,
                detail="A turntable scan is waiting for the next ring. Finish or stop it before switching projects.",
            )
        raise HTTPException(
            status_code=409,
            detail="A motorized scan is running. Stop it or let it finish before switching projects.",
        )


async def _open_project(project_id: str) -> Dict:
    data = _load_session(project_id)
    _require_rig_idle_for_switch(project_id)
    previous = _open_project_id()
    if previous != project_id and previous in hub.live_view_sessions:
        # The camera stays on screen when the phone moves along
        hub.live_view_sessions.discard(previous)
        hub.live_view_sessions.add(project_id)
    _set_open_project_id(project_id)
    message = {"type": "project_opened", "session_id": project_id, "session_name": data["name"]}
    await asyncio.gather(*(hub.broadcast(sid, message) for sid in list(hub.clients)))
    return {"id": project_id, "name": data["name"]}


@app.get("/api/projects/current")
async def current_project() -> Dict:
    project_id = _open_project_id()
    return {"id": project_id, "name": _load_session(project_id)["name"] if project_id else None}


async def _reset_phone_zoom_for_new_project(project_id: str) -> None:
    """Ensure a newly created project starts with the phone camera at 1.0x zoom."""
    has_phone = any(
        isinstance(m, dict) and m.get("role") == "single"
        for m in hub.clients.get(project_id, {}).values()
    )
    if has_phone:
        hub.pending_zoom_reset_sessions.discard(project_id)
        await hub.broadcast(project_id, {"type": "set_zoom", "zoom": 1.0}, roles={"single"})
    else:
        hub.pending_zoom_reset_sessions.add(project_id)


@app.post("/api/projects/new", response_model=SessionResponse, response_model_exclude_unset=True)
async def new_project(payload: Dict) -> Dict:
    """Start a project and open it everywhere. Reuses the open project only if it is completely empty."""
    _require_rig_idle_for_switch(None)
    payload = {**payload, "name": str(payload.get("name") or "").strip() or "Untitled Part"}
    current = _open_project_id()
    if current:
        reused = False
        async with hub.session_lock(current):
            if _project_is_empty(current, _load_session(current)):
                _save_session(current, _blank_session(current, payload))
                reused = True
        if reused:
            opened = await _open_project(current)
            await _reset_phone_zoom_for_new_project(current)
            return opened
    new_id = (await create_session(payload))["id"]
    hub.pending_zoom_reset_sessions.add(new_id)
    opened = await _open_project(new_id)
    await _reset_phone_zoom_for_new_project(new_id)
    return opened


@app.post("/api/projects/{session_id}/open", response_model=SessionResponse, response_model_exclude_unset=True)
async def open_project(session_id: str) -> Dict:
    return await _open_project(session_id)


@app.post("/api/sessions", response_model=SessionResponse, response_model_exclude_unset=True)
async def create_session(payload: Dict) -> Dict:
    session_id = f"scan_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    data = _blank_session(session_id, payload)
    sdir = _session_dir(session_id)
    (sdir / "frames").mkdir(parents=True, exist_ok=True)
    (sdir / "thumbs").mkdir(parents=True, exist_ok=True)
    _save_session(session_id, data)
    return data


_MAX_PROJECT_NOTES = 4000


def _blank_session(session_id: str, payload: Dict) -> Dict:
    name = str(payload.get("name") or f"Plastic Part {datetime.now().strftime('%H:%M')}").strip()
    prefs = _load_workflow_prefs()
    raw_mp = str(payload.get("mat_preset") or "").strip()
    if raw_mp in PRESETS:
        mat_preset = raw_mp
    elif prefs.get("default_mat_preset") in PRESETS:
        mat_preset = str(prefs["default_mat_preset"])
    else:
        mat_preset = "standard"
    capture_mode = "single"
    try:
        printer_scale_factor = float(payload.get("printer_scale_factor") or 1.0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="printer_scale_factor must be a number") from exc
    if not (0.8 <= printer_scale_factor <= 1.2):
        printer_scale_factor = 1.0

    raw_ap = dict(payload["auto_pipeline"]) if isinstance(payload.get("auto_pipeline"), dict) else {}
    # The project's notes and CAD brief may also be sent next to its name. Both live in auto_pipeline, where the
    # autopilot and the CAD run read them; a value inside auto_pipeline wins.
    if isinstance(payload.get("notes"), str):
        raw_ap.setdefault("notes", payload["notes"][:_MAX_PROJECT_NOTES])
    if isinstance(payload.get("cad_context"), dict):
        raw_ap.setdefault("cad_context", payload["cad_context"])
    has_ext_or_pipe = bool(
        str(raw_ap.get("pipeline_id") or "").strip()
        or str(raw_ap.get("extension_id") or "").strip()
    )
    seeded_ap: Dict[str, Any] = {
        "enabled": prefs["default_autopilot_enabled"],
        "ai_prescan_setup": prefs["default_ai_prescan_setup"],
        "ai_nbv_infill": prefs["default_autopilot_nbv_infill"],
        "material": prefs["default_material"],
        "multi_material": {"support": prefs["default_support_material"]},
        "checkpoints": dict(prefs["default_checkpoints"]),
        "cad_goal": prefs["default_cad_goal"],
        "cad_include_scan_photos": prefs["default_cad_include_scan_photos"],
        "cad_scan_photo_count": prefs["default_cad_scan_photo_count"],
        "cad_require_review": prefs["require_independent_review"],
        "preflight_confirmed_at": None,
        "cad_context": {
            "rebuild_goal": prefs["default_cad_goal"],
            "feature_flags": list(prefs["default_cad_feature_flags"]),
            "critical_measurements": [],
            "part_function": "",
        },
    }
    if isinstance(raw_ap.get("checkpoints"), dict):
        raw_ap["checkpoints"] = {
            **seeded_ap["checkpoints"],
            **{
                k: v
                for k, v in raw_ap["checkpoints"].items()
                if k in CHECKPOINT_SPEC_BY_ID and isinstance(v, bool)
            },
        }
    if "auto_cad" not in raw_ap and not has_ext_or_pipe:
        seeded_ap["auto_cad"] = prefs["default_autopilot_auto_cad"]
    if "cad_context" in raw_ap and "cad_goal" not in raw_ap:
        explicit_ctx = _coerce_cad_context(raw_ap.get("cad_context"), strict=False)
        if explicit_ctx and explicit_ctx.get("rebuild_goal"):
            seeded_ap["cad_goal"] = explicit_ctx["rebuild_goal"]
    elif "cad_goal" in raw_ap and "cad_context" not in raw_ap:
        raw_goal = raw_ap.get("cad_goal")
        if isinstance(raw_goal, str) and raw_goal.strip() in CAD_CONTEXT_REBUILD_GOALS:
            seeded_ap["cad_context"]["rebuild_goal"] = raw_goal.strip()

    if "ai_prescan_setup" in raw_ap and not isinstance(raw_ap["ai_prescan_setup"], bool):
        raise HTTPException(status_code=400, detail="ai_prescan_setup must be a boolean")
    if "skip_auto_pipelines" in raw_ap and not isinstance(raw_ap["skip_auto_pipelines"], bool):
        raise HTTPException(status_code=400, detail="skip_auto_pipelines must be a boolean")
    if "pipeline_overrides" in raw_ap:
        try:
            validated_po = pipelines.normalize_pipeline_overrides(raw_ap["pipeline_overrides"], strict=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        raw_ap["pipeline_overrides"] = validated_po
        raw_ap["skip_auto_pipelines"] = validated_po["mode"] == "none"
    elif "skip_auto_pipelines" in raw_ap:
        raw_ap["pipeline_overrides"] = {
            "mode": "none" if raw_ap["skip_auto_pipelines"] else "auto",
            "include_ids": [],
            "exclude_ids": [],
        }

    merged_ap = {**seeded_ap, **raw_ap}
    auto_pipeline = _normalize_auto_pipeline(merged_ap)

    raw_sm = payload.get("surface_mode")
    surface_mode = (
        raw_sm.strip().lower()
        if isinstance(raw_sm, str) and raw_sm.strip().lower() in _SURFACE_MODES
        else prefs["default_surface_mode"]
    )
    raw_cp = payload.get("capture_profile")
    capture_profile = (
        raw_cp.strip().lower()
        if isinstance(raw_cp, str) and raw_cp.strip().lower() in _CAPTURE_PROFILES
        else prefs["default_capture_profile"]
    )
    raw_last_ctx = payload.get("last_cad_context")
    last_cad_context = (
        _coerce_cad_context(raw_last_ctx, strict=False)
        if raw_last_ctx is not None
        else auto_pipeline["cad_context"]
    )
    if last_cad_context is None:
        last_cad_context = auto_pipeline["cad_context"]

    return {
        "id": session_id,
        "name": name,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "mat_preset": mat_preset,
        "capture_mode": capture_mode,
        "surface_mode": surface_mode,
        "capture_profile": capture_profile,
        "printer_scale_factor": printer_scale_factor,
        "auto_pipeline": auto_pipeline,
        "workflow_checkpoints": {},
        "last_cad_context": last_cad_context,
        "autopilot_result": None,
        "pair_counter": 0,
        "frames": [],
        "coverage": compute_coverage_radar([]),
        "reconstruction": {"status": "idle", "progress": 0.0, "log": []},
        "metrology": None,
    }


@app.get("/api/sessions/{session_id}", response_model=SessionResponse, response_model_exclude_unset=True)
async def get_session(session_id: str) -> Dict:
    data = _load_session(session_id)
    data["auto_pipeline"] = _normalize_auto_pipeline(data.get("auto_pipeline"))
    data["checkpoint_summary"] = evaluate_checkpoint_states(data)
    data["active_vision_activity"] = active_vision_routes.get_active_vision_activity()
    data["capture_mode"] = "single"
    data.pop("rig_calibration", None)
    active_pass = 2 if data.get("active_scan_pass") == 2 else 1
    data["active_scan_pass"] = active_pass
    data["coverage"] = compute_coverage_radar(_frames_for_pass(data.get("frames", []), active_pass))
    _sync_flip_pass_counts(data)
    devices = hub.connected_devices(session_id)
    data["connected_devices"] = devices
    data["live_view"] = session_id in hub.live_view_sessions
    data["coaching"] = _compute_scan_coaching(data, devices)
    data["rig"] = hub.rig.status_dict()
    data["auto_scan"] = hub.auto_scans.get(session_id)
    data["cleanup_targets"] = list(data.get("cleanup_targets") or [])
    data["pipeline_handoff"] = _compute_pipeline_handoff(session_id, data)
    if isinstance(data.get("metrology"), dict):
        if data["metrology"].get("dimensions_mm"):
            try:
                data["metrology"]["printer_fit"] = check_part_fit(data["metrology"]["dimensions_mm"])
            except ValueError:
                pass
        if data["metrology"].get("flip_recommendation") is None:
            adv = await _get_or_compute_flip_advisory(session_id, _session_dir(session_id), data["metrology"])
            if adv is not None:
                data["metrology"] = {**data["metrology"], "flip_recommendation": adv}
    if session_id in hub.active_jobs:
        data["reconstruction"] = hub.active_jobs[session_id]
    return data


@app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str) -> Dict:
    """Delete a scan session and all of its frames/artifacts safely after cancelling active jobs."""
    # H7: Strictly reject internal/underscore folders (e.g., _print_plates) and require an actual session.json!
    if not session_id or session_id.startswith(("_", ".")) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", session_id):
        raise HTTPException(status_code=400, detail="Invalid session_id")
    sdir = _session_dir(session_id)
    if not sdir.is_dir() or not (sdir / "session.json").is_file():
        raise HTTPException(status_code=404, detail="Session not found")

    hub.live_view_sessions.discard(session_id)
    hub.pending_zoom_reset_sessions.discard(session_id)

    # M3: Cancel any running CAD agent jobs for this session BEFORE deleting files
    try:
        await cancel_jobs_for_scan(session_id)
    except Exception:
        pass
    mesh_edit_sessions.forget_session(session_id)

    # Stop any running or paused auto-scan for this session
    auto = hub.auto_scans.get(session_id)
    if auto and auto.get("status") in ("running", "waiting_for_arm"):
        auto["stop_requested"] = True
        auto["status"] = "stopped"
        if hub.rig.connected:
            try:
                await hub.rig.stop()
            except Exception:
                pass
    auto_task = hub.auto_scan_tasks.pop(session_id, None)
    if auto_task is not None and not auto_task.done():
        auto_task.cancel()

    # Cancel any running reconstruction job/subprocess for this session
    job = hub.active_jobs.get(session_id)
    if job and job.get("status") == "running":
        job["cancelled"] = True
        job["status"] = "cancelled"
    proc = hub.active_procs.pop(session_id, None)
    if proc is not None and proc.returncode is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
        try:
            if inspect.iscoroutinefunction(getattr(proc, "wait", None)):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            else:
                await asyncio.to_thread(proc.wait, 2.0)
        except Exception:
            if hasattr(proc, "kill"):
                try:
                    proc.kill()
                except Exception:
                    pass
    task = hub.active_tasks.pop(session_id, None)
    if task is not None and not task.done():
        task.cancel()
    hub.live_hull_manager.evict(session_id)
    await heavy_job_runner.cancel_job(f"recon_{session_id}")

    async with hub.session_lock(session_id):
        await asyncio.to_thread(shutil.rmtree, sdir)
        hub.active_jobs.pop(session_id, None)
        hub.auto_scans.pop(session_id, None)
        _evict_session_cache(session_id)
    # Connected phones and pages stay registered, so they hear which project is opened next
    await forget_session_runs(session_id)

    return {"ok": True, "deleted": session_id}


@app.get("/api/sessions/{session_id}/handoff", response_model=HandoffResponse, response_model_exclude_unset=True)
async def get_session_pipeline_handoff(session_id: str) -> Dict:
    """Expose best exportable millimeter STL + sharpest reference photo thumbnails for extension handoff."""
    data = _load_session(session_id)
    return _compute_pipeline_handoff(session_id, data)


_SAFE_CAD_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_CAD_STL_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.stl$", re.IGNORECASE)
_CAD_VIEW_ALIGNMENT_CACHE_FILE = "_cad_view_alignment_cache.json"


def _resolve_cad_view_alignment_paths(
    sdir: Path,
    data: Dict[str, Any],
    *,
    cad_job_id: Optional[str] = None,
    cad_file: Optional[str] = None,
    scan_file: Optional[str] = None,
) -> tuple[Optional[Path], Optional[Path]]:
    """Resolve active displayed scan STL and CAD STL inside `sdir` with strict containment checks."""
    clean_job_id: Optional[str] = None
    if cad_job_id is not None and str(cad_job_id).strip():
        raw_jid = str(cad_job_id).strip()
        if (
            ".." in raw_jid
            or "/" in raw_jid
            or "\\" in raw_jid
            or "\x00" in raw_jid
            or not _SAFE_CAD_JOB_ID_RE.fullmatch(raw_jid)
        ):
            raise HTTPException(status_code=400, detail="Invalid cad_job_id")
        clean_job_id = raw_jid

    clean_cad_file: Optional[str] = None
    if cad_file is not None and str(cad_file).strip():
        raw_cf = str(cad_file).strip()
        if (
            ".." in raw_cf
            or "/" in raw_cf
            or "\\" in raw_cf
            or "\x00" in raw_cf
            or not _SAFE_CAD_STL_FILE_RE.fullmatch(raw_cf)
        ):
            raise HTTPException(status_code=400, detail="Invalid cad_file")
        clean_cad_file = raw_cf

    clean_scan_file: Optional[str] = None
    if scan_file is not None and str(scan_file).strip():
        raw_sf = str(scan_file).strip()
        if (
            ".." in raw_sf
            or "/" in raw_sf
            or "\\" in raw_sf
            or "\x00" in raw_sf
            or raw_sf.lower() == "scan_canonical.stl"
            or not _SAFE_CAD_STL_FILE_RE.fullmatch(raw_sf)
        ):
            raise HTTPException(status_code=400, detail="Invalid scan_file")
        clean_scan_file = raw_sf

    out_dir = ensure_within_dir(SCANS_DIR, sdir / "output")
    scan_path: Optional[Path] = None
    if clean_scan_file is not None:
        explicit_scan = ensure_within_dir(out_dir, out_dir / clean_scan_file)
        if explicit_scan.is_file():
            scan_path = explicit_scan
    if scan_path is None:
        picked_scan = pick_part_model(out_dir, include_cad=False, include_edit=True)
        if picked_scan is not None and picked_scan.path.is_file():
            scan_path = ensure_within_dir(out_dir, picked_scan.path)

    cad_rb = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else {}
    rb_job_raw = str(cad_rb.get("job_id") or "").strip()
    rb_job_id = rb_job_raw if _SAFE_CAD_JOB_ID_RE.fullmatch(rb_job_raw) else None

    cad_path: Optional[Path] = None
    if clean_job_id is not None:
        job_dir = ensure_within_dir(sdir, sdir / "cad_job" / clean_job_id)
        target_name = clean_cad_file or "rebuilt_cad_mm.stl"
        cand = ensure_within_dir(job_dir, job_dir / target_name)
        if cand.is_file():
            cad_path = cand
        elif clean_cad_file is None:
            if job_dir.is_dir():
                for stl_cand in sorted(job_dir.glob("*.stl")):
                    if stl_cand.is_file():
                        cad_path = ensure_within_dir(job_dir, stl_cand)
                        break
            if cad_path is None and rb_job_id == clean_job_id:
                out_cad = ensure_within_dir(out_dir, out_dir / "rebuilt_cad_mm.stl")
                if out_cad.is_file():
                    cad_path = out_cad
    elif clean_cad_file is not None:
        out_cand = ensure_within_dir(out_dir, out_dir / clean_cad_file)
        if out_cand.is_file():
            cad_path = out_cand
        elif rb_job_id is not None:
            job_dir = ensure_within_dir(sdir, sdir / "cad_job" / rb_job_id)
            job_cand = ensure_within_dir(job_dir, job_dir / clean_cad_file)
            if job_cand.is_file():
                cad_path = job_cand
    else:
        out_cad = ensure_within_dir(out_dir, out_dir / "rebuilt_cad_mm.stl")
        if out_cad.is_file():
            cad_path = out_cad
        elif rb_job_id is not None:
            job_dir = ensure_within_dir(sdir, sdir / "cad_job" / rb_job_id)
            job_cand = ensure_within_dir(job_dir, job_dir / "rebuilt_cad_mm.stl")
            if job_cand.is_file():
                cad_path = job_cand

    return scan_path, cad_path


@app.get("/api/sessions/{session_id}/cad-view-alignment")
async def get_session_cad_view_alignment(
    session_id: str,
    cad_job_id: Optional[str] = None,
    cad_file: Optional[str] = None,
    scan_file: Optional[str] = None,
) -> Dict[str, Any]:
    """Return scale-invariant scan-to-CAD viewer alignment (cached by file mtime+size)."""
    data = _load_session(session_id)
    sdir = _session_dir(session_id)
    scan_path, cad_path = _resolve_cad_view_alignment_paths(
        sdir, data, cad_job_id=cad_job_id, cad_file=cad_file, scan_file=scan_file
    )
    if scan_path is None or cad_path is None or not scan_path.is_file() or not cad_path.is_file():
        return {"ok": True, "available": False}

    out_dir = ensure_within_dir(SCANS_DIR, sdir / "output")
    cache_path = ensure_within_dir(out_dir, out_dir / _CAD_VIEW_ALIGNMENT_CACHE_FILE)
    scan_st = scan_path.stat()
    cad_st = cad_path.stat()
    scan_rel = scan_path.relative_to(sdir).as_posix()
    cad_rel = cad_path.relative_to(sdir).as_posix()
    cache_key = (
        f"v{_CAD_VIEW_ALIGNMENT_VERSION}|"
        f"{scan_rel}|{scan_st.st_mtime_ns}|{scan_st.st_size}|"
        f"{cad_rel}|{cad_st.st_mtime_ns}|{cad_st.st_size}"
    )

    entries: Dict[str, Any] = {}
    if cache_path.is_file():
        try:
            raw_cache = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw_cache, dict) and isinstance(raw_cache.get("entries"), dict):
                entries = raw_cache["entries"]
        except (OSError, ValueError):
            entries = {}

    cached = entries.get(cache_key)
    if (
        isinstance(cached, dict)
        and "scan_to_cad_rotation" in cached
        and cached.get("alignment_version") == _CAD_VIEW_ALIGNMENT_VERSION
    ):
        return {"ok": True, "available": True, "view_alignment": cached}

    view_alignment = await asyncio.to_thread(compute_cad_view_alignment, str(scan_path), str(cad_path))

    entries[cache_key] = view_alignment
    if len(entries) > 16:
        for old_key in list(entries.keys())[:-16]:
            entries.pop(old_key, None)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp_cache = ensure_within_dir(out_dir, out_dir / f"{_CAD_VIEW_ALIGNMENT_CACHE_FILE}.tmp")
        tmp_cache.write_text(json.dumps({"entries": entries}, indent=2), encoding="utf-8")
        os.replace(tmp_cache, cache_path)
    except OSError:
        pass

    return {"ok": True, "available": True, "view_alignment": view_alignment}


@app.post("/api/sessions/{session_id}/settings", response_model=SessionResponse, response_model_exclude_unset=True)
async def update_session_settings(session_id: str, payload: Dict) -> Dict:
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["capture_mode"] = "single"
        data.pop("rig_calibration", None)
        if "name" in payload:
            name = str(payload["name"] or "").strip()[:120]
            if not name:
                raise HTTPException(status_code=400, detail="A project needs a name")
            data["name"] = name
        if "mat_preset" in payload and payload["mat_preset"] in PRESETS:
            data["mat_preset"] = payload["mat_preset"]
        if "printer_scale_factor" in payload:
            try:
                val = float(payload["printer_scale_factor"])
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="printer_scale_factor must be a number") from exc
            if 0.8 <= val <= 1.2:
                data["printer_scale_factor"] = round(val, 5)
        if "measured_caliper_mm" in payload:
            preset = PRESETS[data["mat_preset"]]
            try:
                measured = float(payload["measured_caliper_mm"])
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="measured_caliper_mm must be a number") from exc
            if measured > 10.0:
                # If the printed 100mm bar measures 99.6mm, true physical coords are 0.996 * nominal
                data["printer_scale_factor"] = round(measured / preset.caliper_bar_mm, 5)
        if "surface_mode" in payload:
            raw_sm = payload["surface_mode"]
            if not isinstance(raw_sm, str) or raw_sm.strip().lower() not in _SURFACE_MODES:
                raise HTTPException(
                    status_code=400,
                    detail=f"surface_mode must be one of: {', '.join(sorted(_SURFACE_MODES))}",
                )
            data["surface_mode"] = raw_sm.strip().lower()
        if "capture_profile" in payload:
            raw_cp = payload["capture_profile"]
            if not isinstance(raw_cp, str) or raw_cp.strip().lower() not in _CAPTURE_PROFILES:
                raise HTTPException(
                    status_code=400,
                    detail=f"capture_profile must be one of: {', '.join(sorted(_CAPTURE_PROFILES))}",
                )
            data["capture_profile"] = raw_cp.strip().lower()
        if "auto_pipeline" in payload and isinstance(payload["auto_pipeline"], dict):
            ap_update = dict(payload["auto_pipeline"])
            if "cad_ai_provider" in ap_update and ap_update["cad_ai_provider"] is not None:
                raw_prov = ap_update["cad_ai_provider"]
                if not isinstance(raw_prov, str):
                    raise HTTPException(status_code=400, detail="cad_ai_provider must be a string")
                prov_clean = raw_prov.strip().lower()
                if prov_clean and prov_clean not in PROVIDER_SPECS:
                    raise HTTPException(status_code=400, detail=f"Unknown cad_ai_provider '{prov_clean}'")
                ap_update["cad_ai_provider"] = prov_clean
            cad_ctx_provided = "cad_context" in ap_update
            if cad_ctx_provided and ap_update["cad_context"] is not None:
                try:
                    coerced_ctx = _coerce_cad_context(ap_update["cad_context"], strict=True)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                ap_update["cad_context"] = coerced_ctx
                if "cad_goal" not in ap_update and coerced_ctx and coerced_ctx.get("rebuild_goal"):
                    ap_update["cad_goal"] = coerced_ctx["rebuild_goal"]
            if "checkpoints" in ap_update and ap_update["checkpoints"] is not None:
                try:
                    validated_chk = normalize_checkpoints_config(ap_update["checkpoints"], strict=True)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                existing_chk = normalize_checkpoints_config((data.get("auto_pipeline") or {}).get("checkpoints"))
                ap_update["checkpoints"] = {**existing_chk, **validated_chk}
            elif "checkpoints" in ap_update and ap_update["checkpoints"] is None:
                raise HTTPException(status_code=400, detail="checkpoints must be an object mapping gate ids to booleans")
            if "ai_prescan_setup" in ap_update and not isinstance(ap_update["ai_prescan_setup"], bool):
                raise HTTPException(status_code=400, detail="ai_prescan_setup must be a boolean")
            if "skip_auto_pipelines" in ap_update and not isinstance(ap_update["skip_auto_pipelines"], bool):
                raise HTTPException(status_code=400, detail="skip_auto_pipelines must be a boolean")
            has_po_update = "pipeline_overrides" in ap_update
            has_skip_update = "skip_auto_pipelines" in ap_update
            existing_ap = data.get("auto_pipeline") if isinstance(data.get("auto_pipeline"), dict) else {}
            existing_po = pipelines.effective_pipeline_overrides(existing_ap)
            if has_po_update:
                try:
                    validated_po = pipelines.normalize_pipeline_overrides(ap_update["pipeline_overrides"], strict=True)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                ap_update["pipeline_overrides"] = validated_po
                ap_update["skip_auto_pipelines"] = validated_po["mode"] == "none"
            elif has_skip_update:
                if ap_update["skip_auto_pipelines"] is True:
                    ap_update["pipeline_overrides"] = {
                        **existing_po,
                        "mode": "none",
                    }
                else:
                    ap_update["pipeline_overrides"] = {
                        **existing_po,
                        "mode": "auto" if existing_po["mode"] == "none" else existing_po["mode"],
                    }
            prev_ctx = (data.get("auto_pipeline") or {}).get("cad_context")
            merged = dict(data.get("auto_pipeline") or {})
            merged.update(ap_update)
            if (
                not cad_ctx_provided
                and "cad_goal" in ap_update
                and isinstance(ap_update.get("cad_goal"), str)
                and ap_update["cad_goal"].strip() in CAD_CONTEXT_REBUILD_GOALS
                and isinstance(merged.get("cad_context"), dict)
            ):
                merged["cad_context"] = {
                    **merged["cad_context"],
                    "rebuild_goal": ap_update["cad_goal"].strip(),
                }
            data["auto_pipeline"] = _normalize_auto_pipeline(merged)
            cleared_gates = clear_disabled_checkpoint_waits(data)
            ap_state = data.get("autopilot_state")
            if (
                cleared_gates
                and isinstance(ap_state, dict)
                and ap_state.get("stage") == "awaiting_checkpoint"
                and str(ap_state.get("checkpoint") or "") in cleared_gates
            ):
                data["autopilot_state"] = {
                    "stage": "idle",
                    "message": "Checkpoint disabled",
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                }
            if cad_ctx_provided or data["auto_pipeline"].get("cad_context") != prev_ctx:
                data["last_cad_context"] = data["auto_pipeline"]["cad_context"]
        _save_session(session_id, data)
    checkpoint_summary = evaluate_checkpoint_states(data)
    resp_data = {**data, "checkpoint_summary": checkpoint_summary}
    await hub.broadcast(session_id, {"type": "session_updated", "session": resp_data})
    if "auto_pipeline" in payload:
        await hub.broadcast(
            session_id,
            {
                "type": "checkpoint_updated",
                "session_id": session_id,
                "workflow_checkpoints": data.get("workflow_checkpoints") or {},
                "checkpoint_summary": checkpoint_summary,
                "autopilot_state": data.get("autopilot_state"),
            },
        )
    return resp_data


_FRAME_META_MAX_BYTES = 4096
_FRAME_META_MAX_KEYS = 32
_FRAME_META_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,47}$")
_FRAME_META_MAX_STR_LEN = 64
_MOTION_META_STR_KEYS = frozenset(
    {"source", "reference_frame", "orientation", "device_orientation", "capture_mode", "quality"}
)
_MOTION_META_BOOL_KEYS = frozenset(
    {"valid", "calibrated", "heading_valid", "is_stable", "stationary"}
)
_MOTION_META_VEC3_KEYS = frozenset({"gravity"})
_MOTION_META_GRAVITY_ABS_MAX = 10.0
_CAMERA_META_STR_KEYS = frozenset(
    {
        "lens",
        "lens_type",
        "camera_position",
        "device_type",
        "focus_mode",
        "exposure_mode",
        "white_balance_mode",
        "color_space",
        "capture_mode",
        "source",
        "format",
        "orientation",
        "sensor_mode",
        "depth_source",
        "ps_group_id",
    }
)
_CAMERA_META_BOOL_KEYS = frozenset(
    {"ae_locked", "af_locked", "ae_wb_locked", "torch_on", "flash_fired", "has_depth", "stabilized", "hdr"}
)


def _parse_frame_meta(raw: Optional[str], *, kind: str) -> Optional[Dict[str, Any]]:
    """Parse and sanitize bounded JSON frame metadata from upload form fields."""
    if not raw or not isinstance(raw, str) or len(raw.encode("utf-8")) > _FRAME_META_MAX_BYTES:
        return None
    raw_str = raw.strip()
    if not raw_str:
        return None
    try:
        parsed = json.loads(raw_str)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(parsed, dict):
        return None
    if kind == "motion":
        str_keys, bool_keys = _MOTION_META_STR_KEYS, _MOTION_META_BOOL_KEYS
    else:
        str_keys, bool_keys = _CAMERA_META_STR_KEYS, _CAMERA_META_BOOL_KEYS
    clean: Dict[str, Any] = {}
    for k, v in parsed.items():
        if len(clean) >= _FRAME_META_MAX_KEYS:
            break
        if not isinstance(k, str) or not _FRAME_META_KEY_RE.fullmatch(k):
            continue
        if kind == "motion" and k in _MOTION_META_VEC3_KEYS:
            if not isinstance(v, list) or len(v) != 3:
                continue
            vec3: List[float] = []
            valid_vec = True
            for elem in v:
                if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                    valid_vec = False
                    break
                try:
                    fv = float(elem)
                except OverflowError:
                    valid_vec = False
                    break
                if not math.isfinite(fv):
                    valid_vec = False
                    break
                clamped = max(-_MOTION_META_GRAVITY_ABS_MAX, min(_MOTION_META_GRAVITY_ABS_MAX, fv))
                vec3.append(round(clamped, 4))
            if valid_vec:
                clean[k] = vec3
            continue
        if kind == "camera" and k == "calibration_intrinsics":
            if isinstance(v, list):
                if len(v) == 9 and all(not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(float(x)) for x in v):
                    clean[k] = [round(float(x), 6) for x in v]
                elif len(v) == 3 and all(
                    isinstance(row, list)
                    and len(row) == 3
                    and all(not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(float(x)) for x in row)
                    for row in v
                ):
                    clean[k] = [[round(float(x), 6) for x in row] for row in v]
            continue
        if kind == "camera" and k == "calibration_ref_dims":
            if (
                isinstance(v, list)
                and len(v) == 2
                and all(not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(float(x)) and float(x) > 0 for x in v)
            ):
                clean[k] = [int(round(float(v[0]))), int(round(float(v[1])))]
            continue
        if isinstance(v, bool):
            if k in bool_keys:
                clean[k] = v
        elif isinstance(v, (int, float)):
            try:
                fv = float(v)
            except OverflowError:
                continue
            if kind == "camera" and k == "capture_t_ms":
                if not math.isfinite(fv) or fv < 0.0 or fv > 1e15:
                    continue
                clean[k] = int(v) if isinstance(v, int) else round(fv, 3)
                continue
            if kind == "camera" and k == "exposure_s":
                if not math.isfinite(fv) or fv < 0.0 or fv > 60.0:
                    continue
                clean[k] = round(fv, 8)
                continue
            if kind == "camera" and k == "iso":
                if not math.isfinite(fv) or fv <= 0.0 or fv > 1_000_000.0:
                    continue
                clean[k] = int(v) if isinstance(v, int) else round(fv, 2)
                continue
            if kind == "camera" and k == "led_mask":
                if not isinstance(v, int) or not (0 <= v <= 15):
                    continue
                clean[k] = int(v)
                continue
            if not math.isfinite(fv) or abs(fv) > 1e9:
                continue
            clean[k] = int(v) if isinstance(v, int) else round(fv, 4)
        elif isinstance(v, str) and k in str_keys:
            sv = v.strip()
            if not sv or len(sv) > _FRAME_META_MAX_STR_LEN:
                continue
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in sv):
                continue
            if kind == "camera" and k == "depth_source":
                norm_ds = _normalize_depth_source(sv)
                if norm_ds is not None:
                    clean[k] = norm_ds
                continue
            clean[k] = sv
    return clean or None


def _validate_upload_id(raw: str) -> str:
    """Phone-generated unique ID per photo; lets the phone safely resend when it never saw our reply."""
    upload_id = (raw or "").strip()
    if upload_id and not _UPLOAD_ID_RE.fullmatch(upload_id):
        raise HTTPException(status_code=400, detail="Invalid upload_id")
    return upload_id


def _find_uploaded_frame(session_id: str, upload_id: str) -> Optional[Dict]:
    frames = _load_session_readonly(session_id).get("frames", [])
    return next((f for f in frames if f.get("upload_id") == upload_id), None)


@app.post("/api/sessions/{session_id}/upload")
async def upload_frame(
    session_id: str,
    file: UploadFile = File(...),
    camera_role: str = Form("single"),
    pair_id: str = Form(""),
    device_name: str = Form("iPhone"),
    capture_skew_ms: float = Form(0.0),
    depth_file: Optional[UploadFile] = File(None),
    depth_meta: Optional[str] = Form(None),
    motion_meta: Optional[str] = Form(None),
    camera_meta: Optional[str] = Form(None),
    upload_id: str = Form(""),
    sensor_mode: Optional[str] = Form(None),
    depth_source: Optional[str] = Form(None),
    led_mask: Optional[int] = Form(None),
    ps_group_id: Optional[str] = Form(None),
    exposure_s: Optional[float] = Form(None),
    iso: Optional[float] = Form(None),
) -> Dict:
    args = (
        session_id,
        file,
        pair_id,
        device_name,
        capture_skew_ms,
        depth_file,
        depth_meta,
        motion_meta,
        camera_meta,
    )
    capture_extras = {
        "sensor_mode": sensor_mode,
        "depth_source": depth_source,
        "led_mask": led_mask,
        "ps_group_id": ps_group_id,
        "exposure_s": exposure_s,
        "iso": iso,
    }
    safe_upload_id = _validate_upload_id(upload_id)
    if not safe_upload_id:
        return await _ingest_frame(*args, capture_extras=capture_extras)
    async with hub.upload_id_lock(session_id, safe_upload_id):
        existing = _find_uploaded_frame(session_id, safe_upload_id)
        return existing or await _ingest_frame(*args, upload_id=safe_upload_id, capture_extras=capture_extras)


async def _ingest_frame(
    session_id: str,
    file: UploadFile,
    pair_id: str,
    device_name: str,
    capture_skew_ms: float,
    depth_file: Optional[UploadFile],
    depth_meta: Optional[str],
    motion_meta: Optional[str] = None,
    camera_meta: Optional[str] = None,
    *,
    upload_id: str = "",
    capture_extras: Optional[Dict[str, Any]] = None,
) -> Dict:
    data = _load_session(session_id)
    sdir = _session_dir(session_id)

    ext = _validate_image_extension(file.filename, ".jpg")

    frame_id = f"f_{uuid.uuid4().hex[:8]}"
    # Single-phone architecture: normalize any legacy role string cleanly to "single"
    role = "single"
    safe_pair_id = _sanitize_token(pair_id)
    if safe_pair_id and (session_id, safe_pair_id) in hub.active_vision_inspect_waiters:
        intercepted = await active_vision_routes.handle_cad_inspect_upload(
            session_id=session_id,
            pair_id=safe_pair_id,
            file=file,
            depth_file=depth_file,
            depth_meta=depth_meta,
            device_name=device_name,
            capture_skew_ms=capture_skew_ms,
        )
        if intercepted is not None:
            return intercepted
    if safe_pair_id and (session_id, safe_pair_id) in hub.prescan_probe_waiters:
        intercepted = await prescan_setup_routes.handle_prescan_probe_upload(
            session_id=session_id,
            pair_id=safe_pair_id,
            file=file,
            depth_file=depth_file,
            depth_meta=depth_meta,
            camera_meta=camera_meta,
            device_name=device_name,
            capture_skew_ms=capture_skew_ms,
        )
        if intercepted is not None:
            return intercepted
    stem = f"{safe_pair_id}_{role}_{frame_id}" if safe_pair_id else f"{role}_{frame_id}"
    frame_path = ensure_within_dir(sdir / "frames", sdir / "frames" / f"{stem}{ext}")
    thumb_path = ensure_within_dir(sdir / "thumbs", sdir / "thumbs" / f"{stem}.jpg")

    raw_bytes = await read_upload_limited(file)
    await asyncio.to_thread(frame_path.write_bytes, raw_bytes)
    del raw_bytes

    # Optional native iOS TrueDepth / LiDAR float32 depth sidecar!
    has_native_depth = False
    if depth_file is not None and depth_meta:
        depth_bytes = await read_upload_limited(depth_file)
        depth_bin_path = ensure_within_dir(sdir / "frames", sdir / "frames" / f"{stem}_depth.bin")
        depth_json_path = ensure_within_dir(sdir / "frames", sdir / "frames" / f"{stem}_depth.json")
        await asyncio.to_thread(depth_bin_path.write_bytes, depth_bytes)
        await asyncio.to_thread(depth_json_path.write_text, depth_meta)
        has_native_depth = True

    parsed_motion_meta = _parse_frame_meta(motion_meta, kind="motion")
    parsed_camera_meta = _parse_frame_meta(camera_meta, kind="camera")

    # Skip redundant 2nd ArUco+CLAHE pass when a handheld session already has >=3 frames with 0 mat markers
    active_pass_hint = 2 if data.get("active_scan_pass") == 2 else 1
    existing_frames = _frames_for_pass(data.get("frames") or [], active_pass_hint)
    confirmed_no_mat = (
        len(existing_frames) >= 3
        and not any(
            int(((f.get("analysis") or {}).get("pose") or {}).get("detected_markers") or 0) >= 2
            for f in existing_frames
        )
    )

    # Single-pass decode: generates thumbnail AND runs fast ArUco + optical analysis in one read!
    analysis = await asyncio.to_thread(
        analyze_frame,
        frame_path,
        data.get("mat_preset", "standard"),
        float(data.get("printer_scale_factor", 1.0)),
        thumb_path,
        enable_clahe_fallback=not confirmed_no_mat,
        camera_meta=parsed_camera_meta,
    )

    frame_record = {
        "id": frame_id,
        "filename": frame_path.name,
        "thumb_url": f"/api/sessions/{session_id}/thumbs/{thumb_path.name}",
        "image_url": f"/api/sessions/{session_id}/frames/{frame_path.name}",
        "camera_role": role,
        "pair_id": safe_pair_id or None,
        "device_name": device_name,
        "capture_skew_ms": round(float(capture_skew_ms), 2),
        "has_native_depth": has_native_depth,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "analysis": analysis,
    }
    if upload_id:
        frame_record["upload_id"] = upload_id
    if parsed_motion_meta:
        frame_record["motion_meta"] = parsed_motion_meta
    if parsed_camera_meta:
        frame_record["camera_meta"] = parsed_camera_meta
    rig_pose = hub.shot_rig_poses.pop((session_id, safe_pair_id), None) if safe_pair_id else None
    shot_capture_meta: Dict[str, Any] = {}
    if isinstance(rig_pose, dict):
        rig_pose = dict(rig_pose)
        for _k in ("sensor_mode", "depth_source", "led_mask", "ps_group_id"):
            if _k in rig_pose:
                shot_capture_meta[_k] = rig_pose.pop(_k)
        if rig_pose.get("active_vision_nbv") is True:
            frame_record["active_vision_nbv"] = True
    if rig_pose is None:
        active_beacon = hub.sweep_beacons.get(session_id)
        cap_t_ms = parsed_camera_meta.get("capture_t_ms") if isinstance(parsed_camera_meta, dict) else None
        if active_beacon is not None and cap_t_ms is not None:
            interp = active_beacon.interpolate_angle(float(cap_t_ms))
            if interp is not None:
                rig_pose = {
                    "turntable_deg": round(float(interp["turntable_deg"]), 2),
                    "arm_deg": round(float(interp["arm_deg"]), 1),
                    "from_autoscan": True,
                    "manual_arm": False,
                    "from_sweep_beacon": True,
                    "capture_t_ms": cap_t_ms,
                }
    if rig_pose is None and hub.rig.connected and not hub.rig.is_simulated:
        rig_pose = {
            "turntable_deg": round(float(hub.rig.turntable_deg), 2),
            "arm_deg": round(float(hub.rig.arm_deg), 1),
            "from_autoscan": False,
        }
    if rig_pose is not None:
        frame_record["rig_pose"] = rig_pose

    # Contract W3-B: preserve optional sensor_mode, depth_source, led_mask, ps_group_id, exposure_s, iso on frame records.
    extras = capture_extras or {}
    cam_dict = parsed_camera_meta if isinstance(parsed_camera_meta, dict) else {}
    for str_field in ("sensor_mode", "ps_group_id"):
        raw_val = extras.get(str_field)
        if raw_val is None:
            raw_val = cam_dict.get(str_field)
        if raw_val is None:
            raw_val = shot_capture_meta.get(str_field)
        clean_str = _sanitize_short_token(raw_val)
        if clean_str is not None:
            frame_record[str_field] = clean_str

    raw_depth_src = extras.get("depth_source")
    if raw_depth_src is None:
        raw_depth_src = cam_dict.get("depth_source")
    if raw_depth_src is None:
        raw_depth_src = shot_capture_meta.get("depth_source")
    norm_depth_src = _normalize_depth_source(raw_depth_src)
    if norm_depth_src is not None:
        frame_record["depth_source"] = norm_depth_src

    raw_led = extras.get("led_mask")
    if raw_led is None:
        raw_led = cam_dict.get("led_mask")
    if raw_led is None:
        raw_led = shot_capture_meta.get("led_mask")
    if raw_led is not None and not isinstance(raw_led, bool):
        try:
            led_int = int(raw_led)
            if 0 <= led_int <= 15:
                frame_record["led_mask"] = led_int
        except (TypeError, ValueError):
            pass

    raw_exp = extras.get("exposure_s")
    if raw_exp is None:
        raw_exp = cam_dict.get("exposure_s")
    if raw_exp is not None and not isinstance(raw_exp, bool):
        try:
            exp_f = float(raw_exp)
            if math.isfinite(exp_f) and 0.0 <= exp_f <= 60.0:
                frame_record["exposure_s"] = round(exp_f, 8)
        except (TypeError, ValueError, OverflowError):
            pass

    raw_iso = extras.get("iso")
    if raw_iso is None:
        raw_iso = cam_dict.get("iso")
    if raw_iso is not None and not isinstance(raw_iso, bool):
        try:
            iso_f = float(raw_iso)
            if math.isfinite(iso_f) and 0.0 < iso_f <= 1_000_000.0:
                frame_record["iso"] = int(raw_iso) if isinstance(raw_iso, int) else round(iso_f, 2)
        except (TypeError, ValueError, OverflowError):
            pass

    # Serialize session.json read-modify-write under per-session lock so concurrent burst/focus uploads never clobber!
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        active_pass = 2 if data.get("active_scan_pass") == 2 else 1
        if active_pass == 2:
            frame_record["scan_pass"] = 2
        data["capture_mode"] = "single"
        data.pop("rig_calibration", None)
        data["frames"].append(frame_record)
        data["coverage"] = compute_coverage_radar(_frames_for_pass(data["frames"], active_pass))
        if active_pass == 2 and isinstance(data.get("flip_pass"), dict):
            if data["flip_pass"].get("status") in ("ready_to_capture", "paused", "stitched", "failed"):
                data["flip_pass"]["status"] = "capturing"
        _sync_flip_pass_counts(data)
        _save_session(session_id, data)
        cov = data["coverage"]
        frame_count = len(data["frames"])

    auto_state = hub.auto_scans.get(session_id)
    if (
        isinstance(auto_state, dict)
        and auto_state.get("status") == "running"
        and auto_state.get("capture_mode") == "continuous_sweep"
    ):
        auto_state["captured_photos"] = int(auto_state.get("captured_photos") or 0) + 1
    if (
        isinstance(auto_state, dict)
        and auto_state.get("status") in ("running", "waiting_for_arm")
        and analysis.get("verdict") != "reject"
    ):
        q_meta = analysis.get("quality") or {}
        known_luma = q_meta.get("mean_luma")
        hub.prestage_manager.schedule_frame(
            session_id,
            frame_path,
            sdir / ("recon_input_pass2" if active_pass == 2 else "recon_input"),
            lens_profile=data.get("lens_profile"),
            max_dim=_resolve_recon_max_image_dim(
                str(auto_state.get("detail") or "full"),
                frame_count=int(auto_state.get("total_shots") or 0),
                explicit=False,
            ),
            enhance_low_light=confirmed_no_mat,
            frame_maybe_dim=(known_luma is None) or (float(known_luma) < 92.0),
        )

    # Bounded capture-time live Visual Hull carving (lazy-imported; defers cleanly if free RAM < 3.0 GB)
    if analysis.get("verdict") != "reject":
        hub.live_hull_manager.schedule_frame(
            session_id,
            sdir,
            frame_record,
            frame_path=frame_path,
            thumb_path=thumb_path,
            mat_preset=str(data.get("mat_preset") or "standard"),
            coverage_pct=float(cov.get("overall_coverage_pct") or 0.0),
            broadcaster=hub.live_mesh_broadcaster,
        )

    delta_payload: Dict[str, Any] = {
        "frame_id": frame_id,
        "filename": frame_path.name,
        "thumb_url": frame_record["thumb_url"],
        "verdict": analysis.get("verdict"),
        "quality_score": analysis.get("quality_score"),
        "detected_markers": int((analysis.get("pose") or {}).get("detected_markers") or 0),
        "has_native_depth": has_native_depth,
    }
    for _opt_k in ("led_mask", "ps_group_id", "sensor_mode", "depth_source"):
        if _opt_k in frame_record:
            delta_payload[_opt_k] = frame_record[_opt_k]

    await hub.broadcast(session_id, {
        "type": "frame_added",
        "frame": frame_record,
        "coverage": cov,
        "frame_count": frame_count,
        "delta": delta_payload,
    })

    # Wake automated ESP32 multi-angle scan orchestrator if waiting for this shot!
    if safe_pair_id:
        waiter = hub.upload_waiters.get((session_id, safe_pair_id))
        if waiter is not None:
            ev, rec_list = waiter
            rec_list.append(frame_record)
            ev.set()

    return frame_record


MAX_BATCH_UPLOAD_FILES = max(1, int(os.environ.get("ORBITSCAN_MAX_BATCH_FILES", "200")))


@app.post("/api/sessions/{session_id}/import-batch")
async def import_batch_photos(
    session_id: str,
    files: List[UploadFile] = File(...),
    camera_role: str = Form("single"),
    device_name: str = Form("iPhone 48MP Import"),
) -> Dict:
    """Import native 48MP HEIC/JPG photos from an iPhone and analyze in parallel across Apple Silicon cores."""
    data = _load_session(session_id)
    if len(files) > MAX_BATCH_UPLOAD_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"Batch upload limit exceeded ({len(files)} files; max {MAX_BATCH_UPLOAD_FILES} per request).",
        )
    sdir = _session_dir(session_id)
    role = "single"

    # Parallel multi-core processing across Apple Silicon performance cores (~5x faster on 48MP HEIC batches!)
    preset_name = data.get("mat_preset", "standard")
    scale_factor = float(data.get("printer_scale_factor", 1.0))
    staged: List[tuple[str, Path, Path, str]] = []
    for f in files:
        ext = Path(f.filename or "photo.heic").suffix.lower()
        if ext not in ALLOWED_IMAGE_EXTS:
            continue
        frame_id = f"f_{uuid.uuid4().hex[:8]}"
        stem = f"imp_{role}_{frame_id}"
        frame_path = ensure_within_dir(sdir / "frames", sdir / "frames" / f"{stem}{ext}")
        thumb_path = ensure_within_dir(sdir / "thumbs", sdir / "thumbs" / f"{stem}.jpg")
        raw_bytes = await read_upload_limited(f)
        await asyncio.to_thread(frame_path.write_bytes, raw_bytes)
        del raw_bytes
        staged.append((frame_id, frame_path, thumb_path, ext))

    sem = asyncio.Semaphore(min(6, os.cpu_count() or 4))

    async def _analyze_one(item: tuple[str, Path, Path, str]) -> Dict:
        frame_id, frame_path, thumb_path, ext = item
        async with sem:
            analysis = await asyncio.to_thread(
                analyze_frame, frame_path, preset_name, scale_factor, thumb_path
            )
            has_depth = await asyncio.to_thread(_detect_heic_native_depth, frame_path) if ext in (".heic", ".heif") else False
        return {
            "id": frame_id,
            "filename": frame_path.name,
            "thumb_url": f"/api/sessions/{session_id}/thumbs/{thumb_path.name}",
            "image_url": f"/api/sessions/{session_id}/frames/{frame_path.name}",
            "camera_role": role,
            "pair_id": None,
            "device_name": analysis.get("exif", {}).get("Model") or device_name,
            "capture_skew_ms": 0.0,
            "has_native_depth": has_depth,
            "uploaded_at": datetime.now().isoformat(timespec="seconds"),
            "analysis": analysis,
        }

    imported = list(await asyncio.gather(*(_analyze_one(item) for item in staged)))

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["capture_mode"] = "single"
        data.pop("rig_calibration", None)
        data["frames"].extend(imported)
        data["coverage"] = compute_coverage_radar(data["frames"])
        _save_session(session_id, data)

    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"imported_count": len(imported), "total_frames": len(data["frames"])}


ALLOWED_MESH_EXTS = {".obj", ".stl", ".ply", ".3mf"}
MAX_MESH_UPLOAD_BYTES = 120 * 1024 * 1024


def _import_existing_mesh_sync(
    raw_path: Path,
    out_dir: Path,
    *,
    auto_scale_meters: bool = True,
) -> Dict[str, Any]:
    """Load an existing .obj/.stl/.ply/.3mf scan mesh, auto-convert meters->mm, and export standard OrbitScan STLs."""
    import numpy as np
    import trimesh

    loaded = trimesh.load(str(raw_path), force="mesh")
    if isinstance(loaded, trimesh.Scene):
        geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0]
        if not geoms:
            raise ValueError("Uploaded 3D file contains no mesh geometry.")
        mesh = trimesh.util.concatenate(geoms)
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise ValueError("Unsupported 3D mesh format.")

    if len(mesh.vertices) < 3 or len(mesh.faces) < 1:
        raise ValueError("Uploaded mesh is empty (no triangles).")

    raw_extents = [round(float(v), 4) for v in mesh.extents]
    max_raw = float(np.max(mesh.extents))
    auto_scaled_from_meters = False
    scale_factor = 1.0
    if auto_scale_meters and 0.0 < max_raw < 2.5:
        mesh = mesh.copy()
        mesh.apply_scale(1000.0)
        auto_scaled_from_meters = True
        scale_factor = 1000.0

    # Center XY at origin and place lowest Z at 0 for clean viewport display
    bounds = mesh.bounds
    cx = float((bounds[0][0] + bounds[1][0]) * 0.5)
    cy = float((bounds[0][1] + bounds[1][1]) * 0.5)
    zmin = float(bounds[0][2])
    mesh = mesh.copy()
    mesh.apply_translation([-cx, -cy, -zmin])

    out_dir.mkdir(parents=True, exist_ok=True)
    _invalidate_derived_outputs(out_dir)
    cad_stl = ensure_within_dir(out_dir, out_dir / "print_ready_cad_mm.stl")
    cal_stl = ensure_within_dir(out_dir, out_dir / "calibrated_part_mm.stl")
    cal_obj = ensure_within_dir(out_dir, out_dir / "calibrated_part_mm.obj")
    mesh.export(str(cad_stl), file_type="stl")
    shutil.copy2(cad_stl, cal_stl)
    mesh.export(str(cal_obj), file_type="obj")

    ext = [round(float(v), 2) for v in mesh.extents]
    dims = {"x": ext[0], "y": ext[1], "z": ext[2]}
    watertight = bool(mesh.is_watertight)
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 2) if watertight else None
    tri_count = int(len(mesh.faces))
    vert_count = int(len(mesh.vertices))

    report: Dict[str, Any] = {
        "calibrated": False,
        "scale_verified": False,
        "calibration_method": "imported_mesh_native_units",
        "scale_source": "auto_meters_to_mm" if auto_scaled_from_meters else "imported_mesh_mm",
        "auto_scaled_from_meters": auto_scaled_from_meters,
        "import_scale_factor": scale_factor,
        "raw_extents": raw_extents,
        "dimensions_mm": dims,
        "watertight": watertight,
        "is_watertight": watertight,
        "vertices": vert_count,
        "vertex_count": vert_count,
        "faces": tri_count,
        "triangle_count": tri_count,
        "volume_cm3": vol_cm3,
        "rms_error_mm": None,
        "imported_filename": raw_path.name,
        "outputs": {
            "cad_stl": str(cad_stl),
            "stl": str(cal_stl),
            "obj": str(cal_obj),
            "imported_raw": str(raw_path),
        },
    }
    try:
        report["printer_fit"] = check_part_fit(dims)
    except ValueError:
        pass
    return report


@app.post("/api/sessions/{session_id}/import-mesh")
async def import_existing_mesh(
    session_id: str,
    file: UploadFile = File(...),
    auto_scale_meters: bool = Form(True),
) -> Dict[str, Any]:
    """Import an existing 3D scan mesh (.obj/.stl/.ply/.3mf) directly into a session for viewing, CAD rebuild, and extensions."""
    _load_session(session_id)
    sdir = _session_dir(session_id)
    out_dir = ensure_within_dir(sdir, sdir / "output")
    out_dir.mkdir(parents=True, exist_ok=True)

    orig_name = Path(file.filename or "scan.obj").name
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_MESH_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported mesh format '{ext or '(none)'}'. Supported: .obj, .stl, .ply, .3mf",
        )

    raw_bytes = await read_upload_limited(file, max_bytes=MAX_MESH_UPLOAD_BYTES)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded mesh file is empty.")

    raw_path = ensure_within_dir(out_dir, out_dir / f"imported_raw{ext}")
    await asyncio.to_thread(raw_path.write_bytes, raw_bytes)
    del raw_bytes

    try:
        report = await asyncio.to_thread(
            _import_existing_mesh_sync,
            raw_path,
            out_dir,
            auto_scale_meters=bool(auto_scale_meters),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Failed to parse 3D mesh: {str(exc)[:220]}") from exc

    report["imported_original_name"] = orig_name
    dims = report["dimensions_mm"]
    scale_note = (
        f"Auto-converted meters → mm (×1000 from {report['raw_extents'][0]:.3f}×{report['raw_extents'][1]:.3f}×{report['raw_extents'][2]:.3f} m)."
        if report.get("auto_scaled_from_meters")
        else "Imported at native millimeter scale."
    )
    job = {
        "status": "completed",
        "stage": "done",
        "engine_stage": "done",
        "progress": 1.0,
        "eta_seconds": 0.0,
        "elapsed_seconds": 0.0,
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "log": [
            f"Imported existing 3D mesh '{orig_name}' ({report['vertices']:,} verts, {report['faces']:,} faces).",
            scale_note,
            f"Ready for Mesh → CAD & Extensions! Part size: {dims['x']} × {dims['y']} × {dims['z']} mm.",
        ],
    }

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["metrology"] = report
        data["reconstruction"] = job
        _save_session(session_id, data)

    await mesh_edit_sessions.scan_changed(session_id)
    await hub.broadcast(session_id, {"type": "reconstruction_complete", "job": job, "metrology": report})
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {
        "ok": True,
        "session_id": session_id,
        "imported_filename": orig_name,
        "auto_scaled_from_meters": report["auto_scaled_from_meters"],
        "metrology": report,
        "stl_url": f"/api/sessions/{session_id}/artifacts/print_ready_cad_mm.stl",
    }


@app.post("/api/sessions/{session_id}/import-reference-photos")
async def import_reference_photos(
    session_id: str,
    files: List[UploadFile] = File(...),
) -> Dict[str, Any]:
    """Attach optional reference photos (close-ups, caliper/ruler shots) to a scan session and pack photos_sheet.png."""
    _load_session(session_id)
    sdir = _session_dir(session_id)
    ref_dir = ensure_within_dir(sdir, sdir / "ref_photos")
    ref_dir.mkdir(parents=True, exist_ok=True)
    out_dir = ensure_within_dir(sdir, sdir / "output")
    out_dir.mkdir(parents=True, exist_ok=True)

    saved: List[Path] = []
    for f in files[:24]:
        orig = Path(f.filename or "ref.jpg").name
        ext = Path(orig).suffix.lower()
        if ext not in ALLOWED_IMAGE_EXTS:
            continue
        safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(orig).stem)[:48] or "ref"
        dest = ensure_within_dir(ref_dir, ref_dir / f"{safe_stem}_{uuid.uuid4().hex[:6]}{ext}")
        raw_bytes = await read_upload_limited(f)
        if not raw_bytes:
            continue
        await asyncio.to_thread(dest.write_bytes, raw_bytes)
        del raw_bytes
        saved.append(dest)

    all_refs = sorted(
        p for p in ref_dir.iterdir()
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in ALLOWED_IMAGE_EXTS
    )
    sheet_url: Optional[str] = None
    if all_refs:
        sheet_path = ensure_within_dir(out_dir, out_dir / "photos_sheet.png")
        try:
            def _pack_sheet() -> bool:
                import sys

                mk_src = str(Path(__file__).resolve().parent.parent / "tools" / "meshkit" / "src")
                if mk_src not in sys.path:
                    sys.path.insert(0, mk_src)
                from meshkit.image_analysis import photo_contact_sheet

                photo_contact_sheet([str(p) for p in all_refs], str(sheet_path))
                return sheet_path.is_file()

            if await asyncio.to_thread(_pack_sheet):
                sheet_url = f"/api/sessions/{session_id}/artifacts/photos_sheet.png"
        except Exception:
            sheet_url = None

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["reference_photos"] = [p.name for p in all_refs]
        data["reference_photos_sheet_url"] = sheet_url
        _save_session(session_id, data)

    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {
        "ok": True,
        "session_id": session_id,
        "uploaded_count": len(saved),
        "total_reference_photos": len(all_refs),
        "reference_photos": [p.name for p in all_refs],
        "photos_sheet_url": sheet_url,
    }


WORKFLOW_PREFS_FILE = SCANS_DIR / "_workflow_prefs.json"
_DEFAULT_WORKFLOW_PREFS_FILE = WORKFLOW_PREFS_FILE
_WORKFLOW_MATERIALS: Dict[str, str] = {
    "petg": "PETG",
    "petg-cf": "PETG-CF",
    "asa": "ASA",
    "pla": "PLA",
    "tpu": "TPU",
}
_WORKFLOW_PREFS_BOOL_KEYS: tuple[str, ...] = (
    "auto_launch_next_step",
    "require_independent_review",
    "default_cad_include_scan_photos",
    "default_autopilot_enabled",
    "default_autopilot_auto_cad",
    "default_autopilot_nbv_infill",
    "default_ai_prescan_setup",
    "skip_preflight_when_defaults_ready",
)
DEFAULT_WORKFLOW_PREFS: Dict[str, Any] = {
    "default_next_step": "cad_agent",
    "auto_launch_next_step": False,
    "require_independent_review": True,
    "default_mat_preset": "standard",
    "default_material": "PETG",
    "default_support_material": "off",
    "default_checkpoints": dict(DEFAULT_CHECKPOINTS),
    "default_cad_goal": "exact_replica",
    "default_cad_feature_flags": [],
    "default_cad_include_scan_photos": True,
    "default_cad_scan_photo_count": 8,
    "default_surface_mode": "standard",
    "default_capture_profile": "standard_rear_1x",
    "default_autopilot_enabled": False,
    "default_autopilot_auto_cad": True,
    "default_autopilot_nbv_infill": False,
    "default_ai_prescan_setup": False,
    "skip_preflight_when_defaults_ready": False,
}


def _workflow_prefs_path() -> Path:
    if WORKFLOW_PREFS_FILE != _DEFAULT_WORKFLOW_PREFS_FILE:
        return WORKFLOW_PREFS_FILE
    return SCANS_DIR / "_workflow_prefs.json"


def _is_valid_workflow_next_step(step: str) -> bool:
    if not step or any(ord(ch) < 32 or ord(ch) == 127 for ch in step):
        return False
    return (
        step in ("cad_agent", "manual")
        or (step.startswith("extension:") and len(step) > len("extension:"))
        or (step.startswith("pipeline:") and len(step) > len("pipeline:"))
    )


_MAX_WORKFLOW_PREFS_BYTES = 256 * 1024


def _load_workflow_prefs() -> Dict[str, Any]:
    prefs = {
        **DEFAULT_WORKFLOW_PREFS,
        "default_cad_feature_flags": list(DEFAULT_WORKFLOW_PREFS["default_cad_feature_flags"]),
        "default_checkpoints": dict(DEFAULT_WORKFLOW_PREFS["default_checkpoints"]),
    }
    p = _workflow_prefs_path()
    if p.parent.is_symlink() or p.is_symlink() or not p.is_file():
        return prefs
    try:
        if p.stat().st_size > _MAX_WORKFLOW_PREFS_BYTES:
            return prefs
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return prefs
    if not isinstance(raw, dict):
        return prefs
    raw_step = raw.get("default_next_step")
    if isinstance(raw_step, str):
        step = raw_step.strip()
        if _is_valid_workflow_next_step(step):
            prefs["default_next_step"] = step[:120]
    raw_mat_preset = raw.get("default_mat_preset")
    if isinstance(raw_mat_preset, str) and raw_mat_preset.strip() in PRESETS:
        prefs["default_mat_preset"] = raw_mat_preset.strip()
    raw_mat = raw.get("default_material")
    if isinstance(raw_mat, str):
        mat_canon = _WORKFLOW_MATERIALS.get(raw_mat.strip().lower())
        if mat_canon is not None:
            prefs["default_material"] = mat_canon
    prefs["default_support_material"] = _normalize_support_material(raw.get("default_support_material"))
    prefs["default_checkpoints"] = normalize_checkpoints_config(raw.get("default_checkpoints"), strict=False)
    raw_goal = raw.get("default_cad_goal")
    if isinstance(raw_goal, str) and raw_goal.strip() in CAD_CONTEXT_REBUILD_GOALS:
        prefs["default_cad_goal"] = raw_goal.strip()
    raw_flags = raw.get("default_cad_feature_flags")
    if isinstance(raw_flags, list):
        prefs["default_cad_feature_flags"] = list(
            dict.fromkeys(
                flag for flag in raw_flags if isinstance(flag, str) and flag in CAD_CONTEXT_FEATURE_FLAGS
            )
        )
    raw_cnt = raw.get("default_cad_scan_photo_count")
    if isinstance(raw_cnt, int) and not isinstance(raw_cnt, bool):
        prefs["default_cad_scan_photo_count"] = max(4, min(16, raw_cnt))
    raw_sm = raw.get("default_surface_mode")
    if isinstance(raw_sm, str) and raw_sm.strip().lower() in _SURFACE_MODES:
        prefs["default_surface_mode"] = raw_sm.strip().lower()
    raw_cp = raw.get("default_capture_profile")
    if isinstance(raw_cp, str) and raw_cp.strip().lower() in _CAPTURE_PROFILES:
        prefs["default_capture_profile"] = raw_cp.strip().lower()
    for bool_key in _WORKFLOW_PREFS_BOOL_KEYS:
        val = raw.get(bool_key)
        if isinstance(val, bool):
            prefs[bool_key] = val
    return prefs


def _save_workflow_prefs(prefs: Dict[str, Any]) -> Dict[str, Any]:
    p = _workflow_prefs_path()
    if p.parent.is_symlink() or p.is_symlink():
        raise HTTPException(
            status_code=400,
            detail="Refusing to write workflow preferences to a symlink",
        )
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / f".workflow_prefs.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
    if tmp.is_symlink():
        raise HTTPException(
            status_code=400,
            detail="Refusing to write workflow preferences temp file through a symlink",
        )
    try:
        tmp.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
        if p.parent.is_symlink() or p.is_symlink():
            raise HTTPException(
                status_code=400,
                detail="Refusing to write workflow preferences to a symlink",
            )
        os.replace(tmp, p)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return prefs


@app.get("/api/workflow/preferences")
async def get_workflow_preferences() -> Dict[str, Any]:
    return _load_workflow_prefs()


@app.post("/api/workflow/preferences")
async def update_workflow_preferences(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    cur = _load_workflow_prefs()
    if "default_next_step" in payload:
        raw_step = payload["default_next_step"]
        if not isinstance(raw_step, str):
            raise HTTPException(status_code=400, detail="Invalid default_next_step value")
        step = raw_step.strip()
        if not _is_valid_workflow_next_step(step):
            raise HTTPException(status_code=400, detail="Invalid default_next_step value")
        cur["default_next_step"] = step[:120]
    if "default_mat_preset" in payload:
        raw_mp = payload["default_mat_preset"]
        if not isinstance(raw_mp, str) or raw_mp.strip() not in PRESETS:
            raise HTTPException(
                status_code=400,
                detail=f"default_mat_preset must be one of: {', '.join(sorted(PRESETS))}",
            )
        cur["default_mat_preset"] = raw_mp.strip()
    if "default_material" in payload:
        raw_mat = payload["default_material"]
        if not isinstance(raw_mat, str):
            raise HTTPException(
                status_code=400,
                detail="default_material must be one of: PETG, PETG-CF, ASA, PLA, TPU",
            )
        mat_canon = _WORKFLOW_MATERIALS.get(raw_mat.strip().lower())
        if mat_canon is None:
            raise HTTPException(
                status_code=400,
                detail="default_material must be one of: PETG, PETG-CF, ASA, PLA, TPU",
            )
        cur["default_material"] = mat_canon
    if "default_support_material" in payload:
        raw_sup = payload["default_support_material"]
        if not isinstance(raw_sup, str) or raw_sup.strip().lower() not in {c.lower() for c in SUPPORT_MATERIAL_CHOICES}:
            raise HTTPException(
                status_code=400,
                detail=f"default_support_material must be one of: {', '.join(SUPPORT_MATERIAL_CHOICES)}",
            )
        cur["default_support_material"] = _normalize_support_material(raw_sup)
    if "default_checkpoints" in payload:
        try:
            validated_chk = normalize_checkpoints_config(payload["default_checkpoints"], strict=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cur["default_checkpoints"] = {**cur["default_checkpoints"], **validated_chk}
    if "default_cad_goal" in payload:
        raw_goal = payload["default_cad_goal"]
        if not isinstance(raw_goal, str) or raw_goal.strip() not in CAD_CONTEXT_REBUILD_GOALS:
            raise HTTPException(
                status_code=400,
                detail=f"default_cad_goal must be one of: {', '.join(CAD_CONTEXT_REBUILD_GOALS)}",
            )
        cur["default_cad_goal"] = raw_goal.strip()
    if "default_cad_feature_flags" in payload:
        raw_flags = payload["default_cad_feature_flags"]
        if not isinstance(raw_flags, list):
            raise HTTPException(
                status_code=400,
                detail="default_cad_feature_flags must be a list of strings",
            )
        for flag in raw_flags:
            if not isinstance(flag, str) or flag not in CAD_CONTEXT_FEATURE_FLAGS:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Unknown default_cad_feature_flags entry '{flag}'; "
                        f"allowed: {', '.join(CAD_CONTEXT_FEATURE_FLAGS)}"
                    ),
                )
        cur["default_cad_feature_flags"] = list(dict.fromkeys(raw_flags))
    if "default_cad_scan_photo_count" in payload:
        raw_cnt = payload["default_cad_scan_photo_count"]
        if isinstance(raw_cnt, bool) or not isinstance(raw_cnt, int):
            raise HTTPException(
                status_code=400,
                detail="default_cad_scan_photo_count must be an integer between 4 and 16",
            )
        cur["default_cad_scan_photo_count"] = max(4, min(16, raw_cnt))
    if "default_surface_mode" in payload:
        raw_sm = payload["default_surface_mode"]
        if not isinstance(raw_sm, str) or raw_sm.strip().lower() not in _SURFACE_MODES:
            raise HTTPException(
                status_code=400,
                detail=f"default_surface_mode must be one of: {', '.join(sorted(_SURFACE_MODES))}",
            )
        cur["default_surface_mode"] = raw_sm.strip().lower()
    if "default_capture_profile" in payload:
        raw_cp = payload["default_capture_profile"]
        if not isinstance(raw_cp, str) or raw_cp.strip().lower() not in _CAPTURE_PROFILES:
            raise HTTPException(
                status_code=400,
                detail=f"default_capture_profile must be one of: {', '.join(sorted(_CAPTURE_PROFILES))}",
            )
        cur["default_capture_profile"] = raw_cp.strip().lower()
    for bool_key in _WORKFLOW_PREFS_BOOL_KEYS:
        if bool_key in payload:
            val = payload[bool_key]
            if not isinstance(val, bool):
                raise HTTPException(status_code=400, detail=f"{bool_key} must be a boolean")
            cur[bool_key] = val
    return await asyncio.to_thread(_save_workflow_prefs, cur)


_CLEANUP_RING_RE = re.compile(r"(?:auto|cleanup)_r(\d+)_")


def _circular_deg_distance(a: float, b: float) -> float:
    return abs((float(a) - float(b) + 180.0) % 360.0 - 180.0)


def _extract_cleanup_target(frame: Dict) -> Optional[Dict]:
    """Build a canonical cleanup-scan pose target from a rejected frame with a valid rig_pose."""
    rp = frame.get("rig_pose")
    if not isinstance(rp, dict):
        return None
    raw_tt = rp.get("turntable_deg")
    raw_arm = rp.get("arm_deg")
    if isinstance(raw_tt, bool) or isinstance(raw_arm, bool):
        return None
    try:
        tt = float(raw_tt)
        arm = float(raw_arm)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(tt) and math.isfinite(arm)):
        return None

    pair_id = str(frame.get("pair_id") or "").strip() or None
    ring_index: Optional[int] = None
    if pair_id:
        m = _CLEANUP_RING_RE.search(pair_id)
        if m:
            try:
                ring_index = int(m.group(1))
            except ValueError:
                ring_index = None

    analysis = frame.get("analysis") if isinstance(frame.get("analysis"), dict) else {}
    quality = analysis.get("quality") if isinstance(analysis.get("quality"), dict) else {}
    warnings = analysis.get("warnings") if isinstance(analysis.get("warnings"), list) else []
    sharpness = quality.get("sharpness")
    try:
        sharpness_val = round(float(sharpness), 1) if sharpness is not None else None
    except (TypeError, ValueError):
        sharpness_val = None
    reason = str(warnings[0])[:160] if warnings else "Blurry frame"

    return {
        "id": f"cu_{uuid.uuid4().hex[:8]}",
        "arm_deg": round(max(15.0, min(65.0, arm)), 1),
        "turntable_deg": round(tt % 360.0, 2),
        "ring_index": ring_index,
        "pair_id": pair_id,
        "sharpness": sharpness_val,
        "reason": reason,
        "from_autoscan": bool(rp.get("from_autoscan", False)),
        "added_at": datetime.now().isoformat(timespec="seconds"),
        "attempts": 0,
    }


def _merge_cleanup_targets(
    existing: List[Dict],
    additions: List[Dict],
    max_items: int = 256,
) -> List[Dict]:
    """Deduplicate cleanup targets within 1.5° arm / 2.5° turntable tolerance, preserving order."""
    merged: List[Dict] = [dict(item) for item in (existing or []) if isinstance(item, dict)]
    for cand in additions:
        if not isinstance(cand, dict):
            continue
        try:
            c_arm = float(cand["arm_deg"])
            c_tt = float(cand["turntable_deg"])
        except (KeyError, TypeError, ValueError):
            continue
        dup = False
        for cur in merged:
            try:
                if (
                    abs(float(cur["arm_deg"]) - c_arm) <= 1.5
                    and _circular_deg_distance(float(cur["turntable_deg"]), c_tt) <= 2.5
                ):
                    dup = True
                    break
            except (KeyError, TypeError, ValueError):
                continue
        if not dup:
            merged.append(cand)
            if len(merged) >= max_items:
                break
    return merged[:max_items]


def _collect_frame_unlink_targets(sdir: Path, frame: Dict) -> tuple[List[Path], List[Path]]:
    """Collect verified non-symlink file and bracket-dir paths for removing a frame safely."""
    files_to_unlink: List[Path] = []
    dirs_to_rmtree: List[Path] = []
    frames_dir = sdir / "frames"
    thumbs_dir = sdir / "thumbs"
    brackets_dir = sdir / "brackets"
    fname = Path(str(frame.get("filename") or "")).name
    stem = Path(fname).stem if fname else ""
    if fname:
        for base, name in (
            (frames_dir, fname),
            (thumbs_dir, f"{stem}.jpg"),
            (frames_dir, f"{stem}_depth.bin"),
            (frames_dir, f"{stem}_depth.json"),
        ):
            cand = base / name
            if cand.is_symlink() or base.is_symlink():
                continue
            try:
                files_to_unlink.append(ensure_within_dir(base, cand))
            except ValueError:
                continue
    fid = str(frame.get("id") or "").strip()
    if fid and frame.get("is_focus_stacked") and not brackets_dir.is_symlink():
        bdir = brackets_dir / Path(fid).name
        if not bdir.is_symlink():
            try:
                dirs_to_rmtree.append(ensure_within_dir(brackets_dir, bdir))
            except ValueError:
                pass
    return files_to_unlink, dirs_to_rmtree


def _unlink_paths_and_dirs(files_to_unlink: List[Path], dirs_to_rmtree: List[Path]) -> None:
    for fp in files_to_unlink:
        try:
            fp.unlink(missing_ok=True)
        except OSError:
            pass
    for dp in dirs_to_rmtree:
        try:
            if dp.is_dir() and not dp.is_symlink():
                shutil.rmtree(dp, ignore_errors=True)
        except OSError:
            pass


def _unlink_pass1_scan_outputs(sdir: Path) -> None:
    """Remove Pass 1 reconstruction/metrology output files and staging dirs safely inside `sdir`."""
    if sdir.is_symlink():
        return
    try:
        safe_sdir = ensure_within_dir(SCANS_DIR, sdir)
    except ValueError:
        return
    out_raw = safe_sdir / "output"
    if out_raw.is_dir() and not out_raw.is_symlink():
        try:
            safe_out = ensure_within_dir(safe_sdir, out_raw)
        except ValueError:
            safe_out = None
        if safe_out is not None:
            for child in list(safe_out.iterdir()):
                if child.is_symlink():
                    continue
                try:
                    safe_child = ensure_within_dir(safe_out, child)
                    if safe_child.is_file():
                        safe_child.unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
    for dirname in ("recon_raw", "recon_raw_pass2", "recon_input", "recon_input_blurbg"):
        dp = safe_sdir / dirname
        if dp.is_symlink() or not dp.is_dir():
            continue
        try:
            safe_dp = ensure_within_dir(safe_sdir, dp)
            shutil.rmtree(safe_dp, ignore_errors=True)
        except (OSError, ValueError):
            pass


async def _clear_session_frames_atomic(
    session_id: str,
    *,
    reset_scan_outputs: bool = False,
) -> tuple[int, int, Dict]:
    """Atomically delete captured frames in the active scan pass under `session_lock`."""
    sdir = _session_dir(session_id)
    hub.live_hull_manager.evict(session_id)
    files_to_unlink: List[Path] = []
    dirs_to_rmtree: List[Path] = []
    deleted_count = 0
    remaining_count = 0
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        active_pass = 2 if data.get("active_scan_pass") == 2 else 1
        existing_frames = list(data.get("frames") or [])
        if active_pass == 2:
            kept: List[Dict] = []
            for f in existing_frames:
                if _frame_scan_pass(f) == 2:
                    deleted_count += 1
                    fps, dps = _collect_frame_unlink_targets(sdir, f)
                    files_to_unlink.extend(fps)
                    dirs_to_rmtree.extend(dps)
                else:
                    kept.append(f)
            data["frames"] = kept
            remaining_count = len(kept)
            if isinstance(data.get("flip_pass"), dict):
                data["flip_pass"]["status"] = "ready_to_capture"
                data["flip_pass"]["pass2_stl"] = None
                data["flip_pass"]["pass2_metrology"] = None
                data["flip_pass"]["error"] = None
            data["coverage"] = compute_coverage_radar(_frames_for_pass(kept, 2))
            _sync_flip_pass_counts(data)
        else:
            deleted_count = len(existing_frames)
            for f in existing_frames:
                fps, dps = _collect_frame_unlink_targets(sdir, f)
                files_to_unlink.extend(fps)
                dirs_to_rmtree.extend(dps)
            data["frames"] = []
            data["cleanup_targets"] = []
            data.pop("flip_pass", None)
            data["active_scan_pass"] = 1
            data["coverage"] = compute_coverage_radar([])
            if reset_scan_outputs:
                data.pop("metrology", None)
                data.pop("cad_cleanup", None)
                data.pop("dual_pass_stitch", None)
                data.pop("cad_view_alignment", None)
                data.pop("autopilot_state", None)
                data["reconstruction"] = None
                data["has_model"] = False
                hub.active_jobs.pop(session_id, None)
        data["capture_mode"] = "single"
        data.pop("rig_calibration", None)
        _save_session(session_id, data)

    if files_to_unlink or dirs_to_rmtree:
        await asyncio.to_thread(_unlink_paths_and_dirs, files_to_unlink, dirs_to_rmtree)
    await asyncio.to_thread(clear_live_mesh_osmb, sdir)
    hub.live_hull_manager.evict(session_id)
    if active_pass == 2:
        await asyncio.to_thread(_unlink_pass2_artifacts, sdir / "output")
    elif reset_scan_outputs:
        await asyncio.to_thread(_unlink_pass1_scan_outputs, sdir)
    return deleted_count, remaining_count, data


@app.delete("/api/sessions/{session_id}/frames")
async def clear_session_frames(session_id: str) -> Dict:
    """Atomically remove all captured frames from the active scan pass and reset coverage radar."""
    _session_dir(session_id)
    if (hub.auto_scans.get(session_id) or {}).get("status") == "running":
        raise HTTPException(status_code=409, detail="Stop the running Auto-Scan before clearing frames.")
    if (hub.active_jobs.get(session_id) or {}).get("status") in ("queued", "running"):
        raise HTTPException(status_code=409, detail="Cancel the running 3D build before clearing frames.")

    deleted_count, remaining_count, data = await _clear_session_frames_atomic(
        session_id,
        reset_scan_outputs=True,
    )
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"deleted": deleted_count, "remaining": remaining_count}


@app.post("/api/sessions/{session_id}/frames/clean-blurry")
async def clean_blurry_frames(session_id: str) -> Dict:
    """Atomically remove rejected/blurry frames in the active pass and queue their rig poses for Clean-Up Scan."""
    if (hub.auto_scans.get(session_id) or {}).get("status") == "running":
        raise HTTPException(status_code=409, detail="Stop the running Auto-Scan before cleaning blurry frames.")
    sdir = _session_dir(session_id)
    files_to_unlink: List[Path] = []
    dirs_to_rmtree: List[Path] = []
    removed: List[Dict] = []
    additions: List[Dict] = []
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        active_pass = 2 if data.get("active_scan_pass") == 2 else 1
        kept: List[Dict] = []
        for f in data.get("frames") or []:
            if _frame_scan_pass(f) == active_pass and (f.get("analysis") or {}).get("verdict") == "reject":
                removed.append(f)
                fps, dps = _collect_frame_unlink_targets(sdir, f)
                files_to_unlink.extend(fps)
                dirs_to_rmtree.extend(dps)
                tgt = _extract_cleanup_target(f)
                if tgt is not None:
                    additions.append(tgt)
            else:
                kept.append(f)
        if removed:
            data["frames"] = kept
            data["capture_mode"] = "single"
            data.pop("rig_calibration", None)
            data["coverage"] = compute_coverage_radar(_frames_for_pass(kept, active_pass))
            if additions:
                data["cleanup_targets"] = _merge_cleanup_targets(list(data.get("cleanup_targets") or []), additions)
            _sync_flip_pass_counts(data)
            _save_session(session_id, data)
        else:
            data["cleanup_targets"] = list(data.get("cleanup_targets") or [])
        cleanup_targets = list(data.get("cleanup_targets") or [])

    if files_to_unlink or dirs_to_rmtree:
        await asyncio.to_thread(_unlink_paths_and_dirs, files_to_unlink, dirs_to_rmtree)
    if removed:
        await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {
        "deleted": len(removed),
        "remaining": len(data.get("frames") or []),
        "tracked_poses": len(additions),
        "untracked_no_pose": len(removed) - len(additions),
        "cleanup_targets": cleanup_targets,
    }


@app.delete("/api/sessions/{session_id}/cleanup-targets")
async def clear_cleanup_targets(session_id: str) -> Dict:
    """Dismiss queued Clean-Up Scan target positions for a session."""
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        prev = len(data.get("cleanup_targets") or [])
        data["cleanup_targets"] = []
        _save_session(session_id, data)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"cleared": prev, "cleanup_targets": []}


@app.delete("/api/sessions/{session_id}/frames/{frame_id}")
async def delete_frame(session_id: str, frame_id: str) -> Dict:
    sdir = _session_dir(session_id)
    files_to_unlink: List[Path] = []
    dirs_to_rmtree: List[Path] = []
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        kept = []
        removed = None
        for f in data["frames"]:
            if f["id"] == frame_id:
                removed = f
                fps, dps = _collect_frame_unlink_targets(sdir, f)
                files_to_unlink.extend(fps)
                dirs_to_rmtree.extend(dps)
            else:
                kept.append(f)
        if removed is None:
            raise HTTPException(status_code=404, detail="Frame not found")
        if (removed.get("analysis") or {}).get("verdict") == "reject":
            tgt = _extract_cleanup_target(removed)
            if tgt is not None:
                data["cleanup_targets"] = _merge_cleanup_targets(list(data.get("cleanup_targets") or []), [tgt])
        data["frames"] = kept
        data["capture_mode"] = "single"
        data.pop("rig_calibration", None)
        data["coverage"] = compute_coverage_radar(kept)
        _save_session(session_id, data)

    await asyncio.to_thread(_unlink_paths_and_dirs, files_to_unlink, dirs_to_rmtree)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"deleted": frame_id, "remaining": len(kept)}


@app.get("/api/sessions/{session_id}/thumbs/{filename}")
async def serve_thumb(session_id: str, filename: str) -> FileResponse:
    safe_name = _validate_safe_filename(filename)
    base_dir = _session_dir(session_id) / "thumbs"
    try:
        p = ensure_within_dir(base_dir, base_dir / safe_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid filename") from exc
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Thumbnail not found")
    return FileResponse(p)


@app.get("/api/sessions/{session_id}/frames/{filename}")
async def serve_frame(session_id: str, filename: str) -> FileResponse:
    safe_name = _validate_safe_filename(filename)
    base_dir = _session_dir(session_id) / "frames"
    try:
        p = ensure_within_dir(base_dir, base_dir / safe_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid filename") from exc
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Frame not found")
    return FileResponse(p)


@app.get("/api/sessions/{session_id}/artifacts/{filename}")
async def serve_artifact(
    session_id: str,
    filename: str,
    request: Request,
    inline: Optional[str] = None,
) -> Response:
    safe_name = _validate_safe_filename(filename)
    sdir = _session_dir(session_id)
    want_inline = parse_inline_query_param(inline)
    for sub in ("output", "recon_raw"):
        sub_dir = sdir / sub
        if sub_dir.is_symlink():
            raise HTTPException(status_code=400, detail="Invalid artifact directory")
        raw_cand = sub_dir / safe_name
        if raw_cand.is_symlink():
            raise HTTPException(status_code=400, detail="Invalid artifact filename")
        try:
            cand = ensure_within_dir(sub_dir, raw_cand)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid artifact filename") from exc
        if cand.is_file():
            part_name = project_name(sdir)
            if not want_inline and cand.suffix.lower() == ".stl":
                etag = f'"{compute_stl_etag(cand, max_faces=0)}"'
                if etag_matches_request(request, etag):
                    return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-cache"})
                resp = _safe_inline_artifact_response(cand, safe_name, inline=False, part_name=part_name)
                resp.headers["ETag"] = etag
                resp.headers["Cache-Control"] = "private, no-cache"
                return resp
            return _safe_inline_artifact_response(cand, safe_name, inline=want_inline, part_name=part_name)
    raise HTTPException(status_code=404, detail="Artifact not found")


_SESSION_PREVIEW_FILE_ROOTS = frozenset({"cad_job", "frames", "thumbs", "output", "reference_photos", "prescan_probes"})
_SESSION_PREVIEW_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})


@app.get("/api/sessions/{session_id}/files/{rel_path:path}")
async def serve_session_preview_file(session_id: str, rel_path: str) -> Response:
    """Serve allowlisted raster preview images under a session directory for Agent Chat thumbnails."""
    raw = str(rel_path or "").strip().lstrip("/")
    if not raw or "\x00" in raw or "\\" in raw:
        raise HTTPException(status_code=400, detail="Invalid preview path")
    parts = raw.split("/")
    if len(parts) < 2 or parts[0] not in _SESSION_PREVIEW_FILE_ROOTS:
        raise HTTPException(status_code=404, detail="Preview file not found")
    for part in parts:
        if (
            not part
            or part in (".", "..")
            or part.startswith(".")
            or (len(part) >= 2 and part[0].isalpha() and part[1] == ":")
        ):
            raise HTTPException(status_code=400, detail="Invalid preview path")
    if Path(parts[-1]).suffix.lower() not in _SESSION_PREVIEW_IMAGE_EXTS:
        raise HTTPException(status_code=404, detail="Preview file not found")

    sdir = _session_dir(session_id)
    if sdir.is_symlink() or not sdir.is_dir():
        raise HTTPException(status_code=404, detail="Preview file not found")
    cur = sdir
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise HTTPException(status_code=404, detail="Preview file not found")
    try:
        cand = ensure_within_dir(sdir, cur)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid preview path") from exc
    if cand.is_symlink() or not cand.is_file():
        raise HTTPException(status_code=404, detail="Preview file not found")
    return _safe_inline_artifact_response(cand, cand.name, inline=True)


_PROJECT_ZIP_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"})
_PROJECT_ZIP_MESH_EXTS = frozenset({".stl", ".obj", ".mtl", ".3mf", ".ply", ".step", ".stp", ".usdz"})
_PROJECT_ZIP_RAW_MESH_EXTS = frozenset({".stl", ".obj", ".ply", ".3mf"})
_PROJECT_ZIP_STORED_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".3mf", ".usdz"})
_PROJECT_ZIP_MAX_FILES = 2000
_PROJECT_ZIP_MAX_BYTES = 2 * 1024 * 1024 * 1024


def _unlink_temp_file_quietly(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _collect_safe_dir_files(
    sdir: Path,
    rel_parts: tuple[str, ...],
    exts: frozenset[str],
    *,
    skip_prefixes: tuple[str, ...] = (),
) -> List[Path]:
    """Return sorted regular non-symlink files inside `sdir / rel_parts` matching `exts`."""
    cur = sdir
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            return []
    if not cur.is_dir():
        return []
    try:
        safe_dir = ensure_within_dir(sdir, cur)
    except ValueError:
        return []

    out: List[Path] = []
    for entry in sorted(safe_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or entry.name.startswith("."):
            continue
        if skip_prefixes and any(entry.name.startswith(px) for px in skip_prefixes):
            continue
        if entry.suffix.lower() not in exts:
            continue
        try:
            safe_file = ensure_within_dir(safe_dir, entry)
        except ValueError:
            continue
        if not safe_file.is_symlink() and safe_file.is_file():
            out.append(safe_file)
    return out


def _build_project_export_zip(
    session_id: str,
    data: Dict[str, Any],
    *,
    include_images: bool = True,
    include_mesh: bool = True,
) -> tuple[Path, str]:
    """Build a bounded temporary ZIP archive containing a project's images and 3D meshes."""
    if SCANS_DIR.is_symlink():
        raise HTTPException(status_code=400, detail="Invalid scans directory")
    if not session_id or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in session_id):
        raise HTTPException(status_code=400, detail="Invalid session_id")
    raw_sdir = SCANS_DIR / session_id
    if raw_sdir.is_symlink():
        raise HTTPException(status_code=400, detail="Invalid session directory")
    sdir = _session_dir(session_id)

    entries: List[tuple[str, Path, str]] = []
    counts: Dict[str, int] = {"scan": 0, "closeups": 0, "reference": 0, "mesh": 0}
    if include_images:
        for p in _collect_safe_dir_files(sdir, ("frames",), _PROJECT_ZIP_IMAGE_EXTS):
            entries.append((f"images/scan/{p.name}", p, "scan"))
        for p in _collect_safe_dir_files(sdir, ("cad_job", "active_closeups"), _PROJECT_ZIP_IMAGE_EXTS):
            entries.append((f"images/closeups/{p.name}", p, "closeups"))
        for p in _collect_safe_dir_files(sdir, ("ref_photos",), _PROJECT_ZIP_IMAGE_EXTS):
            entries.append((f"images/reference/{p.name}", p, "reference"))
    if include_mesh:
        mesh_files = _collect_safe_dir_files(
            sdir,
            ("output",),
            _PROJECT_ZIP_MESH_EXTS,
            skip_prefixes=("preview_viewport",),
        )
        if not mesh_files:
            mesh_files = _collect_safe_dir_files(sdir, ("recon_raw",), _PROJECT_ZIP_RAW_MESH_EXTS)
        for p in mesh_files:
            entries.append((f"mesh/{with_part_name(p.name, data.get('name'))}", p, "mesh"))

    if not entries:
        raise HTTPException(
            status_code=404,
            detail="Project has no images or meshes to download yet.",
        )
    if len(entries) > _PROJECT_ZIP_MAX_FILES:
        raise HTTPException(
            status_code=413,
            detail=f"Project exceeds maximum export file limit ({_PROJECT_ZIP_MAX_FILES}).",
        )

    total_bytes = 0
    manifest_files: List[Dict[str, Any]] = []
    for arcname, src, bucket in entries:
        st = src.stat()
        total_bytes += int(st.st_size)
        if total_bytes > _PROJECT_ZIP_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Project exceeds maximum export size limit (2 GiB).",
            )
        counts[bucket] += 1
        manifest_files.append({"path": arcname, "size_bytes": int(st.st_size)})

    manifest = {
        "session_id": session_id,
        "project_name": str(data.get("name") or session_id),
        "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "counts": counts,
        "files": manifest_files,
    }

    fd, tmp_name = tempfile.mkstemp(prefix="orbitscan_export_", suffix=".zip")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, mode="w", allowZip64=True) as zf:
            for arcname, src, _bucket in entries:
                comp = (
                    zipfile.ZIP_STORED
                    if src.suffix.lower() in _PROJECT_ZIP_STORED_EXTS
                    else zipfile.ZIP_DEFLATED
                )
                zf.write(src, arcname=arcname, compress_type=comp)
            zf.writestr(
                "manifest.json",
                json.dumps(manifest, indent=2),
                compress_type=zipfile.ZIP_DEFLATED,
            )
    except Exception:
        _unlink_temp_file_quietly(tmp_path)
        raise

    slug = part_slug(data.get("name")) or session_id
    return tmp_path, f"{slug}_project.zip"


@app.get("/api/sessions/{session_id}/export-zip")
async def export_project_zip(
    session_id: str,
    include_images: bool = Query(True),
    include_mesh: bool = Query(True),
) -> FileResponse:
    """Download a ZIP archive containing all project images and reconstructed/CAD meshes."""
    data = await asyncio.to_thread(_load_session, session_id)
    tmp_path, download_name = await asyncio.to_thread(
        _build_project_export_zip,
        session_id,
        data,
        include_images=include_images,
        include_mesh=include_mesh,
    )
    return FileResponse(
        path=tmp_path,
        media_type="application/zip",
        filename=download_name,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
        background=BackgroundTask(_unlink_temp_file_quietly, tmp_path),
    )


@app.get("/api/sessions/{session_id}/viewport-mesh/{filename}")
async def serve_session_viewport_mesh(
    session_id: str,
    filename: str,
    request: Request,
) -> Response:
    """Serve a cached gzipped indexed binary `OSMB` preview mesh for fast 3D viewport loading."""
    safe_name = _validate_safe_filename(filename)
    if not safe_name.lower().endswith(".stl"):
        raise HTTPException(status_code=400, detail="Only .stl files support fast viewport mesh loading")
    sdir = _session_dir(session_id)
    for sub in ("output", "recon_raw"):
        sub_dir = sdir / sub
        if sub_dir.is_symlink():
            raise HTTPException(status_code=400, detail="Invalid artifact directory")
        raw_cand = sub_dir / safe_name
        if raw_cand.is_symlink():
            raise HTTPException(status_code=400, detail="Invalid artifact filename")
        try:
            cand = ensure_within_dir(sub_dir, raw_cand)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid artifact filename") from exc
        if cand.is_file():
            try:
                mesh_res = await asyncio.to_thread(build_or_load_viewport_mesh, cand, sub_dir)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return build_viewport_mesh_response(mesh_res, request)
    raise HTTPException(status_code=404, detail="Artifact not found")


@app.get("/api/sessions/{session_id}/live-mesh")
async def serve_session_live_mesh(
    session_id: str,
    request: Request,
    seq: Optional[int] = Query(default=None),
) -> Response:
    """Serve the latest progressive `OSMB` live preview mesh with ETag/304 and gzip compression."""
    _ = seq  # cache-busting query token accepted; freshness governed by strong ETag
    sdir = _session_dir(session_id)
    try:
        loaded = await asyncio.to_thread(load_live_mesh_osmb, sdir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if loaded is None:
        raise HTTPException(status_code=404, detail="No live preview mesh available yet for this session")
    meta, gz_bytes = loaded
    return build_live_mesh_response(meta, gz_bytes, request)


@app.get("/api/recon/presets")
async def get_recon_presets() -> Dict[str, Any]:
    """Return the 4 curated Project HyperMesh capture & reconstruction presets."""
    return {
        "ok": True,
        "default": DEFAULT_PRESET_ID,
        "presets": list_recon_presets(),
    }


def adapt_frames_to_rig_observations(frames: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Map session `frames` (nested `rig_pose` + `analysis.pose`) or pre-flattened dicts
    into the flat observation schema expected by `backend.rig_kinematics.solve_rig_kinematics`.
    """
    observations: List[Dict[str, Any]] = []
    for item in frames:
        if not isinstance(item, dict):
            continue
        # 1. Pass through already-flattened observation dicts cleanly.
        has_flat_angle = item.get("turntable_deg") is not None or item.get("theta_deg") is not None
        has_flat_pose = (
            item.get("T_mat_to_cam") is not None
            or (item.get("rvec") is not None and (item.get("tvec_mm") is not None or item.get("tvec") is not None))
            or (item.get("R_mat_to_cam") is not None and item.get("t_mat_to_cam_mm") is not None)
            or any(item.get(k) is not None for k in ("camera_center_mm", "camera_pos_mm", "position_mm"))
        )
        if has_flat_angle and has_flat_pose:
            if item.get("pose_valid") is False:
                continue
            observations.append(dict(item))
            continue

        # 2. Adapt nested OrbitScan session frame record.
        rig_pose = item.get("rig_pose")
        if not isinstance(rig_pose, dict):
            continue
        tt_deg = rig_pose.get("turntable_deg")
        if tt_deg is None:
            tt_deg = rig_pose.get("theta_deg")
        if tt_deg is None:
            continue

        analysis = item.get("analysis") if isinstance(item.get("analysis"), dict) else {}
        pose = analysis.get("pose") if isinstance(analysis.get("pose"), dict) else {}
        if not pose or pose.get("pose_valid") is False:
            continue

        arm_deg = rig_pose.get("arm_deg")
        if arm_deg is None:
            arm_deg = rig_pose.get("elevation_deg", 0.0)

        obs: Dict[str, Any] = {
            "turntable_deg": float(tt_deg),
            "arm_deg": float(arm_deg),
        }
        if item.get("id") is not None:
            obs["frame_id"] = str(item["id"])
        if pose.get("detected_markers") is not None:
            obs["detected_markers"] = int(pose["detected_markers"])

        has_pose = False
        if pose.get("T_mat_to_cam") is not None:
            obs["T_mat_to_cam"] = pose["T_mat_to_cam"]
            has_pose = True
        if pose.get("rvec") is not None and (pose.get("tvec_mm") is not None or pose.get("tvec") is not None):
            obs["rvec"] = pose["rvec"]
            obs["tvec_mm"] = pose["tvec_mm"] if pose.get("tvec_mm") is not None else pose["tvec"]
            has_pose = True
        if pose.get("R_mat_to_cam") is not None and pose.get("t_mat_to_cam_mm") is not None:
            obs["R_mat_to_cam"] = pose["R_mat_to_cam"]
            obs["t_mat_to_cam_mm"] = pose["t_mat_to_cam_mm"]
            has_pose = True
        for key in ("camera_center_mm", "camera_pos_mm", "position_mm"):
            if pose.get(key) is not None:
                obs[key] = pose[key]
                has_pose = True
        if has_pose:
            observations.append(obs)
    return observations


RIG_CALIBRATION_WS_ID = "_rig_calibration"
_RIG_CAL_WORK_DIRNAME = "_rig_calibration_work"
_RIG_CAL_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_GLOBAL_RIG_CAL_FILENAME = "_rig_calibration.json"
_LAST_RIG_CAL_ATTEMPT_FILENAME = "_rig_calibration_last_attempt.json"
_LAST_RIG_CAL_CORR_FILENAME = "_rig_calibration_last_correspondences.json"
_GLOBAL_RIG_CAL_MAX_BYTES = 1 * 1024 * 1024
_LAST_RIG_CAL_CORR_MAX_BYTES = 4 * 1024 * 1024
_RIG_CAL_PRELOAD_SETTLE_S = 0.35
_RIG_CAL_ARM_SETTLE_S = 1.25
_RIG_CAL_SHOT_SETTLE_S = 0.45
_RIG_CAL_XL_ARM_SETTLE_S = 1.85
_RIG_CAL_XL_SHOT_SETTLE_S = 1.25
_RIG_CAL_ARM_PRELOAD_DEG = 3.0


def _rig_cal_work_root() -> Path:
    if SCANS_DIR.is_symlink():
        raise ValueError("Refusing symlink for SCANS_DIR")
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    raw_root = SCANS_DIR / _RIG_CAL_WORK_DIRNAME
    if raw_root.is_symlink():
        raise ValueError("Refusing symlink for _rig_calibration_work")
    root = ensure_within_dir(SCANS_DIR, raw_root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cleanup_rig_cal_work_dir(work_dir: Optional[Path]) -> None:
    if work_dir is None:
        return
    try:
        if work_dir.is_symlink():
            return
        if work_dir.is_dir():
            shutil.rmtree(work_dir, ignore_errors=True)
        root = SCANS_DIR / _RIG_CAL_WORK_DIRNAME
        if root.is_dir() and not root.is_symlink() and not any(root.iterdir()):
            root.rmdir()
    except OSError:
        pass


def _calibration_phone_summary(entry: Optional[tuple[str, WebSocket, Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    if entry is None:
        return None
    ws_sid, _ws, meta = entry
    return {
        "channel": ws_sid,
        "dedicated_channel": ws_sid == RIG_CALIBRATION_WS_ID,
        "device_name": meta.get("device_name", "iPhone"),
        "resolution": meta.get("resolution"),
        "sensor_mode": meta.get("sensor_mode"),
        "zoom_factor": meta.get("zoom_factor"),
        "calibration_channel_supported": bool(meta.get("calibration_channel_supported")),
        "ready": bool(meta.get("ready", False)),
    }


def _load_global_rig_calibration(*, allow_invalid: bool = False) -> Optional[Dict[str, Any]]:
    """Load global AutoRig kinematic calibration from `SCANS_DIR/_rig_calibration.json` safely.

    Returns `None` when the saved calibration is marked `valid=False` unless `allow_invalid=True`
    (for read-only status inspection).
    """
    try:
        if SCANS_DIR.is_symlink():
            return None
        raw_path = SCANS_DIR / _GLOBAL_RIG_CAL_FILENAME
        if raw_path.is_symlink():
            return None
        path = ensure_within_dir(SCANS_DIR, raw_path)
        if not path.is_file() or path.is_symlink():
            return None
        if path.stat().st_size > _GLOBAL_RIG_CAL_MAX_BYTES:
            return None
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            return None
        if not allow_invalid and parsed.get("valid") is False:
            return None
        return parsed
    except (OSError, ValueError, TypeError):
        return None


def _save_rig_cal_json(
    filename: str,
    cal_result: Dict[str, Any],
    *,
    max_bytes: int = _GLOBAL_RIG_CAL_MAX_BYTES,
) -> Path:
    """Persist rig calibration JSON atomically inside `SCANS_DIR` with symlink and size checks."""
    if SCANS_DIR.is_symlink():
        raise ValueError("Refusing symlink for SCANS_DIR")
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    raw_path = SCANS_DIR / filename
    if raw_path.is_symlink():
        raise ValueError(f"Refusing symlink for {filename}")
    path = ensure_within_dir(SCANS_DIR, raw_path)
    payload_bytes = json.dumps(cal_result, indent=2).encode("utf-8")
    if len(payload_bytes) > max_bytes:
        raise ValueError(f"Rig calibration payload exceeds {max_bytes} byte limit")
    tmp_path = path.with_name(f".{filename}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    if tmp_path.is_symlink():
        raise ValueError("Refusing symlink for temporary calibration file")
    tmp_path.write_bytes(payload_bytes)
    os.replace(tmp_path, path)
    return path


def _save_global_rig_calibration(cal_result: Dict[str, Any]) -> Path:
    """Persist global AutoRig kinematic calibration atomically to `SCANS_DIR/_rig_calibration.json`."""
    return _save_rig_cal_json(_GLOBAL_RIG_CAL_FILENAME, cal_result)


def _save_last_rig_cal_attempt(cal_result: Dict[str, Any]) -> Path:
    """Persist the latest rig calibration attempt (including failures) for diagnostics."""
    return _save_rig_cal_json(_LAST_RIG_CAL_ATTEMPT_FILENAME, cal_result)


def _save_last_rig_cal_correspondences(
    corr_entries: Sequence[Dict[str, Any]],
    *,
    run_id: str,
    mat_preset: str,
) -> Path:
    """Persist numeric-only 2D/3D ArUco correspondences (zero images, zero PII) for offline re-solving."""
    clean_entries: List[Dict[str, Any]] = []
    for item in corr_entries:
        if not isinstance(item, dict):
            continue
        clean_entries.append({
            "frame_id": item.get("frame_id"),
            "rig_pose": item.get("rig_pose"),
            "obj_pts_mm": item.get("obj_pts_mm"),
            "img_pts_px": item.get("img_pts_px"),
            "image_size": item.get("image_size"),
            "K_init": item.get("K_init"),
            "marker_polarity": item.get("marker_polarity"),
            "mat_layout": item.get("mat_layout"),
            "detected_markers": item.get("detected_markers"),
        })
    payload = {
        "schema_version": 1,
        "run_id": run_id,
        "mat_preset": mat_preset,
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "entry_count": len(clean_entries),
        "entries": clean_entries,
    }
    return _save_rig_cal_json(
        _LAST_RIG_CAL_CORR_FILENAME,
        payload,
        max_bytes=_LAST_RIG_CAL_CORR_MAX_BYTES,
    )


def _resolve_saved_settle_s(*, is_arm_move: bool) -> Optional[float]:
    prof = rig_vibration.load_rig_vibration_profile(SCANS_DIR)
    if not isinstance(prof, dict):
        return None
    key = "recommended_arm_settle_ms" if is_arm_move else "recommended_shot_settle_ms"
    raw = prof.get(key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0:
        return None
    return max(0.15, min(3.5, val / 1000.0))


async def _wait_for_arm_settle(
    *,
    is_arm_move: bool = False,
    base_settle_s: Optional[float] = None,
    max_wait_s: Optional[float] = None,
    stop_check: Optional[Callable[[], bool]] = None,
    still_gyro_deg_s: float = rig_vibration.DEFAULT_STILL_GYRO_DEG_S,
    still_hold_s: float = rig_vibration.DEFAULT_STILL_HOLD_MS / 1000.0,
) -> Dict[str, Any]:
    """Wait until arm vibration settles via live phone IMU gyro gate or tuned fallback delay."""
    t0 = time.monotonic()
    if hub.rig.is_simulated:
        sim_wait = min(0.02, max(0.0, float(base_settle_s if base_settle_s is not None else 0.02)))
        if sim_wait > 0.0:
            await asyncio.sleep(sim_wait)
        return {"mode": "simulated", "elapsed_s": round(time.monotonic() - t0, 3), "settled_imu": False}

    saved_s = _resolve_saved_settle_s(is_arm_move=is_arm_move)
    is_xl = hub.rig.rig_profile == "xl_450"
    if base_settle_s is not None:
        fallback_s = max(0.0, float(base_settle_s))
        if saved_s is not None:
            fallback_s = max(fallback_s, saved_s)
    elif saved_s is not None:
        fallback_s = saved_s
    elif is_xl:
        fallback_s = _RIG_CAL_XL_ARM_SETTLE_S if is_arm_move else _RIG_CAL_XL_SHOT_SETTLE_S
    else:
        fallback_s = _RIG_CAL_ARM_SETTLE_S if is_arm_move else _RIG_CAL_SHOT_SETTLE_S

    cap_s = float(max_wait_s) if max_wait_s is not None else max(fallback_s, 3.5 if is_arm_move else 2.5)
    cap_s = max(0.15, min(6.0, cap_s))

    def _stopped() -> bool:
        return bool(hub.rig._stop_requested or (stop_check is not None and stop_check()))

    # Minimum mechanical blanking window right after motor stop before trusting IMU quietness
    live_rms, _src = hub.get_live_imu_gyro_rms(window_ms=150.0, max_age_s=0.6)
    if live_rms is not None:
        min_wait_s = min(0.15, cap_s)
        while (time.monotonic() - t0) < min_wait_s:
            if _stopped():
                break
            await asyncio.sleep(0.03)
        quiet_since: Optional[float] = None
        last_rms = live_rms
        while (time.monotonic() - t0) < cap_s:
            if _stopped():
                break
            cur_rms, _src = hub.get_live_imu_gyro_rms(window_ms=150.0, max_age_s=0.6)
            if cur_rms is None:
                break
            last_rms = cur_rms
            now = time.monotonic()
            if cur_rms < still_gyro_deg_s:
                if quiet_since is None:
                    quiet_since = now
                elif (now - quiet_since) >= still_hold_s:
                    return {
                        "mode": "imu_gate",
                        "elapsed_s": round(now - t0, 3),
                        "settled_imu": True,
                        "gyro_rms_deg_s": round(last_rms, 3),
                    }
            else:
                quiet_since = None
            await asyncio.sleep(0.04)
        return {
            "mode": "imu_timeout_fallback",
            "elapsed_s": round(time.monotonic() - t0, 3),
            "settled_imu": False,
            "gyro_rms_deg_s": round(last_rms, 3),
        }

    # No live IMU streaming: cancellable fixed sleep using tuned profile or XL default
    target_end = t0 + fallback_s
    while time.monotonic() < target_end:
        if _stopped():
            break
        await asyncio.sleep(min(0.05, max(0.0, target_end - time.monotonic())))
    return {"mode": "timed_fallback", "elapsed_s": round(time.monotonic() - t0, 3), "settled_imu": False}


@app.get("/api/rig/calibrate/status")
async def get_rig_calibration_status() -> Dict[str, Any]:
    phone_entry = hub.find_calibration_phone_ws()
    return {
        "rig": hub.rig.status_dict(),
        "calibration_run": dict(hub.calibration_state),
        "rig_calibration": _load_global_rig_calibration(allow_invalid=True),
        "phone_connected": phone_entry is not None,
        "phone": _calibration_phone_summary(phone_entry),
    }


@app.post("/api/rig/calibrate/stop")
async def stop_rig_calibration() -> Dict[str, Any]:
    hub.calibration_stop_requested = True
    try:
        rig_st = await hub.emergency_stop_rig(attempts=3)
    except Exception as exc:
        await hub._broadcast_stop_failure(str(exc))
        raise HTTPException(
            status_code=502,
            detail=f"STOP FAILED: CUT POWER TO RIG IMMEDIATELY ({exc})",
        ) from exc
    if hub.calibration_state.get("active"):
        hub.calibration_state = {
            **hub.calibration_state,
            "active": False,
            "phase": "aborted",
            "message": "Calibration aborted by Emergency Stop.",
        }
        await hub.broadcast_rig_calibration_update(dict(hub.calibration_state))
    return {"ok": True, "rig": rig_st}


@app.post("/api/rig/calibrate/upload")
async def upload_rig_calibration_frame(
    file: UploadFile = File(...),
    run_id: str = Form(...),
    pair_id: str = Form(...),
    camera_meta: Optional[str] = Form(None),
    motion_meta: Optional[str] = Form(None),
    device_name: str = Form("iPhone"),
) -> Dict[str, Any]:
    """Accept an ephemeral calibration frame isolated from all scan projects."""
    clean_run_id = str(run_id or "").strip()
    if not _RIG_CAL_RUN_ID_RE.fullmatch(clean_run_id):
        raise HTTPException(status_code=400, detail="Invalid run_id")
    if hub.calibration_active_run_id != clean_run_id:
        raise HTTPException(status_code=409, detail="No active calibration run matching run_id")
    safe_pair_id = _sanitize_token(pair_id)
    if not safe_pair_id:
        raise HTTPException(status_code=400, detail="Invalid pair_id")
    ext = _validate_image_extension(file.filename, ".jpg")
    work_dir = hub.calibration_work_dirs.get(clean_run_id)
    if work_dir is None:
        raise HTTPException(status_code=409, detail="Calibration work directory unavailable")
    try:
        work_root = _rig_cal_work_root()
        if work_dir.is_symlink():
            raise ValueError("Refusing symlink for calibration work_dir")
        safe_work_dir = ensure_within_dir(work_root, work_dir)
        safe_work_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{safe_pair_id}_{uuid.uuid4().hex[:8]}{ext}"
        raw_target = safe_work_dir / fname
        if raw_target.is_symlink():
            raise ValueError("Refusing symlink for calibration upload file")
        frame_path = ensure_within_dir(safe_work_dir, raw_target)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    raw_bytes = await read_upload_limited(file)
    await asyncio.to_thread(frame_path.write_bytes, raw_bytes)
    del raw_bytes

    parsed_camera_meta = _parse_frame_meta(camera_meta, kind="camera")
    parsed_motion_meta = _parse_frame_meta(motion_meta, kind="motion")
    preset_name = hub.calibration_active_mat_preset
    if preset_name not in PRESETS:
        preset_name = "xl_450" if hub.rig.rig_profile == "xl_450" else "standard"
    scale_factor = float(hub.calibration_active_scale_factor or 1.0)

    analysis = await asyncio.to_thread(
        analyze_frame,
        frame_path,
        preset_name,
        scale_factor,
        None,
        enable_clahe_fallback=True,
        camera_meta=parsed_camera_meta,
        return_correspondences=True,
        high_precision=True,
    )
    rig_pose = hub.calibration_poses.pop((clean_run_id, safe_pair_id), None)
    pose_obj = dict(analysis.get("pose") or {})
    corr = pose_obj.pop("_correspondences", None)
    analysis["pose"] = pose_obj

    rec: Dict[str, Any] = {
        "id": f"cal_{uuid.uuid4().hex[:8]}",
        "pair_id": safe_pair_id,
        "device_name": str(device_name or "iPhone"),
        "rig_pose": rig_pose,
        "camera_meta": parsed_camera_meta,
        "motion_meta": parsed_motion_meta,
        "analysis": analysis,
        "correspondences": corr,
    }
    waiter = hub.calibration_waiters.get((clean_run_id, safe_pair_id))
    if waiter is not None:
        ev, rec_list = waiter
        rec_list.append(rec)
        ev.set()

    quality = analysis.get("quality") or {}
    return {
        "ok": True,
        "pair_id": safe_pair_id,
        "detected_markers": int(pose_obj.get("detected_markers") or 0),
        "pose_valid": bool(pose_obj.get("pose_valid")),
        "marker_polarity": pose_obj.get("marker_polarity"),
        "verdict": analysis.get("verdict"),
        "sharpness_global": quality.get("sharpness_global"),
    }


def _collect_calibration_focus_and_fingerprint(
    records: List[Dict[str, Any]],
    body: Dict[str, Any],
    *,
    mat_preset: str,
) -> tuple[Dict[str, Any], List[float]]:
    fp: Dict[str, Any] = {
        k: body[k]
        for k in ("phone_model", "lens", "zoom_factor", "lens_zoom", "rig_profile", "mat_preset")
        if body.get(k) not in (None, "")
    }
    fp.setdefault("mat_preset", mat_preset)
    if hub.rig.rig_profile:
        fp.setdefault("rig_profile", hub.rig.rig_profile)
    focus_positions: List[float] = []
    for rec in records:
        cam_m = rec.get("camera_meta") if isinstance(rec.get("camera_meta"), dict) else {}
        exif = ((rec.get("analysis") or {}).get("exif")) if isinstance(rec.get("analysis"), dict) else {}
        if not isinstance(exif, dict):
            exif = {}
        if not fp.get("phone_model") and exif.get("Model"):
            fp["phone_model"] = str(exif["Model"])
        if not fp.get("lens") and (cam_m.get("sensor_mode") or cam_m.get("lens")):
            fp["lens"] = str(cam_m.get("sensor_mode") or cam_m.get("lens"))
        if fp.get("zoom_factor") is None and cam_m.get("zoom_factor") is not None:
            try:
                zf = float(cam_m["zoom_factor"])
                if math.isfinite(zf) and zf > 0:
                    fp["zoom_factor"] = round(zf, 3)
            except (TypeError, ValueError):
                pass
        fpos = cam_m.get("focus_lens_position")
        if fpos is None:
            fpos = cam_m.get("focus_position")
        if fpos is None:
            fpos = cam_m.get("lens_position")
        if fpos is not None and not isinstance(fpos, bool):
            try:
                ff = float(fpos)
                if math.isfinite(ff):
                    focus_positions.append(round(ff, 4))
            except (TypeError, ValueError):
                pass
    if fp.get("zoom_factor") is None and fp.get("lens_zoom") not in (None, ""):
        try:
            fp["zoom_factor"] = round(float(str(fp["lens_zoom"]).rstrip("xX")), 3)
        except (TypeError, ValueError):
            pass
    # Never pin focus_position in device_fingerprint: empty-platter focus differs from tall scanned parts.
    fp.pop("focus_position", None)
    return fp, focus_positions


@app.post("/api/rig/calibrate")
async def calibrate_rig_kinematics(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    """Solve & persist rig turntable/arm kinematic calibration in an isolated non-project workspace."""
    try:
        rig_kinematics = importlib.import_module("backend.rig_kinematics")
        solver = getattr(rig_kinematics, "solve_rig_kinematics", None)
        if solver is None:
            raise ImportError("solve_rig_kinematics unavailable")
    except ImportError as exc:
        raise HTTPException(
            status_code=501,
            detail="Rig kinematics calibration solver (`backend.rig_kinematics.solve_rig_kinematics`) is not installed yet.",
        ) from exc

    body = payload or {}
    session_id = str(body.get("session_id") or "").strip()
    explicit_obs = isinstance(body.get("observations"), list) and len(body["observations"]) > 0
    auto_capture = bool(body.get("auto_capture", True))
    mat_preset = str(body.get("mat_preset") or ("xl_450" if hub.rig.rig_profile == "xl_450" else "standard")).strip()
    if mat_preset not in PRESETS:
        mat_preset = "xl_450" if hub.rig.rig_profile == "xl_450" else "standard"
    try:
        printer_scale_factor = float(body.get("printer_scale_factor") or 1.0)
    except (TypeError, ValueError):
        printer_scale_factor = 1.0
    if not (0.8 <= printer_scale_factor <= 1.2):
        printer_scale_factor = 1.0

    data: Optional[Dict[str, Any]] = None
    if session_id and (explicit_obs or not auto_capture or not hub.rig.connected):
        data = await asyncio.to_thread(_load_session, session_id)
    raw_inputs = body["observations"] if explicit_obs else ((data.get("frames") or []) if data else [])
    observations = adapt_frames_to_rig_observations(raw_inputs)
    captured_records: List[Dict[str, Any]] = []
    corr_entries: List[Dict[str, Any]] = []
    solved_intrinsics: Optional[Dict[str, Any]] = None
    backlash_preloaded = False

    phone_entry = hub.find_calibration_phone_ws() if (not explicit_obs and auto_capture and hub.rig.connected) else None
    has_phone_for_cal = (phone_entry is not None) or (
        bool(session_id) and len(hub.connected_devices(session_id)) > 0
    )

    if len(observations) < 6 and not explicit_obs and auto_capture and hub.rig.connected:
        active_sid = hub.active_autoscan_session()
        if active_sid:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot run rig calibration capture while Auto-Scan is active on session '{active_sid}'.",
            )
        if hub.calibration_active_run_id:
            raise HTTPException(
                status_code=409,
                detail="Cannot start rig calibration while another calibration run is active.",
            )
        if hub.vibration_state.get("active"):
            raise HTTPException(
                status_code=409,
                detail="Cannot start rig calibration while arm vibration tuning is running.",
            )
        if not hub.rig.arm_homed:
            raise HTTPException(
                status_code=409,
                detail="Arm must be homed before automated rig calibration capture. Run the -2° probe and Home Arm first.",
            )
        if not has_phone_for_cal:
            raise HTTPException(
                status_code=400,
                detail="Connect your iPhone to OrbitScan Studio before starting automated rig calibration.",
            )

        run_id = f"rcal_{uuid.uuid4().hex[:10]}"
        lock_key = session_id or RIG_CALIBRATION_WS_ID
        work_dir: Optional[Path] = None
        try:
            work_root = _rig_cal_work_root()
            raw_work = work_root / run_id
            if raw_work.is_symlink():
                raise ValueError("Refusing symlink for calibration work directory")
            work_dir = ensure_within_dir(work_root, raw_work)
            work_dir.mkdir(parents=True, exist_ok=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        await hub.hardware_lease.acquire("rig_calibration", session_id=session_id or None, label="Rig Calibration")
        hub.rig._stop_requested = False
        hub.calibration_stop_requested = False
        hub.calibration_active_run_id = run_id
        hub.calibration_active_mat_preset = mat_preset
        hub.calibration_active_scale_factor = printer_scale_factor
        hub.calibration_work_dirs[run_id] = work_dir

        elevation_angles = (
            [42.0, 28.0, 50.0, 65.0]
            if (mat_preset == "xl_450" or hub.rig.rig_profile == "xl_450")
            else [42.0, 28.0, 50.0, 58.0]
        )
        shots_per_ring = 5
        step_deg = 360.0 / shots_per_ring
        total_shots = len(elevation_angles) * shots_per_ring

        cal_state: Dict[str, Any] = {
            "status": "running",
            "active": True,
            "run_id": run_id,
            "phase": "preparing",
            "ring_index": 1,
            "ring_count": len(elevation_angles),
            "shot_index": 0,
            "total_shots": total_shots,
            "completed_shots": 0,
            "valid_shots": 0,
            "timeout_shots": 0,
            "last_detected_markers": 0,
            "pct": 5,
            "stop_requested": False,
            "message": "Pre-loading turntable backlash & focusing camera on platter markers...",
        }
        hub.auto_scans[lock_key] = cal_state
        hub.calibration_state = dict(cal_state)

        aborted = False
        completed_cleanly = False
        abort_detail_msg: Optional[str] = None
        shot_counter = 0
        consecutive_timeouts = 0
        try:
            await hub.broadcast_rig_calibration_update(dict(cal_state))
            if not hub.rig.is_simulated:
                await hub.set_phone_imu_stream(True, rate_hz=100, run_id=run_id)

            # Wait briefly for a cold iPhone camera to open RigCalibrationView + AVCaptureSession before Shot 1.
            wait_deadline = time.monotonic() + 4.5
            while time.monotonic() < wait_deadline:
                if hub.rig._stop_requested or hub.calibration_stop_requested or cal_state.get("stop_requested"):
                    break
                chk_entry = hub.find_calibration_phone_ws()
                if chk_entry is not None and bool(chk_entry[2].get("ready")):
                    break
                await asyncio.sleep(0.15)

            # Monotonic forward turntable & upward arm backlash preload: focus at middle ring (42°) first!
            start_tt = float(hub.rig.turntable_deg)
            sign = -1.0 if (start_tt + (len(elevation_angles) * 360.0 + 100.0) > 35500.0) else 1.0
            base_tt = round(start_tt + sign * 15.0, 2)
            first_elev = float(elevation_angles[0])
            preload_elev = max(15.0, round(first_elev - _RIG_CAL_ARM_PRELOAD_DEG, 1))
            await hub.rig.move(turntable_deg=base_tt, arm_deg=preload_elev)
            await asyncio.sleep(_RIG_CAL_PRELOAD_SETTLE_S)
            await hub.rig.move(arm_deg=first_elev)
            await _wait_for_arm_settle(
                is_arm_move=True,
                stop_check=lambda: bool(hub.calibration_stop_requested or cal_state.get("stop_requested")),
            )
            prev_elev = first_elev
            backlash_preloaded = True

            for ring_idx, elev_deg in enumerate(elevation_angles, start=1):
                if hub.rig._stop_requested or hub.calibration_stop_requested or cal_state.get("stop_requested"):
                    aborted = True
                    break
                if ring_idx > 1:
                    # Keep turntable monotonic forward and always approach each ring upward to eliminate arm backlash.
                    if elev_deg <= prev_elev:
                        preload_elev = max(15.0, round(elev_deg - _RIG_CAL_ARM_PRELOAD_DEG, 1))
                        await hub.rig.move(arm_deg=preload_elev)
                        await asyncio.sleep(_RIG_CAL_PRELOAD_SETTLE_S)
                    await hub.rig.move(arm_deg=elev_deg)
                    await _wait_for_arm_settle(
                        is_arm_move=True,
                        stop_check=lambda: bool(hub.calibration_stop_requested or cal_state.get("stop_requested")),
                    )
                    prev_elev = elev_deg

                for shot_idx in range(shots_per_ring):
                    if hub.rig._stop_requested or hub.calibration_stop_requested or cal_state.get("stop_requested"):
                        aborted = True
                        break
                    shot_counter += 1
                    angle = round(base_tt + sign * ((ring_idx - 1) * 360.0 + shot_idx * step_deg), 2)
                    pair_id = f"rcal_r{ring_idx}_{shot_idx + 1:02d}"
                    refocus_sweep = bool(ring_idx == 1 and shot_idx == 0)

                    t_mv = time.monotonic()
                    await hub.rig.move(turntable_deg=angle, arm_deg=elev_deg)
                    move_elapsed_s = round(time.monotonic() - t_mv, 2)
                    rig_tt_actual = round(float(hub.rig.turntable_deg), 2)
                    rig_arm_actual = round(float(hub.rig.arm_deg), 1)
                    await _wait_for_arm_settle(
                        is_arm_move=False,
                        stop_check=lambda: bool(hub.calibration_stop_requested or cal_state.get("stop_requested")),
                    )
                    if hub.rig._stop_requested or hub.calibration_stop_requested or cal_state.get("stop_requested"):
                        aborted = True
                        break

                    cal_state.update({
                        "phase": "capturing",
                        "ring_index": ring_idx,
                        "shot_index": shot_counter,
                        "pct": int(round(10 + 75 * ((shot_counter - 1) / float(total_shots)))),
                        "message": (
                            f"Ring {ring_idx}/{len(elevation_angles)} ({elev_deg:.0f}°) · "
                            f"Shot {shot_counter}/{total_shots}"
                            + (" · Focusing on platter…" if refocus_sweep else "…")
                        ),
                    })
                    hub.calibration_state = dict(cal_state)
                    await hub.broadcast_rig_calibration_update(dict(cal_state))

                    # Refresh target phone WS right before each shot so a phone that just navigated
                    # onto the dedicated `_rig_calibration` channel receives the command immediately.
                    target_entry = hub.find_calibration_phone_ws()
                    if target_entry is None:
                        raise HTTPException(
                            status_code=400,
                            detail="iPhone disconnected during calibration capture.",
                        )
                    _t_sid, t_ws, t_meta = target_entry
                    upload_ev = asyncio.Event()
                    shutter_ev = asyncio.Event()
                    received: List[Dict[str, Any]] = []
                    hub.calibration_waiters[(run_id, pair_id)] = (upload_ev, received)
                    hub.calibration_shutter_waiters[(run_id, pair_id)] = shutter_ev
                    hub.calibration_poses[(run_id, pair_id)] = {
                        "turntable_deg": round(float(angle), 2),
                        "arm_deg": round(float(elev_deg), 1),
                        "rig_tt_actual": rig_tt_actual,
                        "rig_arm_actual": rig_arm_actual,
                        "move_elapsed_s": move_elapsed_s,
                        "from_autoscan": True,
                        "from_calibration": True,
                        "backlash_preloaded": True,
                    }
                    ws_msg = json.dumps({
                        "type": "capture_photo",
                        "purpose": "rig_calibration",
                        "run_id": run_id,
                        "upload_path": "/api/rig/calibrate/upload",
                        "pair_id": pair_id,
                        "fire_at_server_ms": _now_ms() + 30,
                        "server_now_ms": _now_ms(),
                        "lock_ae_wb": True,
                        "refocus_sweep": refocus_sweep,
                    })
                    timed_out = False
                    try:
                        await hub._send_text_locked(t_ws, t_meta, ws_msg, timeout=5.0)
                        upload_timeout_s = 35.0 if refocus_sweep else 20.0
                        await asyncio.wait_for(upload_ev.wait(), timeout=upload_timeout_s)
                    except asyncio.TimeoutError:
                        timed_out = True
                        _append_connection_log(
                            "RIG_CAL_UPLOAD_TIMEOUT",
                            run_id=run_id,
                            pair_id=pair_id,
                        )
                    finally:
                        hub.calibration_waiters.pop((run_id, pair_id), None)
                        hub.calibration_shutter_waiters.pop((run_id, pair_id), None)
                        hub.calibration_poses.pop((run_id, pair_id), None)

                    last_det = 0
                    if received:
                        consecutive_timeouts = 0
                        rec = received[-1]
                        captured_records.append(rec)
                        pose_rec = (rec.get("analysis") or {}).get("pose") or {}
                        last_det = int(pose_rec.get("detected_markers") or 0)
                        if pose_rec.get("pose_valid"):
                            cal_state["valid_shots"] = int(cal_state.get("valid_shots") or 0) + 1
                    elif timed_out:
                        consecutive_timeouts += 1
                        cal_state["timeout_shots"] = int(cal_state.get("timeout_shots") or 0) + 1
                    cal_state["completed_shots"] = shot_counter
                    cal_state["last_detected_markers"] = last_det
                    cal_state["pct"] = int(round(10 + 75 * (shot_counter / float(total_shots))))
                    if timed_out and not received:
                        cal_state["message"] = (
                            f"Ring {ring_idx}/{len(elevation_angles)} · Shot {shot_counter}/{total_shots} · "
                            "Phone upload timed out — keep iPhone Capture screen open & awake"
                        )
                    else:
                        cal_state["message"] = (
                            f"Ring {ring_idx}/{len(elevation_angles)} · Shot {shot_counter}/{total_shots} · "
                            f"{last_det} markers"
                        )
                    hub.calibration_state = dict(cal_state)
                    await hub.broadcast_rig_calibration_update(dict(cal_state))
                    await hub.broadcast(lock_key, {"type": "rig_updated", "rig": hub.rig.status_dict()})

                    if consecutive_timeouts >= 2:
                        abort_detail_msg = (
                            "iPhone did not upload calibration photos (2 consecutive timeouts). "
                            "Keep the OrbitScan Capture view open and awake on your iPhone, then retry."
                        )
                        raise HTTPException(
                            status_code=400,
                            detail=abort_detail_msg,
                        )

                if aborted or hub.rig._stop_requested or hub.calibration_stop_requested or cal_state.get("stop_requested"):
                    aborted = True
                    break

            if aborted or hub.rig._stop_requested or hub.calibration_stop_requested or cal_state.get("stop_requested"):
                raise HTTPException(status_code=400, detail="Calibration aborted by Emergency Stop")

            cal_state.update({
                "phase": "solving",
                "pct": 90,
                "message": "Refining camera intrinsics & solving rig kinematics...",
            })
            hub.calibration_state = dict(cal_state)
            await hub.broadcast_rig_calibration_update(dict(cal_state))
            await hub.rig.home()
            completed_cleanly = True
        finally:
            if not hub.rig.is_simulated:
                await hub.set_phone_imu_stream(False, run_id=run_id)
            for k in list(hub.calibration_waiters.keys()):
                if k[0] == run_id:
                    hub.calibration_waiters.pop(k, None)
            for k in list(hub.calibration_shutter_waiters.keys()):
                if k[0] == run_id:
                    hub.calibration_shutter_waiters.pop(k, None)
            for k in list(hub.calibration_poses.keys()):
                if k[0] == run_id:
                    hub.calibration_poses.pop(k, None)
            hub.calibration_work_dirs.pop(run_id, None)
            if hub.calibration_active_run_id == run_id:
                hub.calibration_active_run_id = None
            await asyncio.to_thread(_cleanup_rig_cal_work_dir, work_dir)
            if not completed_cleanly:
                try:
                    await hub.emergency_stop_rig(session_id=session_id or None)
                except Exception:
                    logger.exception("Emergency stop cleanup failed after rig calibration error")
                hub.calibration_state = {
                    **cal_state,
                    "active": False,
                    "status": "error",
                    "phase": "aborted" if aborted else "error",
                    "pct": 0,
                    "message": (
                        "Calibration aborted."
                        if aborted
                        else (abort_detail_msg or "Calibration halted due to error.")
                    ),
                }
                await hub.broadcast_rig_calibration_update(dict(hub.calibration_state))
            if hub.auto_scans.get(lock_key) is cal_state:
                hub.auto_scans.pop(lock_key, None)
            try:
                await asyncio.shield(hub.hardware_lease.release("rig_calibration", session_id=session_id or None))
            except Exception:
                pass

        # Build joint-intrinsic refined observations from ephemeral correspondences first!
        joint_fn = getattr(rig_kinematics, "refine_calibration_observations_with_joint_intrinsics", None)
        corr_entries: List[Dict[str, Any]] = []
        for rec in captured_records:
            corr = rec.get("correspondences")
            pose_obj = (rec.get("analysis") or {}).get("pose") or {}
            rp = rec.get("rig_pose")
            if isinstance(corr, dict) and isinstance(rp, dict) and pose_obj.get("K") is not None:
                corr_entries.append({
                    "rig_pose": rp,
                    "obj_pts_mm": corr.get("obj_pts_mm"),
                    "img_pts_px": corr.get("img_pts_px"),
                    "image_size": corr.get("image_size"),
                    "K_init": pose_obj.get("K"),
                    "marker_polarity": pose_obj.get("marker_polarity"),
                    "mat_layout": pose_obj.get("mat_layout"),
                    "frame_id": rec.get("id"),
                    "detected_markers": pose_obj.get("detected_markers"),
                })
        if callable(joint_fn) and len(corr_entries) >= 4:
            refined_obs, solved_intrinsics = await asyncio.to_thread(joint_fn, corr_entries)
            if len(refined_obs) >= 4:
                observations = refined_obs
            else:
                observations = adapt_frames_to_rig_observations(captured_records)
        else:
            observations = adapt_frames_to_rig_observations(captured_records)

    fp_dict, focus_positions = _collect_calibration_focus_and_fingerprint(
        captured_records, body, mat_preset=mat_preset
    )
    solver_kwargs: Dict[str, Any] = {}
    try:
        sig = inspect.signature(solver)
        if "device_fingerprint" in sig.parameters and fp_dict:
            solver_kwargs["device_fingerprint"] = fp_dict
    except (TypeError, ValueError):
        pass

    try:
        cal_result = await asyncio.to_thread(solver, observations, **solver_kwargs)
    except ValueError as exc:
        if captured_records:
            hub.calibration_state = {
                "active": False,
                "status": "error",
                "phase": "error",
                "pct": 0,
                "message": str(exc),
            }
            await hub.broadcast_rig_calibration_update(dict(hub.calibration_state))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        if captured_records:
            hub.calibration_state = {
                "active": False,
                "status": "error",
                "phase": "error",
                "pct": 0,
                "message": f"Rig calibration failed: {exc}",
            }
            await hub.broadcast_rig_calibration_update(dict(hub.calibration_state))
        raise HTTPException(status_code=500, detail=f"Rig calibration failed: {exc}") from exc

    if isinstance(cal_result, dict):
        if solved_intrinsics is not None:
            cal_result["solved_intrinsics"] = solved_intrinsics
            if solved_intrinsics.get("marker_polarity"):
                cal_result["marker_polarity"] = solved_intrinsics["marker_polarity"]
            if solved_intrinsics.get("mat_layout"):
                cal_result["mat_layout"] = solved_intrinsics["mat_layout"]
        elif captured_records:
            pols = [
                str(((r.get("analysis") or {}).get("pose") or {}).get("marker_polarity"))
                for r in captured_records
                if ((r.get("analysis") or {}).get("pose") or {}).get("marker_polarity")
            ]
            lays = [
                str(((r.get("analysis") or {}).get("pose") or {}).get("mat_layout"))
                for r in captured_records
                if ((r.get("analysis") or {}).get("pose") or {}).get("mat_layout")
            ]
            if pols:
                cal_result["marker_polarity"] = max(set(pols), key=pols.count)
            if lays:
                cal_result["mat_layout"] = max(set(lays), key=lays.count)

        # Direct 2D-corner kinematic bundle adjustment (refines rig + intrinsics & adds exact 2D gates)
        ba_fn = getattr(rig_kinematics, "refine_rig_kinematics_bundle", None)
        if callable(ba_fn) and len(corr_entries) >= 4 and solved_intrinsics is not None:
            cal_result = await asyncio.to_thread(ba_fn, cal_result, corr_entries, solved_intrinsics)

        per_frame_map = cal_result.pop("_per_frame_map", None)
        if not isinstance(per_frame_map, dict):
            per_frame_map = {}

        if backlash_preloaded:
            cal_result["backlash_preloaded"] = True
        if focus_positions:
            cal_result["calibration_focus_positions"] = focus_positions

        if captured_records:
            per_frame_diags: List[Dict[str, Any]] = []
            prev_arm_key: Optional[float] = None
            prev_az: Optional[float] = None
            for rec in captured_records:
                fid = str(rec.get("id") or "")
                rp_rec = rec.get("rig_pose") if isinstance(rec.get("rig_pose"), dict) else {}
                an_rec = rec.get("analysis") if isinstance(rec.get("analysis"), dict) else {}
                pose_rec = an_rec.get("pose") if isinstance(an_rec.get("pose"), dict) else {}
                q_rec = an_rec.get("quality") if isinstance(an_rec.get("quality"), dict) else {}
                cm_rec = rec.get("camera_meta") if isinstance(rec.get("camera_meta"), dict) else {}
                pf = per_frame_map.get(fid) if isinstance(per_frame_map.get(fid), dict) else {}
                fpos_val = cm_rec.get("focus_lens_position")
                if fpos_val is None:
                    fpos_val = cm_rec.get("focus_position")
                if fpos_val is None:
                    fpos_val = cm_rec.get("lens_position")
                fpos_out: Optional[float] = None
                if fpos_val is not None and not isinstance(fpos_val, bool):
                    try:
                        fv = float(fpos_val)
                        if math.isfinite(fv):
                            fpos_out = round(fv, 4)
                    except (TypeError, ValueError):
                        pass

                cam_pos_out = pf.get("camera_pos_mm")
                if cam_pos_out is None and isinstance(pose_rec.get("camera_pos_mm"), (list, tuple)) and len(pose_rec["camera_pos_mm"]) == 3:
                    cam_pos_out = [round(float(v), 2) for v in pose_rec["camera_pos_mm"]]
                r_xy_out = pf.get("r_xy_mm")
                z_out = pf.get("z_mm")
                az_out = pf.get("azimuth_deg")
                el_out = pf.get("elevation_deg")
                if isinstance(cam_pos_out, list) and len(cam_pos_out) == 3:
                    if r_xy_out is None:
                        r_xy_out = round(math.hypot(float(cam_pos_out[0]), float(cam_pos_out[1])), 2)
                    if z_out is None:
                        z_out = round(float(cam_pos_out[2]), 2)
                    if az_out is None:
                        az_out = round((math.degrees(math.atan2(float(cam_pos_out[1]), float(cam_pos_out[0]))) + 360.0) % 360.0, 2)
                    if el_out is None:
                        el_out = round(math.degrees(math.atan2(float(cam_pos_out[2]), max(1e-6, math.hypot(float(cam_pos_out[0]), float(cam_pos_out[1]))))), 2)

                arm_key = None
                if rp_rec.get("arm_deg") is not None:
                    try:
                        arm_key = round(float(rp_rec["arm_deg"]), 1)
                    except (TypeError, ValueError):
                        arm_key = None
                d_az_out: Optional[float] = None
                if az_out is not None and prev_az is not None and arm_key is not None and arm_key == prev_arm_key:
                    d_az_out = round(((float(az_out) - prev_az + 180.0) % 360.0) - 180.0, 2)
                prev_arm_key = arm_key
                prev_az = float(az_out) if az_out is not None else None

                per_frame_diags.append({
                    "pair_id": rec.get("pair_id"),
                    "tt_deg": rp_rec.get("turntable_deg"),
                    "arm_deg": rp_rec.get("arm_deg"),
                    "rig_tt_actual": rp_rec.get("rig_tt_actual"),
                    "rig_arm_actual": rp_rec.get("rig_arm_actual"),
                    "move_elapsed_s": rp_rec.get("move_elapsed_s"),
                    "detected_markers": int(pose_rec.get("detected_markers") or 0),
                    "reproj_error_px": (
                        pf["reproj_error_px"]
                        if pf.get("reproj_error_px") is not None
                        else pose_rec.get("reproj_error_px")
                    ),
                    "kinematic_reproj_px": pf.get("kinematic_reproj_px"),
                    "sharpness_global": q_rec.get("sharpness_global"),
                    "focus_lens_position": fpos_out,
                    "camera_pos_mm": cam_pos_out,
                    "r_xy_mm": r_xy_out,
                    "z_mm": z_out,
                    "azimuth_deg": az_out,
                    "d_az_deg": d_az_out,
                    "elevation_deg": el_out,
                    "rot_err_deg": pf.get("rot_err_deg"),
                    "residual_mm": pf.get("residual_mm"),
                    "inlier": pf.get("inlier"),
                })
            cal_result["per_frame_diagnostics"] = per_frame_diags
            slip_fn = getattr(rig_kinematics, "detect_turntable_step_slips", None)
            if callable(slip_fn):
                slip_audit = slip_fn(per_frame_diags)
                cal_result["turntable_step_audit"] = slip_audit
                if slip_audit.get("detected") and slip_audit.get("warning"):
                    cal_result["turntable_slip_warning"] = slip_audit["warning"]

    # Never overwrite a good saved calibration (or attach to a session) with a failed fit.
    should_save_cal = cal_result.get("valid") is not False
    cal_result["saved"] = bool(should_save_cal)
    try:
        await asyncio.to_thread(_save_last_rig_cal_attempt, cal_result)
    except Exception:
        logger.exception("Failed to save diagnostic _rig_calibration_last_attempt.json")
    if corr_entries:
        try:
            await asyncio.to_thread(
                _save_last_rig_cal_correspondences,
                corr_entries,
                run_id=str(hub.calibration_state.get("run_id") or "manual"),
                mat_preset=mat_preset,
            )
        except Exception:
            logger.exception("Failed to save diagnostic _rig_calibration_last_correspondences.json")
    if should_save_cal:
        # Only persist into a project session.json for legacy explicit session-bound offline solves.
        if session_id and not captured_records:
            async with hub.session_lock(session_id):
                fresh = _load_session(session_id)
                fresh["rig_calibration"] = cal_result
                _save_session(session_id, fresh)
        await asyncio.to_thread(_save_global_rig_calibration, cal_result)

    hub.calibration_state = {
        "active": False,
        "status": "completed",
        "phase": "done",
        "pct": 100,
        "completed_shots": len(captured_records) or int(cal_result.get("pose_count") or cal_result.get("observation_count") or 0),
        "total_shots": len(captured_records) or int(cal_result.get("pose_count") or cal_result.get("observation_count") or 0),
        "valid_shots": int(cal_result.get("inlier_count") or cal_result.get("observation_count") or 0),
        "rig_calibration": cal_result,
        "message": (
            f"Calibration complete ({cal_result.get('status')})."
            if should_save_cal
            else f"Calibration complete ({cal_result.get('status')} — not saved; existing valid calibration preserved)."
        ),
    }
    await hub.broadcast_rig_calibration_update(dict(hub.calibration_state))

    resp_out: Dict[str, Any] = {"ok": True, "rig_calibration": cal_result}
    if session_id:
        resp_out["session_id"] = session_id
    return resp_out


@app.get("/api/rig/vibration/status")
async def get_rig_vibration_status() -> Dict[str, Any]:
    phone_entry = hub.find_calibration_phone_ws()
    imu_avail = hub.has_live_imu(max_age_s=2.0) or bool(
        phone_entry is not None and phone_entry[2].get("imu_available")
    )
    return {
        "vibration_run": dict(hub.vibration_state),
        "saved_profile": rig_vibration.load_rig_vibration_profile(SCANS_DIR),
        "shaper_supported": bool(hub.rig.shaper_supported),
        "input_shaper": dict(hub.rig.input_shaper),
        "rig_connected": bool(hub.rig.connected),
        "arm_homed": bool(hub.rig.arm_homed),
        "rig_profile": hub.rig.rig_profile,
        "phone_connected": phone_entry is not None,
        "imu_available": imu_avail,
    }


@app.post("/api/rig/vibration/stop")
async def stop_rig_vibration_calibration() -> Dict[str, Any]:
    hub.vibration_stop_requested = True
    hub.imu_recording_target = None
    await hub.set_phone_imu_stream(False)
    try:
        await hub.emergency_stop_rig()
    except Exception:
        logger.exception("Emergency stop failed while stopping vibration calibration")
    hub.vibration_state = {
        **hub.vibration_state,
        "active": False,
        "status": "stopped",
        "phase": "aborted",
        "pct": 0,
        "message": "Vibration calibration stopped.",
    }
    await hub.broadcast_rig_vibration_update(dict(hub.vibration_state))
    return {"ok": True, "stopped": True}


@app.post("/api/rig/vibration/apply")
async def apply_rig_vibration_shaper(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    body = payload if isinstance(payload, dict) else {}
    if not hub.rig.connected:
        raise HTTPException(status_code=400, detail="Connect a rig before applying Input Shaping.")
    active_sid = hub.active_autoscan_session()
    if active_sid:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot update Input Shaper while Auto-Scan is active on session '{active_sid}'.",
        )
    if hub.rig.busy or hub.calibration_active_run_id or hub.vibration_state.get("active"):
        raise HTTPException(status_code=409, detail="Cannot update Input Shaper while the rig is busy.")
    saved = rig_vibration.load_rig_vibration_profile(SCANS_DIR) or {}
    shaper_type = str(body.get("shaper_type") or body.get("type") or saved.get("recommended_shaper") or "zvd").strip().lower()
    tt_hz = body.get("tt_freq_hz")
    if tt_hz is None:
        tt_hz = (saved.get("turntable") or {}).get("freq_hz") or 0.0
    elev_hz = body.get("elev_freq_hz")
    if elev_hz is None:
        elev_hz = (saved.get("elevation") or {}).get("freq_hz") or 0.0
    damping = body.get("damping")
    if damping is None:
        damping = (saved.get("turntable") or {}).get("damping") or rig_vibration.DEFAULT_DAMPING
    try:
        rig_st = await hub.rig.set_input_shaper(
            shaper_type=shaper_type,
            tt_freq_hz=tt_hz,
            elev_freq_hz=elev_hz,
            damping=damping,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if isinstance(saved, dict) and saved:
        saved["applied_to_rig"] = True
        saved["applied_shaper"] = dict(rig_st.get("input_shaper") or {})
        try:
            await asyncio.to_thread(rig_vibration.save_rig_vibration_profile, SCANS_DIR, saved)
        except Exception:
            logger.exception("Failed to update _rig_vibration.json after apply")
    return {"ok": True, "input_shaper": dict(rig_st.get("input_shaper") or {}), "rig_status": rig_st}


@app.post("/api/rig/vibration/calibrate")
async def calibrate_rig_vibration(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    """Measure arm sway resonance using the mounted phone IMU & optionally tune ESP32 Input Shaping."""
    body = payload if isinstance(payload, dict) else {}
    if not hub.rig.connected:
        raise HTTPException(status_code=400, detail="Connect a rig before calibrating arm vibration.")
    active_sid = hub.active_autoscan_session()
    if active_sid:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot run vibration calibration while Auto-Scan is active on session '{active_sid}'.",
        )
    if hub.calibration_active_run_id:
        raise HTTPException(status_code=409, detail="Cannot run vibration calibration during kinematic calibration.")
    if hub.vibration_state.get("active") or hub.rig.busy:
        raise HTTPException(status_code=409, detail="Rig is already busy with another motion task.")

    test_turntable = bool(body.get("test_turntable", True))
    test_elevation = bool(body.get("test_elevation", hub.rig.elev_mode == "stepper"))
    auto_apply = bool(body.get("auto_apply", True))
    verify_after = bool(body.get("verify_after", True))
    requested_shaper = str(body.get("shaper_type") or "").strip().lower() or None
    if requested_shaper and requested_shaper not in rig_vibration.SHAPER_TYPES:
        raise HTTPException(status_code=400, detail="shaper_type must be 'none', 'zv', 'zvd', or 'ei'.")
    if not test_turntable and not test_elevation:
        raise HTTPException(status_code=400, detail="Select at least one axis (turntable or elevation).")
    if test_elevation and hub.rig.elev_mode == "stepper" and not hub.rig.arm_homed:
        raise HTTPException(
            status_code=409,
            detail="Elevation arm must be homed before running elevation vibration tests. Home the arm first or disable Elevation.",
        )

    run_id = f"rvib_{uuid.uuid4().hex[:8]}"
    await hub.hardware_lease.acquire("rig_vibration", label="Arm Vibration Tuning")
    try:
        is_sim = bool(hub.rig.is_simulated)
        hub.rig._stop_requested = False
        hub.vibration_stop_requested = False
        vib_state: Dict[str, Any] = {
            "active": True,
            "status": "running",
            "run_id": run_id,
            "phase": "preparing",
            "pct": 5,
            "message": "Starting phone IMU vibration stream...",
        }
        hub.vibration_state = dict(vib_state)
        await hub.broadcast_rig_vibration_update(dict(vib_state))
    except Exception:
        await asyncio.shield(hub.hardware_lease.release("rig_vibration"))
        raise

    async def _set_progress(phase: str, pct: int, message: str) -> None:
        vib_state.update({"phase": phase, "pct": int(pct), "message": message})
        hub.vibration_state = dict(vib_state)
        await hub.broadcast_rig_vibration_update(dict(vib_state))

    def _aborted() -> bool:
        return bool(hub.vibration_stop_requested or hub.rig._stop_requested)

    async def _record_window(duration_s: float) -> List[Dict[str, float]]:
        buf: List[Dict[str, float]] = []
        hub.imu_recording_target = buf
        try:
            end_t = time.monotonic() + max(0.05, float(duration_s))
            while time.monotonic() < end_t:
                if _aborted():
                    break
                await asyncio.sleep(min(0.05, max(0.0, end_t - time.monotonic())))
        finally:
            if hub.imu_recording_target is buf:
                hub.imu_recording_target = None
        return buf

    async def _wait_for_imu_stream(timeout_s: float = 2.5) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if _aborted():
                return False
            if hub.has_live_imu(max_age_s=0.8):
                return True
            await asyncio.sleep(0.05)
        return hub.has_live_imu(max_age_s=0.8)

    try:
        if not is_sim:
            await hub.set_phone_imu_stream(True, rate_hz=100, run_id=run_id)
            if not await _wait_for_imu_stream(2.5):
                p_entry = hub.find_calibration_phone_ws()
                if p_entry is None:
                    imu_err = (
                        "No iPhone connected. Connect your iPhone on the Capture page, "
                        "allow Motion access, and retry."
                    )
                else:
                    p_meta = p_entry[2]
                    dev_name_low = str(p_meta.get("device_name") or "").lower()
                    is_native_app = bool(
                        p_meta.get("supports_live_view")
                        or "native" in dev_name_low
                        or p_meta.get("sensor_mode") == "rear48MP"
                    )
                    if is_native_app:
                        imu_err = (
                            "Connected via Native iOS app, which does not stream 100 Hz IMU yet. "
                            "Either update the iOS app to Build 7 (CMMotionManager IMU), or open the Safari "
                            "Capture link on your iPhone and tap 'Tilt: Tap to Enable' to run the 20 s vibration test now."
                        )
                    else:
                        imu_err = (
                            "No live IMU samples received from Safari. Tap 'Tilt: Tap to Enable' "
                            "on your iPhone Capture page to grant Motion access, then retry."
                        )
                raise HTTPException(status_code=400, detail=imu_err)

        # Save baseline quiet noise floor
        await _set_progress("baseline", 12, "Measuring quiet baseline noise...")
        if is_sim:
            baseline_samples = rig_vibration.generate_synthetic_ringdown_samples(
                freq_hz=4.1, damping=0.05, peak_deg_s=0.0, duration_s=0.6, seed=11
            )
            await asyncio.sleep(0.02)
        else:
            baseline_samples = await _record_window(1.0)
        if _aborted():
            raise HTTPException(status_code=400, detail="Vibration calibration stopped.")

        base_tt = float(hub.rig.turntable_deg)
        base_arm = float(hub.rig.arm_deg)
        if test_elevation and base_arm > 58.0:
            elev_target = max(18.0, base_arm - 6.0)
        else:
            elev_target = min(64.0, base_arm + 6.0)

        tt_analysis: Optional[Dict[str, Any]] = None
        if test_turntable:
            await _set_progress("turntable", 28, "Testing turntable jog ring-down (+25° / -25°)...")
            tt_trials: List[Dict[str, Any]] = []
            for idx, delta in enumerate((25.0, -25.0), start=1):
                if _aborted():
                    raise HTTPException(status_code=400, detail="Vibration calibration stopped.")
                await hub.rig.move(turntable_deg=round(base_tt + (delta if idx == 1 else 0.0), 2))
                if is_sim:
                    samples = rig_vibration.generate_synthetic_ringdown_samples(
                        freq_hz=4.1, damping=0.05, peak_deg_s=6.8, duration_s=2.4, seed=100 + idx
                    )
                    t_stop = 0.0
                    await asyncio.sleep(0.02)
                else:
                    t_stop = time.time() * 1000.0
                    samples = await _record_window(2.4)
                tt_trials.append({"samples": samples, "t_stop_ms": t_stop})
                await _set_progress("turntable", 28 + idx * 14, f"Captured turntable trial {idx}/2...")
            tt_analysis = await asyncio.to_thread(
                rig_vibration.analyze_ringdown_trials,
                tt_trials,
                baseline_samples=baseline_samples,
            )

        elev_analysis: Optional[Dict[str, Any]] = None
        if test_elevation:
            await _set_progress("elevation", 60, "Testing elevation arm ring-down (±6°)...")
            el_trials: List[Dict[str, Any]] = []
            for idx, tgt in enumerate((elev_target, base_arm), start=1):
                if _aborted():
                    raise HTTPException(status_code=400, detail="Vibration calibration stopped.")
                await hub.rig.move(arm_deg=round(tgt, 1))
                if is_sim:
                    samples = rig_vibration.generate_synthetic_ringdown_samples(
                        freq_hz=3.4, damping=0.06, peak_deg_s=5.4, duration_s=2.4, seed=200 + idx
                    )
                    t_stop = 0.0
                    await asyncio.sleep(0.02)
                else:
                    t_stop = time.time() * 1000.0
                    samples = await _record_window(2.4)
                el_trials.append({"samples": samples, "t_stop_ms": t_stop})
                await _set_progress("elevation", 60 + idx * 10, f"Captured elevation trial {idx}/2...")
            elev_analysis = await asyncio.to_thread(
                rig_vibration.analyze_ringdown_trials,
                el_trials,
                baseline_samples=baseline_samples,
            )

        primary = tt_analysis or elev_analysis
        assert primary is not None
        rec_shaper = requested_shaper or str(primary.get("recommended_shaper") or "zvd")
        tt_freq = float(tt_analysis["freq_hz"]) if tt_analysis else 0.0
        elev_freq = float(elev_analysis["freq_hz"]) if elev_analysis else 0.0
        damping = float(primary.get("damping") or rig_vibration.DEFAULT_DAMPING)

        applied = False
        apply_note: Optional[str] = None
        rig_st = hub.rig.status_dict()
        if auto_apply:
            if hub.rig.shaper_supported:
                await _set_progress("applying", 84, f"Applying {rec_shaper.upper()} Input Shaper to rig...")
                rig_st = await hub.rig.set_input_shaper(
                    shaper_type=rec_shaper,
                    tt_freq_hz=tt_freq,
                    elev_freq_hz=elev_freq,
                    damping=damping,
                )
                applied = True
            else:
                apply_note = (
                    "Connected rig firmware does not expose Input Shaping yet (flash v0.3.1+). "
                    "Studio saved the measured settle delays and will use the live IMU gate immediately."
                )

        verification: Optional[Dict[str, Any]] = None
        if verify_after and applied and test_turntable and tt_analysis is not None:
            await _set_progress("verifying", 92, f"Verifying {rec_shaper.upper()} shaper attenuation...")
            await hub.rig.move(turntable_deg=round(base_tt + 25.0, 2))
            if is_sim:
                v_samples = rig_vibration.generate_synthetic_ringdown_samples(
                    freq_hz=4.1,
                    damping=0.05,
                    peak_deg_s=6.8,
                    duration_s=2.4,
                    shaper_type=rec_shaper,
                    shaper_freq_hz=tt_freq,
                    shaper_damping=damping,
                    seed=301,
                )
                v_t_stop = 0.0
                await asyncio.sleep(0.02)
            else:
                v_t_stop = time.time() * 1000.0
                v_samples = await _record_window(2.4)
            await hub.rig.move(turntable_deg=round(base_tt, 2))
            if v_samples:
                after_info = await asyncio.to_thread(
                    rig_vibration.analyze_ringdown_trials,
                    [{"samples": v_samples, "t_stop_ms": v_t_stop}],
                    baseline_samples=baseline_samples,
                )
                before_pk = float(tt_analysis.get("peak_gyro_deg_s") or 0.0)
                after_pk = float(after_info.get("peak_gyro_deg_s") or 0.0)
                red_pct = (
                    round(max(0.0, min(100.0, (1.0 - after_pk / max(before_pk, 1e-6)) * 100.0)), 1)
                    if before_pk > 0.05
                    else 0.0
                )
                verification = {
                    "before_peak_gyro_deg_s": round(before_pk, 3),
                    "after_peak_gyro_deg_s": round(after_pk, 3),
                    "measured_reduction_pct": red_pct,
                    "after_settle_ms": int(after_info.get("empirical_settle_ms") or 0),
                }

        shot_settle_ms = int(tt_analysis["empirical_settle_ms"]) if tt_analysis else 1250
        arm_settle_ms = int(elev_analysis["empirical_settle_ms"]) if elev_analysis else max(shot_settle_ms, 1500)
        if verification and verification.get("after_settle_ms"):
            shot_settle_ms = max(250, min(shot_settle_ms, int(verification["after_settle_ms"]) + 150))

        profile: Dict[str, Any] = {
            "schema_version": 1,
            "run_id": run_id,
            "rig_profile": hub.rig.rig_profile,
            "simulated": is_sim,
            "calibrated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "recommended_shaper": rec_shaper,
            "applied_to_rig": applied,
            "applied_shaper": dict(rig_st.get("input_shaper") or {}),
            "apply_note": apply_note,
            "turntable": tt_analysis,
            "elevation": elev_analysis,
            "recommended_shot_settle_ms": shot_settle_ms,
            "recommended_arm_settle_ms": arm_settle_ms,
            "verification": verification,
        }
        await asyncio.to_thread(rig_vibration.save_rig_vibration_profile, SCANS_DIR, profile)

        done_msg = (
            f"Done: {tt_freq:.2f} Hz detected · {rec_shaper.upper()} applied"
            + (f" ({verification['measured_reduction_pct']:.0f}% less sway)" if verification else "")
            if applied
            else f"Done: {primary['freq_hz']:.2f} Hz measured · smart settle {shot_settle_ms} ms saved"
        )
        hub.vibration_state = {
            "active": False,
            "status": "completed",
            "run_id": run_id,
            "phase": "done",
            "pct": 100,
            "message": done_msg,
            "result": profile,
        }
        await hub.broadcast_rig_vibration_update(dict(hub.vibration_state))
        return {"ok": True, "profile": profile, "rig_status": rig_st}
    except HTTPException as exc:
        hub.vibration_state = {
            "active": False,
            "status": "error",
            "run_id": run_id,
            "phase": "error",
            "pct": 0,
            "message": str(exc.detail),
        }
        await hub.broadcast_rig_vibration_update(dict(hub.vibration_state))
        raise
    except Exception as exc:
        hub.vibration_state = {
            "active": False,
            "status": "error",
            "run_id": run_id,
            "phase": "error",
            "pct": 0,
            "message": f"Vibration calibration failed: {exc}",
        }
        await hub.broadcast_rig_vibration_update(dict(hub.vibration_state))
        raise HTTPException(status_code=500, detail=f"Vibration calibration failed: {exc}") from exc
    finally:
        hub.imu_recording_target = None
        if not is_sim:
            await hub.set_phone_imu_stream(False, run_id=run_id)
        try:
            await asyncio.shield(hub.hardware_lease.release("rig_vibration"))
        except Exception:
            pass


@app.get("/api/rig/status")
async def rig_status() -> Dict:
    return {**hub.rig.status_dict(), "rig_calibration": _load_global_rig_calibration(allow_invalid=True)}


@app.post("/api/rig/config")
async def rig_config(payload: Dict) -> Dict:
    """Update ESP32 rig configuration (`rig_profile` / `elev_mode` / `elevation_gear_ratio` / `elev_dir_invert`; requires confirm_hardware=true)."""
    active_sid = hub.active_autoscan_session()
    if active_sid:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot change rig config while Auto-Scan is running on session '{active_sid}'. Stop Auto-Scan first.",
        )
    try:
        st = await hub.rig.update_config(
            elevation_gear_ratio=payload.get("elevation_gear_ratio"),
            rig_profile=payload.get("rig_profile"),
            elev_mode=payload.get("elev_mode"),
            elev_dir_invert=payload.get("elev_dir_invert"),
            confirm_hardware=(payload.get("confirm_hardware") is True),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RigNotHomedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    for sid in list(hub.clients.keys()):
        await hub.broadcast(sid, {"type": "rig_updated", "rig": st})
    return st


async def _rig_screen_call(call: Awaitable[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        return await call
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"The rig did not answer: {exc}") from exc


@app.get("/api/rig/screens")
async def rig_screens() -> Dict:
    """The screens the connected rig knows, and which one is chosen."""
    return await _rig_screen_call(hub.rig.list_screens())


@app.post("/api/rig/screens")
async def rig_set_screen(payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Choose the rig's `screen` ("auto", "off" or an id), or set `privacy_mode` for all of its displays."""
    payload = payload or {}
    screen, privacy_mode = payload.get("screen"), payload.get("privacy_mode")
    if not isinstance(screen, (str, type(None))) or not isinstance(privacy_mode, (bool, type(None))):
        raise HTTPException(status_code=400, detail="'screen' must be a string and 'privacy_mode' true or false.")
    if hub.active_autoscan_session() or hub.rig.busy:  # Saving it would disturb the motors
        raise HTTPException(status_code=409, detail="Wait until the rig is done, then change the screen.")
    st = await _rig_screen_call(hub.rig.set_screen(screen=screen, privacy_mode=privacy_mode))
    for sid in list(hub.clients.keys()):
        await hub.broadcast(sid, {"type": "rig_updated", "rig": st})
    return st


@app.post("/api/rig/pairing")
async def rig_allow_pairing(payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Whether whoever uses the knob of the connected rig may pair a phone with a code on its screen (master-only)."""
    allow = (payload or {}).get("allow")
    if not isinstance(allow, bool):
        raise HTTPException(status_code=400, detail="'allow' must be true or false.")
    try:
        hub.rig.allow_pairing(allow)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    hub.end_rig_pair_code()  # Also one that someone has just taken a picture of
    st = hub.rig.status_dict()
    await _broadcast_rig_updated(st)
    return st


@app.get("/api/rig/discover")
async def rig_discover_get(
    scan_lan: bool = Query(True),
    timeout_s: float = Query(0.55),
) -> Dict:
    """Auto-discover ESP32 motorized OrbitScan rigs on the local network."""
    return await hub.rig.discover_rigs(scan_lan=scan_lan, timeout_s=timeout_s)


@app.post("/api/rig/discover")
async def rig_discover_post(payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Auto-discover ESP32 motorized OrbitScan rigs (optionally probing caller-supplied URLs)."""
    payload = payload or {}
    raw_extra = payload.get("extra_urls")
    extra_urls = [str(u) for u in raw_extra] if isinstance(raw_extra, list) else None
    if extra_urls is not None and len(extra_urls) > MAX_RIG_DISCOVER_EXTRA_URLS:
        raise HTTPException(
            status_code=400,
            detail=f"extra_urls may contain at most {MAX_RIG_DISCOVER_EXTRA_URLS} URLs",
        )
    scan_lan = bool(payload.get("scan_lan", True))
    try:
        timeout_s = float(payload.get("timeout_s", 0.55))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="timeout_s must be a number") from exc
    try:
        return await hub.rig.discover_rigs(extra_urls=extra_urls, scan_lan=scan_lan, timeout_s=timeout_s)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/rig/connect")
async def rig_connect(request: Request, payload: Dict) -> Dict:
    default_host = os.environ.get("ORBITSCAN_RIG_HOST", "orbitscan-rig.local").strip() or "orbitscan-rig.local"
    url = str(payload.get("url") or f"http://{default_host}").strip()
    token = payload.get("token")
    callback_url = _rig_callback_url()
    try:
        st = await hub.rig.connect(url, token=token, studio_callback_url=callback_url)
        # The first rig that the owner connects may show pairing codes. Any later change is a choice in the settings.
        if hub.rig.pairing_key and hub.rig.trusted_pairing_key is None and _is_from_owner(request):
            hub.rig.allow_pairing(True)
            st = hub.rig.status_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RigNotHomedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    await _broadcast_rig_updated(st)
    return st


@app.post("/api/rig/auto-connect")
async def rig_auto_connect(payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Zero-friction rig discovery for bench scanning: reuses live rig or probes configured/mDNS rig."""
    payload = payload or {}
    if hub.rig.connected:
        return {"connected": True, "already_connected": True, "rig": hub.rig.status_dict(), "message": "Motorized rig ready."}

    default_host = os.environ.get("ORBITSCAN_RIG_HOST", "orbitscan-rig.local").strip() or "orbitscan-rig.local"
    target_url = str(payload.get("url") or f"http://{default_host}").strip()
    callback_url = _rig_callback_url()
    try:
        st = await asyncio.wait_for(
            hub.rig.connect(target_url, studio_callback_url=callback_url),
            timeout=2.5,
        )
        await _broadcast_rig_updated(st)
        return {"connected": True, "already_connected": False, "rig": st, "message": f"Connected to {target_url}."}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        if payload.get("fallback_simulator"):
            st = await hub.rig.connect("mock://simulator")
            for sid in list(hub.clients.keys()):
                await hub.broadcast(sid, {"type": "rig_updated", "rig": st})
            return {"connected": True, "already_connected": False, "rig": st, "message": "Connected to simulated rig."}
        return {
            "connected": False,
            "already_connected": False,
            "rig": hub.rig.status_dict(),
            "message": f"ESP32 rig not detected at {target_url} ({exc}). You can still scan manually or power on the rig.",
        }


def _push_rig_lcd(line1: str, line2: str = "", *, backlight: bool = True, ttl_s: float = 0.0) -> None:
    """Fire-and-forget update to the optional 1602A I2C LCD (no-op unless detected on real rig)."""
    if not hub.rig.connected or hub.rig.is_simulated or not hub.rig.display_detected:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            await hub.rig.set_display(line1, line2, backlight=backlight, ttl_s=ttl_s)
        except Exception:
            pass

    loop.create_task(_send())


@app.post("/api/rig/rename")
async def rig_rename(payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Assign or clear a friendly display name for the active rig (persisted in Studio + best-effort ESP32 NVS)."""
    payload = payload or {}
    if "name" not in payload or isinstance(payload["name"], bool) or (
        payload["name"] is not None and not isinstance(payload["name"], str)
    ):
        raise HTTPException(status_code=400, detail="Provide 'name' as a string (blank to reset).")
    st = await hub.rig.rename(payload["name"] or "")
    for sid in list(hub.clients.keys()):
        await hub.broadcast(sid, {"type": "rig_updated", "rig": st})
    return st


@app.post("/api/rig/display")
async def rig_set_display(payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Update or toggle backlight on the optional 1602A I2C LCD (`POST /display` on ESP32)."""
    payload = payload or {}
    line1 = str(payload.get("line1") or "OrbitScan Studio")
    line2 = str(payload.get("line2") or "")
    backlight = bool(payload.get("backlight", True))
    try:
        ttl_s = float(payload.get("ttl_s", 0.0))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="ttl_s must be a number") from exc
    if not math.isfinite(ttl_s) or ttl_s < 0.0:
        ttl_s = 0.0
    ttl_s = min(3600.0, ttl_s)
    ok = await hub.rig.set_display(line1, line2, backlight=backlight, ttl_s=ttl_s)
    return {
        "ok": bool(ok),
        "display_detected": bool(hub.rig.display_detected),
        "display": hub.rig.display_info,
    }


@app.post("/api/rig/button-trigger")
async def rig_button_trigger(request: Request, payload: Dict) -> Dict:
    """Receive what someone chose at the rig from the ESP32 (`start_scan`, `abort_scan` or `pair_phone`)."""
    rig_tok = get_rig_token()
    api_tok = get_api_token()
    provided = _extract_request_token(request)
    if rig_tok:
        if not verify_token_match(provided, rig_tok) and not (api_tok and verify_token_match(provided, api_tok)):
            raise HTTPException(status_code=401, detail="Invalid rig token")
    elif hub.rig.connected and not hub.rig.is_simulated:
        # When no shared token is configured, only accept pushes from loopback or the connected rig's own IP!
        peer = (request.client.host if request.client else "") or ""
        allowed_peers = {"127.0.0.1", "::1", "testclient"}
        if hub.rig.ip:
            allowed_peers.add(str(hub.rig.ip).strip())
        if hub.rig.url:
            try:
                url_host = (urllib.parse.urlparse(hub.rig.url).hostname or "").strip()
                if url_host:
                    allowed_peers.add(url_host)
            except ValueError:
                pass
        if peer and peer not in allowed_peers:
            raise HTTPException(status_code=403, detail="Button trigger rejected from untrusted source IP")

    if getattr(request.state, "rig_saved_ip_wake", False) and not hub.rig.connected:
        peer = ((request.client.host if request.client else "") or "").strip()
        if peer.startswith("::ffff:"):
            peer = peer[7:]
        try:
            st = await asyncio.wait_for(
                hub.rig.connect(
                    f"http://{peer}",
                    studio_callback_url=_rig_callback_url(),
                    ack_stale_pending=False,
                ),
                timeout=2.0,
            )
            await _broadcast_rig_updated(st)
        except Exception as exc:
            raise HTTPException(
                status_code=403,
                detail="Saved rig could not be verified at source IP",
            ) from exc

    action = str(payload.get("action") or "start_scan").strip().lower()
    seq_raw = payload.get("seq")
    try:
        seq = int(seq_raw) if seq_raw is not None else None
        press_ms = int(payload.get("press_ms") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="seq and press_ms must be integers") from exc

    try:
        deduped, event = await hub.rig.handle_button_trigger(
            action,
            seq=seq,
            press_ms=press_ms,
            source="esp32_push",
            hostname=payload.get("hostname"),
            ip=payload.get("ip"),
            fw_version=payload.get("fw_version"),
            photos=payload.get("photos"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"ok": True, "deduplicated": deduped, "event": event}


@app.post("/api/rig/simulate-button")
async def rig_simulate_button(payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Simulate a physical Lazy Susan Start Scan / Abort Scan button press for UI & test verification."""
    payload = payload or {}
    action = str(payload.get("action") or "start_scan").strip().lower()
    try:
        press_ms = int(payload.get("press_ms") or (180 if action == "start_scan" else 1800))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="press_ms must be an integer") from exc
    try:
        deduped, event = await hub.rig.handle_button_trigger(
            action,
            press_ms=press_ms,
            source="simulated",
            hostname=hub.rig.hostname or "orbitscan-rig-sim.local",
            ip=hub.rig.ip or "127.0.0.1",
            fw_version=hub.rig.fw_version,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "deduplicated": deduped, "event": event}


@app.get("/api/rig/events")
async def rig_events_sse(request: Request, once: bool = Query(False)) -> StreamingResponse:
    """Server-Sent Events stream pushing live ESP32 rig status and physical Start Scan button triggers."""
    if not once and len(hub.rig_sse_queues) >= MAX_SSE_SUBSCRIBERS:
        raise HTTPException(status_code=503, detail="Too many active rig event streams")
    q: asyncio.Queue = asyncio.Queue(maxsize=32)
    hub.rig_sse_queues.add(q)

    async def _stream():
        try:
            init_payload = json.dumps(hub.rig.status_dict())
            yield f"event: rig_status\ndata: {init_payload}\n\n"
            if once:
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev_name, ev_data = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"event: {ev_name}\ndata: {ev_data}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            hub.rig_sse_queues.discard(q)

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/rig/disconnect")
async def rig_disconnect() -> Dict:
    st = await hub.rig.disconnect(user_initiated=True)
    hub.end_rig_pair_code()
    await _broadcast_rig_updated(st)
    return st


@app.post("/api/rig/jog")
async def rig_jog(payload: Dict) -> Dict:
    if not hub.rig.connected:
        raise HTTPException(status_code=400, detail="Connect ESP32 rig (or Simulator) first")
    try:
        if payload.get("stop"):
            hub.calibration_stop_requested = True
            try:
                st = await hub.emergency_stop_rig(attempts=3)
            except Exception as exc:
                await hub._broadcast_stop_failure(str(exc))
                raise HTTPException(
                    status_code=502,
                    detail=f"STOP FAILED: CUT POWER TO RIG IMMEDIATELY ({exc})",
                ) from exc
        else:
            active_sid = hub.active_autoscan_session()
            if active_sid:
                raise HTTPException(
                    status_code=409,
                    detail=f"Cannot jog or home rig while Auto-Scan is running on session '{active_sid}'. Stop Auto-Scan first.",
                )
            av_busy_sid = active_vision_routes.get_busy_session()
            if av_busy_sid:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Cannot jog or home rig while AI Active Vision is controlling the rig on session '{av_busy_sid}'. "
                        "Press Emergency Stop first."
                    ),
                )
            async with hub.hardware_lease.hold("manual_jog", label="Manual Rig Jog"):
                hub.rig._stop_requested = False
                if payload.get("home"):
                    st = await hub.rig.home()
                elif "arm_probe_deg" in payload and payload["arm_probe_deg"] is not None:
                    try:
                        probe_val = float(payload["arm_probe_deg"])
                    except (TypeError, ValueError) as exc:
                        raise HTTPException(status_code=400, detail="arm_probe_deg must be a number between -3.0 and +3.0") from exc
                    st = await hub.rig.probe_arm(probe_val)
                elif "delta_deg" in payload:
                    st = await hub.rig.step(float(payload["delta_deg"]))
                else:
                    st = await hub.rig.move(
                        turntable_deg=payload.get("turntable_deg"),
                        arm_deg=payload.get("arm_deg"),
                    )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RigNotHomedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    for sid in list(hub.clients.keys()):
        await hub.broadcast(sid, {"type": "rig_updated", "rig": st})
    return st


def _parse_finite_vec3_payload(raw: Any, name: str) -> List[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise HTTPException(status_code=400, detail=f"{name} must be a 3-element numeric vector")
    out: List[float] = []
    for i, v in enumerate(raw):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise HTTPException(status_code=400, detail=f"{name}[{i}] must be a finite number")
        fv = float(v)
        if not math.isfinite(fv):
            raise HTTPException(status_code=400, detail=f"{name}[{i}] must be a finite number")
        out.append(fv)
    return out


def _parse_finite_mat4_payload(raw: Any, name: str) -> List[List[float]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise HTTPException(status_code=400, detail=f"{name} must be a 4x4 numeric matrix")
    rows: List[List[float]] = []
    for r_idx, row in enumerate(raw):
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            raise HTTPException(status_code=400, detail=f"{name}[{r_idx}] must have 4 finite numbers")
        vals: List[float] = []
        for c_idx, v in enumerate(row):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise HTTPException(status_code=400, detail=f"{name}[{r_idx}][{c_idx}] must be a finite number")
            fv = float(v)
            if not math.isfinite(fv):
                raise HTTPException(status_code=400, detail=f"{name}[{r_idx}][{c_idx}] must be a finite number")
            vals.append(fv)
        rows.append(vals)
    return rows


def _resolve_cad_to_scan_4x4(
    sdir: Path,
    session_data: Dict[str, Any],
    cad_job_id: Optional[str],
) -> Optional[List[List[float]]]:
    """Resolve row-major 4x4 CAD-to-scan matrix from a job's saved deviation metadata."""
    import numpy as np

    raw_jid = str(cad_job_id or "").strip()
    if not raw_jid:
        rb = session_data.get("cad_rebuild")
        if isinstance(rb, dict):
            raw_jid = str(rb.get("job_id") or "").strip()
    if not raw_jid or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", raw_jid):
        return None
    cad_job_dir = sdir / "cad_job"
    if sdir.is_symlink() or cad_job_dir.is_symlink():
        return None
    jdir = cad_job_dir / raw_jid
    jstate = jdir / "job_state.json"
    if jdir.is_symlink() or jstate.is_symlink():
        return None
    try:
        safe_jstate = ensure_within_dir(SCANS_DIR, jstate)
    except ValueError:
        return None
    if not safe_jstate.is_file():
        return None
    try:
        if safe_jstate.stat().st_size > 16 * 1024 * 1024:
            return None
        jd = json.loads(safe_jstate.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(jd, dict):
        return None
    dev = jd.get("deviation")
    if not isinstance(dev, dict):
        return None

    va = dev.get("view_alignment")
    if isinstance(va, dict):
        for key in ("scan_to_cad_rigid", "scan_to_cad_rotation"):
            cand = va.get(key)
            if isinstance(cand, (list, tuple)) and len(cand) == 4:
                try:
                    mat = np.asarray(cand, dtype=np.float64)
                    if mat.shape == (4, 4) and np.all(np.isfinite(mat)):
                        inv = np.linalg.inv(mat)
                        if np.all(np.isfinite(inv)):
                            return [[float(x) for x in row] for row in inv.tolist()]
                except (ValueError, TypeError, np.linalg.LinAlgError):
                    pass

    if str(dev.get("grade") or "").strip().upper() != "FAIL":
        legacy = dev.get("cad_to_scan_transform")
        if isinstance(legacy, (list, tuple)) and len(legacy) == 4:
            try:
                mat = np.asarray(legacy, dtype=np.float64)
                if mat.shape == (4, 4) and np.all(np.isfinite(mat)):
                    return [[float(x) for x in row] for row in mat.tolist()]
            except (ValueError, TypeError):
                pass
    return None


@app.post("/api/sessions/{session_id}/rig/aim-to-view")
async def rig_aim_to_view(session_id: str, payload: Dict = Body(default={})) -> Dict:
    """Solve (and optionally move) turntable & arm to match the user's current 3D viewport angle."""
    from backend.active_vision import solve_rig_pose_for_view

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object")

    view_dir_stl = _parse_finite_vec3_payload(payload.get("view_dir_stl"), "view_dir_stl")
    if math.sqrt(sum(c * c for c in view_dir_stl)) <= 1e-6:
        raise HTTPException(status_code=400, detail="view_dir_stl must be a non-zero finite 3-element vector")

    target_xyz_mm = (
        _parse_finite_vec3_payload(payload.get("target_xyz_mm"), "target_xyz_mm")
        if payload.get("target_xyz_mm") is not None
        else [0.0, 0.0, 0.0]
    )

    mesh_space = str(payload.get("mesh_space") or "scan").strip().lower()
    if mesh_space not in ("scan", "cad"):
        raise HTTPException(status_code=400, detail="mesh_space must be 'scan' or 'cad'")

    raw_cad_job_id = payload.get("cad_job_id")
    cad_job_id = str(raw_cad_job_id).strip() if isinstance(raw_cad_job_id, str) and raw_cad_job_id.strip() else None

    explicit_cad_to_scan = (
        _parse_finite_mat4_payload(payload.get("cad_to_scan_4x4"), "cad_to_scan_4x4")
        if payload.get("cad_to_scan_4x4") is not None
        else None
    )
    move = _parse_strict_bool(payload, "move", True)
    confirm_hardware = _parse_strict_bool(payload, "confirm_hardware", False)

    data = await asyncio.to_thread(_load_session, session_id)
    sdir = _session_dir(session_id)

    cad_to_mat_4x4: Optional[List[List[float]]] = None
    cad_alignment_used = False
    if mesh_space == "cad":
        if explicit_cad_to_scan is not None:
            cad_to_mat_4x4 = explicit_cad_to_scan
            cad_alignment_used = True
        else:
            resolved_xf = _resolve_cad_to_scan_4x4(sdir, data, cad_job_id)
            if resolved_xf is not None:
                cad_to_mat_4x4 = resolved_xf
                cad_alignment_used = True

    rig_cal = active_vision_routes._resolve_rig_calibration(data)
    active_pass = 2 if data.get("active_scan_pass") == 2 else 1
    pass_frames = _frames_for_pass(data.get("frames") or [], active_pass)
    current_tt = float(hub.rig.turntable_deg) if hub.rig.connected else None

    try:
        solved = await asyncio.to_thread(
            solve_rig_pose_for_view,
            view_dir_stl,
            target_xyz_mm=target_xyz_mm,
            cad_to_mat_4x4=cad_to_mat_4x4,
            rig_calibration=rig_cal,
            session_frames=pass_frames,
            arm_bounds_deg=(active_vision_routes.ARM_DEG_MIN, active_vision_routes.ARM_DEG_MAX),
            current_turntable_deg=current_tt,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    warnings: List[str] = []
    if solved.get("arm_clamped_reason") == "below_min":
        warnings.append("View elevation is below the 15° arm limit; clamped to 15°. Flip the part to inspect the underside.")
    elif solved.get("arm_clamped_reason") == "above_max":
        warnings.append("View elevation is above the 65° arm limit; clamped to 65°.")
    if mesh_space == "cad" and not cad_alignment_used:
        warnings.append("No CAD-to-scan alignment transform found; assuming CAD orientation matches the scan.")
    if data.get("dual_pass_stitch"):
        warnings.append("This mesh was stitched from a 2-pass flip into Pass 1's upright frame; ensure the physical part orientation matches Pass 1.")

    if not move:
        return {
            "ok": True,
            "moved": False,
            "solved": solved,
            "cad_alignment_used": cad_alignment_used,
            "warnings": warnings,
        }

    if not confirm_hardware:
        raise HTTPException(status_code=400, detail="Set confirm_hardware=true to move the physical rig.")
    if not hub.rig.connected:
        raise HTTPException(status_code=400, detail="Connect ESP32 rig (or Simulator) first")

    active_sid = hub.active_autoscan_session()
    if active_sid:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot aim rig while Auto-Scan is running on session '{active_sid}'. Stop Auto-Scan first.",
        )
    av_busy_sid = active_vision_routes.get_busy_session()
    if av_busy_sid:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot aim rig while AI Active Vision is controlling the rig on session '{av_busy_sid}'. "
                "Press Emergency Stop first."
            ),
        )

    try:
        async with hub.hardware_lease.hold("aim_to_view", session_id=session_id, label="Aim Rig to View"):
            hub.rig._stop_requested = False
            st = await hub.rig.move(
                turntable_deg=solved["unwrapped_turntable_deg"],
                arm_deg=solved["arm_deg"],
            )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RigNotHomedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    for sid in list(hub.clients.keys()):
        await hub.broadcast(sid, {"type": "rig_updated", "rig": st})
    return {
        "ok": True,
        "moved": True,
        "solved": solved,
        "cad_alignment_used": cad_alignment_used,
        "warnings": warnings,
        "rig": st,
    }


@app.post("/api/rig/leds")
async def rig_leds(payload: Dict) -> Dict:
    """Control the 4-LED directional photometric stereo ring on the ESP32 rig."""
    if not hub.rig.connected:
        raise HTTPException(status_code=400, detail="Connect ESP32 rig (or Simulator) first")
    try:
        st = await hub.rig.set_leds(
            mask=payload.get("mask"),
            index=payload.get("index"),
            all_on=payload.get("all"),
        )
    except RigNotHomedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    for sid in list(hub.clients.keys()):
        await hub.broadcast(sid, {"type": "rig_updated", "rig": st})
    return st


@app.post("/api/sessions/{session_id}/calibrate-lens")
async def calibrate_session_lens(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Self-calibrate exact camera intrinsics K + lens distortion from the session's ArUco mat photos."""
    payload = payload or {}
    data = _load_session(session_id)
    sdir = _session_dir(session_id)

    profile_name = str(payload.get("profile_name") or f"lens_{session_id}").strip()
    usable_paths = [
        sdir / "frames" / f["filename"]
        for f in data.get("frames", [])
        if f.get("analysis", {}).get("verdict") != "reject"
        and (sdir / "frames" / f["filename"]).exists()
    ]
    if len(usable_paths) < 4:
        raise HTTPException(
            status_code=400,
            detail=f"Need at least 4 sharp multi-angle mat photos to calibrate lens distortion (found {len(usable_paths)}).",
        )

    try:
        profile = await asyncio.to_thread(
            calibrate_lens_from_mat_images,
            usable_paths,
            profile_name,
            CALIBRATIONS_DIR,
            data.get("mat_preset", "standard"),
            float(data.get("printer_scale_factor", 1.0)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["lens_profile"] = profile
        _save_session(session_id, data)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return profile


@app.post("/api/sessions/{session_id}/upload-focus-bracket")
async def upload_focus_bracket(
    session_id: str,
    files: List[UploadFile] = File(...),
    camera_role: str = Form("single"),
    pair_id: str = Form(""),
    device_name: str = Form("iPhone 48MP Focus Stack"),
    align: bool = Form(True),
    upload_id: str = Form(""),
) -> Dict:
    """Fuse 2–7 focus-bracketed macro shots into one crisp all-in-focus frame & add to session."""
    args = (session_id, files, pair_id, device_name, align)
    safe_upload_id = _validate_upload_id(upload_id)
    if not safe_upload_id:
        return await _ingest_focus_bracket(*args)
    async with hub.upload_id_lock(session_id, safe_upload_id):
        existing = _find_uploaded_frame(session_id, safe_upload_id)
        return existing or await _ingest_focus_bracket(*args, upload_id=safe_upload_id)


async def _ingest_focus_bracket(
    session_id: str,
    files: List[UploadFile],
    pair_id: str,
    device_name: str,
    align: bool,
    *,
    upload_id: str = "",
) -> Dict:
    if len(files) < 2 or len(files) > 9:
        raise HTTPException(status_code=400, detail="Provide between 2 and 9 focus-bracketed images.")
    data = _load_session(session_id)
    sdir = _session_dir(session_id)

    frame_id = f"fs_{uuid.uuid4().hex[:8]}"
    role = "single"
    safe_pair_id = _sanitize_token(pair_id)
    bracket_dir = sdir / "brackets" / frame_id
    bracket_dir.mkdir(parents=True, exist_ok=True)

    bracket_paths: List[Path] = []
    for idx, f in enumerate(files):
        ext = _validate_image_extension(f.filename, ".jpg")
        p = ensure_within_dir(bracket_dir, bracket_dir / f"plane_{idx:02d}{ext}")
        raw_bytes = await read_upload_limited(f)
        await asyncio.to_thread(p.write_bytes, raw_bytes)
        del raw_bytes
        bracket_paths.append(p)

    stem = f"{safe_pair_id}_{role}_{frame_id}" if safe_pair_id else f"{role}_{frame_id}"
    stacked_path = ensure_within_dir(sdir / "frames", sdir / "frames" / f"{stem}.jpg")
    thumb_path = ensure_within_dir(sdir / "thumbs", sdir / "thumbs" / f"{stem}.jpg")

    stack_stats = await asyncio.to_thread(focus_stack_files, bracket_paths, stacked_path, align)
    analysis = await asyncio.to_thread(
        analyze_frame,
        stacked_path,
        data.get("mat_preset", "standard"),
        float(data.get("printer_scale_factor", 1.0)),
        thumb_path,
    )

    frame_record = {
        "id": frame_id,
        "filename": stacked_path.name,
        "thumb_url": f"/api/sessions/{session_id}/thumbs/{thumb_path.name}",
        "image_url": f"/api/sessions/{session_id}/frames/{stacked_path.name}",
        "camera_role": role,
        "pair_id": safe_pair_id or None,
        "device_name": device_name,
        "capture_skew_ms": 0.0,
        "has_native_depth": False,
        "is_focus_stacked": True,
        "focus_stack": stack_stats,
        "focus_bracket_count": len(bracket_paths),
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "analysis": analysis,
    }
    if upload_id:
        frame_record["upload_id"] = upload_id
    rig_pose = hub.shot_rig_poses.pop((session_id, safe_pair_id), None) if safe_pair_id else None
    shot_capture_meta: Dict[str, Any] = {}
    if isinstance(rig_pose, dict):
        rig_pose = dict(rig_pose)
        for _k in ("sensor_mode", "depth_source", "led_mask", "ps_group_id", "zoom_factor", "focus_bracket_count"):
            if _k in rig_pose:
                shot_capture_meta[_k] = rig_pose.pop(_k)
    if rig_pose is None and hub.rig.connected and not hub.rig.is_simulated:
        rig_pose = {
            "turntable_deg": round(float(hub.rig.turntable_deg), 2),
            "arm_deg": round(float(hub.rig.arm_deg), 1),
            "from_autoscan": False,
        }
    if rig_pose is not None:
        frame_record["rig_pose"] = rig_pose
    clean_sensor_mode = _sanitize_short_token(shot_capture_meta.get("sensor_mode"))
    if clean_sensor_mode is not None:
        frame_record["sensor_mode"] = clean_sensor_mode
    norm_depth_src = _normalize_depth_source(shot_capture_meta.get("depth_source"))
    if norm_depth_src is not None:
        frame_record["depth_source"] = norm_depth_src
    raw_shot_zoom = shot_capture_meta.get("zoom_factor")
    if isinstance(raw_shot_zoom, (int, float)) and not isinstance(raw_shot_zoom, bool) and math.isfinite(float(raw_shot_zoom)):
        frame_record["zoom_factor"] = round(float(raw_shot_zoom), 2)

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        active_pass = 2 if data.get("active_scan_pass") == 2 else 1
        if active_pass == 2:
            frame_record["scan_pass"] = 2
        data["capture_mode"] = "single"
        data.pop("rig_calibration", None)
        data["frames"].append(frame_record)
        data["coverage"] = compute_coverage_radar(_frames_for_pass(data["frames"], active_pass))
        _save_session(session_id, data)
        cov = data["coverage"]
        frame_count = len(data["frames"])

    delta_payload: Dict[str, Any] = {
        "frame_id": frame_record["id"],
        "filename": frame_record["filename"],
        "thumb_url": frame_record["thumb_url"],
        "verdict": analysis.get("verdict"),
        "quality_score": analysis.get("quality_score"),
        "detected_markers": int((analysis.get("pose") or {}).get("detected_markers") or 0),
        "has_native_depth": False,
        "is_focus_stacked": True,
    }
    for _opt_k in ("sensor_mode", "depth_source"):
        if _opt_k in frame_record:
            delta_payload[_opt_k] = frame_record[_opt_k]

    await hub.broadcast(session_id, {
        "type": "frame_added",
        "frame": frame_record,
        "coverage": cov,
        "frame_count": frame_count,
        "delta": delta_payload,
    })

    # Wake automated ESP32 multi-angle scan orchestrator if waiting for this focus-stacked shot!
    if safe_pair_id:
        waiter = hub.upload_waiters.get((session_id, safe_pair_id))
        if waiter is not None:
            ev, rec_list = waiter
            rec_list.append(frame_record)
            ev.set()

    return frame_record


@app.post("/api/sessions/{session_id}/photometric-stereo")
async def run_session_photometric_stereo(
    session_id: str,
    files: List[UploadFile] = File(...),
    ring_angle_deg: float = Form(38.0),
) -> Dict:
    """Solve 4-LED directional Photometric Stereo for tangent normal map, glare-free albedo, and micro-relief."""
    if len(files) < 3 or len(files) > 8:
        raise HTTPException(status_code=400, detail="Provide 3–8 directional LED images (4 LEDs recommended: Top, Right, Bottom, Left).")
    _load_session(session_id)
    sdir = _session_dir(session_id)

    run_id = f"ps_{uuid.uuid4().hex[:6]}"
    ps_in = sdir / "photometric" / run_id
    ps_in.mkdir(parents=True, exist_ok=True)
    ps_paths: List[Path] = []
    for idx, f in enumerate(files):
        ext = _validate_image_extension(f.filename, ".jpg")
        p = ensure_within_dir(ps_in, ps_in / f"led_{idx:02d}{ext}")
        raw_bytes = await read_upload_limited(f)
        await asyncio.to_thread(p.write_bytes, raw_bytes)
        del raw_bytes
        ps_paths.append(p)

    out_dir = sdir / "output"
    try:
        stats = await asyncio.to_thread(
            process_photometric_stereo_files,
            ps_paths,
            out_dir,
            run_id,
            float(ring_angle_deg),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    stats["urls"] = {
        "albedo": f"/api/sessions/{session_id}/artifacts/{Path(stats['outputs']['albedo']).name}",
        "normals": f"/api/sessions/{session_id}/artifacts/{Path(stats['outputs']['normals']).name}",
        "relief": f"/api/sessions/{session_id}/artifacts/{Path(stats['outputs']['relief']).name}",
    }

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["photometric_stereo"] = stats
        _save_session(session_id, data)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return stats


@app.post("/api/sessions/{session_id}/rescale")
async def rescale_session_model(session_id: str, payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    """1-Click handheld scale calibration: snap mesh to exact millimeters from one known dimension."""
    payload = payload or {}
    _load_session(session_id)
    sdir = _session_dir(session_id)
    out_dir = sdir / "output"

    raw_known = payload.get("known_dimension_mm")
    if raw_known is None or isinstance(raw_known, bool):
        raise HTTPException(status_code=400, detail="known_dimension_mm is required and must be a finite positive number")
    try:
        known_mm = float(raw_known)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="known_dimension_mm must be a number") from exc

    axis = str(payload.get("axis") or "longest").strip().lower()
    raw_measured = payload.get("measured_mm")
    measured_mm: Optional[float] = None
    if raw_measured is not None:
        if isinstance(raw_measured, bool):
            raise HTTPException(status_code=400, detail="measured_mm must be a finite positive number")
        try:
            measured_mm = float(raw_measured)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="measured_mm must be a number") from exc

    def _rescale(edited_stl: Optional[Path]) -> Dict[str, Any]:
        done = rescale_session_mesh(
            out_dir, known_dimension_mm=known_mm, axis=axis, measured_mm=measured_mm, measure_stl=edited_stl
        )
        # Invalidate stale derived outputs (print_ready_cad_mm.stl, rebuilt_cad_mm.*, etc.) so downstream
        # slicers, extensions, and CAD agents never receive the pre-rescale size!
        invalidated = _invalidate_derived_outputs(out_dir)
        if invalidated:
            done["invalidated_stale_outputs"] = invalidated
        return done

    try:
        result = await asyncio.to_thread(mesh_edit_sessions.rescale_with_edits, sdir, _rescale)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    report = result["metrology"]
    if report.get("dimensions_mm"):
        try:
            report["printer_fit"] = check_part_fit(report["dimensions_mm"])
        except ValueError:
            pass

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["metrology"] = report
        for stale_key in ("cad_cleanup", "dual_pass_stitch", "cad_rebuild"):
            data.pop(stale_key, None)
        _save_session(session_id, data)
    await mesh_edit_sessions.scan_changed(session_id)
    asyncio.create_task(asyncio.to_thread(prewarm_viewport_mesh_safe, out_dir / "calibrated_part_mm.stl", out_dir))
    await hub.broadcast(session_id, {"type": "metrology_updated", "metrology": report})
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return result


# Which file each `version` of a project's model is, and where it came from.
_MODEL_VERSIONS = {
    "scan": ("calibrated_part_mm.stl", "metrology"),
    "original": ("calibrated_part_mm.stl", "metrology"),
    "stitched": ("stitched_full_360_mm.stl", "dual_pass_stitch"),
    "cleaned": ("print_ready_cad_mm.stl", "cad_cleanup"),
    "edited": ("edited_part_mm.stl", "mesh_edit"),
    "cad": ("rebuilt_cad_mm.stl", "cad_rebuild"),
}


@app.post("/api/sessions/{session_id}/open-in-slicer", dependencies=[Depends(_require_cad_agent_mutation_gate)])
async def open_session_model_in_slicer(request: Request, session_id: str, payload: Dict = Body(...)) -> Dict:
    """Open one `version` of this project's model in the user's slicer.

    Without a version it is the best model: accepted CAD if there is one, otherwise the scan.
    """
    data = _load_session(session_id)
    out_dir = _session_dir(session_id) / "output"
    if out_dir.is_symlink():
        raise HTTPException(status_code=400, detail="Invalid model file")
    version = str(payload.get("version") or "").strip().lower()
    if version in ("", "best"):
        best = _compute_pipeline_handoff(session_id, data)["best_stl"]
        if best is None:
            raise HTTPException(status_code=404, detail="Build the 3D model first.")
        filename, source = best["filename"], best["source"]
    elif version in _MODEL_VERSIONS:
        filename, source = _MODEL_VERSIONS[version]
    else:
        raise HTTPException(
            status_code=400, detail="Unknown model version. Expected best, scan, stitched, cleaned, edited, or cad."
        )
    stl = out_dir / filename
    if stl.is_symlink():
        raise HTTPException(status_code=400, detail="Invalid model file")
    try:
        safe_out_dir = ensure_within_dir(SCANS_DIR, out_dir)
        safe_stl = ensure_within_dir(safe_out_dir, stl)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid model file") from exc
    if not safe_stl.is_file():
        raise HTTPException(status_code=404, detail="Requested model version is not available.")
    if not has_real_size(data):
        raise HTTPException(
            status_code=409, detail="This scan has no real size yet. Set one known dimension first, or it will print at the wrong size."
        )
    stl_url = f"/api/sessions/{session_id}/artifacts/{filename}"
    if not _is_loopback_client(request):
        return {
            "ok": True,
            "launched": False,
            "reason": "remote_client",
            "filename": filename,
            "stl_url": stl_url,
            "source": source,
        }
    named_dir = ensure_within_dir(safe_out_dir, safe_out_dir / "printer_dispatch")
    result = await asyncio.to_thread(
        launch_3mf_in_slicer,
        await asyncio.to_thread(copy_named_after_part, safe_stl, named_dir, data.get("name")),
        slicer_id=str(payload.get("slicer") or "auto"),
    )
    return {**result, "stl_url": stl_url, "source": source}


async def _clean_up_model(session_id: str, input_name: str = "calibrated_part_mm.stl", **options: Any) -> Dict:
    """Run CAD Cleanup on the edited part if there is one, otherwise on the scan, and save the report."""
    out_dir = _session_dir(session_id) / "output"
    clean = functools.partial(cleanup_scan_for_cad_print, **options)
    artifacts = f"/api/sessions/{session_id}/artifacts"
    if input_name in ("calibrated_part_mm.stl", "print_ready_cad_mm.stl", "edited_part_mm.stl"):
        report = await mesh_edit_sessions.clean_up_edit(session_id, clean)
        if report is not None:
            # Kept in the edit history, not as `cad_cleanup`: undoing it must leave nothing behind.
            return {**report, "download_url": f"{artifacts}/edited_part_mm.stl"}
    out_stl_raw = out_dir / "print_ready_cad_mm.stl"
    in_stl_raw = out_dir / input_name
    if out_dir.is_symlink() or in_stl_raw.is_symlink() or out_stl_raw.is_symlink():
        raise ValueError("Invalid model file")
    safe_out_dir = ensure_within_dir(SCANS_DIR, out_dir)
    safe_in_stl = ensure_within_dir(safe_out_dir, in_stl_raw)
    out_stl = ensure_within_dir(safe_out_dir, out_stl_raw)
    report = await asyncio.to_thread(clean, safe_in_stl, out_stl)
    report["download_url"] = f"{artifacts}/{out_stl.name}"
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["cad_cleanup"] = report
        _save_session(session_id, data)
    await mesh_edit_sessions.scan_changed(session_id)
    return report


@app.post("/api/sessions/{session_id}/cad-cleanup")
async def run_session_cad_cleanup(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Run Taubin volume-preserving denoising, orthogonal planar snapping, and metric screw-hole re-boring."""
    payload = payload or {}
    _load_session(session_id)
    sdir = _session_dir(session_id)
    raw_input_name = str(payload.get("input_filename") or "calibrated_part_mm.stl")
    input_name = _validate_safe_filename(raw_input_name)
    if not input_name.lower().endswith(".stl"):
        raise HTTPException(status_code=400, detail="input_filename must be a .stl file")
    out_dir = sdir / "output"
    in_stl_raw = out_dir / input_name
    if out_dir.is_symlink() or in_stl_raw.is_symlink() or (out_dir / "print_ready_cad_mm.stl").is_symlink():
        raise HTTPException(status_code=400, detail="Invalid model file")
    try:
        safe_out_dir = ensure_within_dir(SCANS_DIR, out_dir)
        in_stl = ensure_within_dir(safe_out_dir, in_stl_raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid input_filename") from exc
    if not in_stl.is_file():
        raise HTTPException(status_code=404, detail=f"Source STL '{input_name}' not found. Build a 3D model first.")

    try:
        taubin_iters = max(0, min(30, int(payload.get("taubin_iterations", 6))))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="taubin_iterations must be an integer") from exc

    try:
        report = await _clean_up_model(
            session_id,
            input_name,
            taubin_iterations=taubin_iters,
            snap_planes=bool(payload.get("snap_planes", True)),
            rebore_metric_holes=bool(payload.get("rebore_metric_holes", False)),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await hub.broadcast(session_id, {"type": "session_updated", "session": _load_session(session_id)})
    return report


@app.delete("/api/sessions/{session_id}/cad-cleanup")
async def revert_session_cad_cleanup(session_id: str) -> Dict:
    """Go back to the scan as it was before CAD Cleanup. The scan, a stitched scan and edits are kept."""
    _load_session(session_id)
    out_dir = _session_dir(session_id) / "output"
    cleaned = out_dir / "print_ready_cad_mm.stl"
    async with hub.session_lock(session_id):
        # Checked under session_lock before resolution: prevents TOCTOU swaps or symlinked output/files deleting the scan.
        if out_dir.is_symlink() or cleaned.is_symlink():
            raise HTTPException(status_code=400, detail="Invalid model file")
        try:
            safe_out_dir = ensure_within_dir(SCANS_DIR, out_dir)
            safe_cleaned = ensure_within_dir(safe_out_dir, cleaned)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid model file") from exc
        safe_cleaned.unlink(missing_ok=True)
        data = _load_session(session_id)
        data.pop("cad_cleanup", None)
        _save_session(session_id, data)
    await mesh_edit_sessions.scan_changed(session_id)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"ok": True, "reverted": True, "pipeline_handoff": _compute_pipeline_handoff(session_id, data)}


_STITCH_MERGE_MODES = ("auto", "poisson", "union")
_PASS1_STL_NAME = "pass1_calibrated_part_mm.stl"
_PASS2_STL_NAME = "pass2_calibrated_part_mm.stl"
_PASS2_REPORT_NAME = "pass2_metrology_report.json"
_PASS2_ORTHO_NAME = "pass2_ortho_metrology_debug.png"


def _frame_scan_pass(frame: Dict[str, Any]) -> int:
    return 2 if frame.get("scan_pass") == 2 else 1


def _frames_for_pass(frames: Sequence[Dict[str, Any]], scan_pass: int) -> List[Dict[str, Any]]:
    target = 2 if scan_pass == 2 else 1
    return [f for f in frames if isinstance(f, dict) and _frame_scan_pass(f) == target]


def _sync_flip_pass_counts(data: Dict[str, Any]) -> None:
    fp = data.get("flip_pass")
    if not isinstance(fp, dict):
        return
    frames = data.get("frames") or []
    p1 = _frames_for_pass(frames, 1)
    p2 = _frames_for_pass(frames, 2)
    p2_usable = sum(1 for f in p2 if (f.get("analysis") or {}).get("verdict") != "reject")
    fp["pass1_frame_count"] = len(p1)
    fp["pass2_frame_count"] = len(p2)
    fp["pass2_usable_count"] = p2_usable


def _reject_symlink_ancestors_within(path: Path, root_dir: Path, label: str) -> None:
    if root_dir.is_symlink():
        raise ValueError("Refusing symlink root directory")
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}")
    root_abs = Path(os.path.abspath(str(root_dir)))
    cur = Path(os.path.abspath(str(path))).parent
    while cur != root_abs:
        if cur.is_symlink():
            raise ValueError(f"Refusing symlink ancestor for {label}")
        if cur.parent == cur:
            break
        cur = cur.parent


def _atomic_copy_regular_file(src: Path, dst: Path, *, root_dir: Path) -> Path:
    """Atomically copy `src` to `dst` after pre-resolve symlink & containment checks."""
    _reject_symlink_ancestors_within(src, root_dir, "source file")
    _reject_symlink_ancestors_within(dst, root_dir, "destination file")
    safe_root = root_dir.resolve()
    safe_src_dir = ensure_within_dir(safe_root, src.parent)
    safe_src = ensure_within_dir(safe_src_dir, src)
    if not safe_src.is_file():
        raise FileNotFoundError(f"Missing source file: {src.name}")
    safe_dst_dir = ensure_within_dir(safe_root, dst.parent)
    safe_dst_dir.mkdir(parents=True, exist_ok=True)
    safe_dst = ensure_within_dir(safe_dst_dir, dst)
    tmp_path = safe_dst_dir / f".{safe_dst.name}.tmp.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}"
    if tmp_path.is_symlink():
        raise ValueError("Refusing symlink temporary file")
    try:
        shutil.copy2(safe_src, tmp_path)
        os.replace(tmp_path, safe_dst)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return safe_dst


def _atomic_write_json_safe(dst: Path, payload: Dict[str, Any], *, root_dir: Path) -> Path:
    _reject_symlink_ancestors_within(dst, root_dir, "JSON destination")
    safe_root = root_dir.resolve()
    safe_dst_dir = ensure_within_dir(safe_root, dst.parent)
    safe_dst_dir.mkdir(parents=True, exist_ok=True)
    safe_dst = ensure_within_dir(safe_dst_dir, dst)
    tmp_path = safe_dst_dir / f".{safe_dst.name}.tmp.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}"
    if tmp_path.is_symlink():
        raise ValueError("Refusing symlink temporary file")
    try:
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, safe_dst)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return safe_dst


async def _get_or_compute_flip_advisory(
    session_id: str,
    sdir: Path,
    metrology: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Read-only cached backfill of `flip_recommendation` offloaded off the event loop."""
    existing = metrology.get("flip_recommendation")
    if isinstance(existing, dict):
        return existing
    out_dir = sdir / "output"
    stl_path = out_dir / "calibrated_part_mm.stl"
    try:
        if out_dir.is_symlink() or stl_path.is_symlink():
            return None
        safe_out = ensure_within_dir(SCANS_DIR, out_dir)
        safe_stl = ensure_within_dir(safe_out, stl_path)
        if not safe_stl.is_file():
            return None
        mtime_ns = int(safe_stl.stat().st_mtime_ns)
    except (OSError, ValueError):
        return None
    cache_key = (session_id, mtime_ns)
    cached = hub.flip_advisory_cache.get(cache_key)
    if cached is not None:
        return cached
    adv = await asyncio.to_thread(
        assess_flip_recommendation_from_stl,
        safe_stl,
        closure_info=metrology.get("closure") if isinstance(metrology.get("closure"), dict) else None,
        platter_crop_diag=metrology.get("platter_crop") if isinstance(metrology.get("platter_crop"), dict) else None,
    )
    if adv is not None:
        if len(hub.flip_advisory_cache) >= 128:
            hub.flip_advisory_cache.pop(next(iter(hub.flip_advisory_cache)), None)
        hub.flip_advisory_cache[cache_key] = adv
    return adv


def _ensure_session_no_active_work(session_id: str) -> None:
    auto_st = hub.auto_scans.get(session_id)
    if isinstance(auto_st, dict) and auto_st.get("status") in ("running", "waiting_for_arm"):
        raise HTTPException(
            status_code=409,
            detail="An Auto-Scan is active or paused for this session. Finish or stop it first.",
        )
    active_job = hub.active_jobs.get(session_id)
    if isinstance(active_job, dict) and active_job.get("status") in ("queued", "running"):
        raise HTTPException(status_code=409, detail="A 3D reconstruction is currently running for this session.")
    if session_id in hub.active_stitches:
        raise HTTPException(status_code=409, detail="A dual-pass stitch is currently running for this session.")


async def _execute_same_project_stitch_unlocked(
    session_id: str,
    *,
    merge_mode: str = "auto",
    flip_pass_b: bool = True,
    allow_scale: Optional[bool] = None,
    track_active_stitch: bool = True,
) -> Dict[str, Any]:
    """Align & merge same-project Pass 1 + Pass 2 STLs without acquiring `heavy_job_runner.slot`."""
    if merge_mode not in _STITCH_MERGE_MODES:
        raise HTTPException(status_code=400, detail="merge_mode must be one of: auto, poisson, union")

    sdir = _session_dir(session_id)
    out_dir = sdir / "output"
    if out_dir.is_symlink():
        raise HTTPException(status_code=400, detail="Invalid output directory")
    try:
        safe_out_dir = ensure_within_dir(SCANS_DIR, out_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid output directory") from exc

    p1_snap = safe_out_dir / _PASS1_STL_NAME
    p1_default = safe_out_dir / "calibrated_part_mm.stl"
    p2_path = safe_out_dir / _PASS2_STL_NAME
    out_stl = safe_out_dir / "stitched_full_360_mm.stl"
    stale_clean = safe_out_dir / "print_ready_cad_mm.stl"

    for p, label in (
        (p1_snap, "Pass 1 STL"),
        (p1_default, "Pass 1 STL"),
        (p2_path, "Pass 2 STL"),
        (out_stl, "stitched output STL"),
        (stale_clean, "cleaned STL"),
    ):
        if p.is_symlink():
            raise HTTPException(status_code=400, detail=f"Refusing symlink for {label}")

    pass1_cand = p1_snap if p1_snap.is_file() else p1_default
    try:
        safe_pass1 = ensure_within_dir(safe_out_dir, pass1_cand)
        safe_pass2 = ensure_within_dir(safe_out_dir, p2_path)
        safe_out_stl = ensure_within_dir(safe_out_dir, out_stl)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid model path") from exc

    if not safe_pass1.is_file():
        raise HTTPException(status_code=404, detail="Pass 1 calibrated_part_mm.stl not found.")
    if not safe_pass2.is_file():
        raise HTTPException(status_code=404, detail="Pass 2 flipped model has not been built yet.")

    data_cur = await asyncio.to_thread(_load_session, session_id)
    fp_cur = data_cur.get("flip_pass") if isinstance(data_cur.get("flip_pass"), dict) else {}
    p1_cal = ((fp_cur.get("pass1_metrology") or data_cur.get("metrology") or {}).get("calibrated")) is True
    p2_cal = ((fp_cur.get("pass2_metrology") or {}).get("calibrated")) is True
    eff_allow_scale = (not (p1_cal and p2_cal)) if allow_scale is None else bool(allow_scale)

    if track_active_stitch:
        hub.active_stitches.append(session_id)
    try:
        try:
            report = await asyncio.to_thread(
                stitch_dual_pass_meshes,
                safe_pass1,
                safe_pass2,
                safe_out_stl,
                flip_pass_b=bool(flip_pass_b),
                merge_mode=merge_mode,
                allow_scale=eff_allow_scale,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not safe_out_dir.is_symlink() and not stale_clean.is_symlink() and stale_clean.is_file():
            try:
                ensure_within_dir(safe_out_dir, stale_clean).unlink(missing_ok=True)
            except (OSError, ValueError):
                pass

        report["same_project"] = True
        report["source_pass_b"] = "pass2"
        report["flip_session_id"] = session_id
        report["download_url"] = f"/api/sessions/{session_id}/artifacts/{safe_out_stl.name}"
        report["invalidated_stale_cleanup"] = True

        async with hub.session_lock(session_id):
            data = _load_session(session_id)
            data.pop("cad_cleanup", None)
            data["dual_pass_stitch"] = report
            fp = data.get("flip_pass") if isinstance(data.get("flip_pass"), dict) else {}
            fp["status"] = "stitched"
            fp["error"] = None
            fp["merge_mode"] = merge_mode
            fp["stitched_at"] = datetime.now().isoformat(timespec="seconds")
            fp["pass1_stl"] = safe_pass1.name
            fp["pass2_stl"] = safe_pass2.name
            data["flip_pass"] = fp
            data["active_scan_pass"] = 1
            data["coverage"] = compute_coverage_radar(_frames_for_pass(data.get("frames") or [], 1))
            _sync_flip_pass_counts(data)
            _save_session(session_id, data)

        await mesh_edit_sessions.scan_changed(session_id)
        asyncio.create_task(asyncio.to_thread(prewarm_viewport_mesh_safe, safe_out_stl, safe_out_dir))
        await hub.broadcast(session_id, {"type": "session_updated", "session": data})
        return report
    finally:
        if track_active_stitch and session_id in hub.active_stitches:
            hub.active_stitches.remove(session_id)


def _unlink_pass2_artifacts(out_dir: Path) -> None:
    if out_dir.is_symlink():
        return
    try:
        safe_out = ensure_within_dir(SCANS_DIR, out_dir)
    except ValueError:
        return
    for name in (_PASS2_STL_NAME, _PASS2_REPORT_NAME, _PASS2_ORTHO_NAME):
        cand = safe_out / name
        if cand.is_symlink():
            continue
        try:
            ensure_within_dir(safe_out, cand).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


@app.post("/api/sessions/{session_id}/flip-pass/start")
async def start_flip_pass(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Switch this project into Pass 2 capture mode after snapshotting Pass 1's calibrated STL."""
    payload = payload or {}
    auto_stitch = _parse_strict_bool(payload, "auto_stitch", True)
    reset_pass2 = _parse_strict_bool(payload, "reset_pass2", False)
    merge_mode = payload.get("merge_mode", "auto")
    if merge_mode not in _STITCH_MERGE_MODES:
        raise HTTPException(status_code=400, detail="merge_mode must be one of: auto, poisson, union")

    _ensure_session_no_active_work(session_id)
    sdir = _session_dir(session_id)
    out_dir = sdir / "output"
    pass1_src = out_dir / "calibrated_part_mm.stl"
    pass1_snap = out_dir / _PASS1_STL_NAME
    if out_dir.is_symlink() or pass1_src.is_symlink() or pass1_snap.is_symlink():
        raise HTTPException(status_code=400, detail="Invalid model file path")
    try:
        safe_out = ensure_within_dir(SCANS_DIR, out_dir)
        safe_src = ensure_within_dir(safe_out, pass1_src)
        safe_snap = ensure_within_dir(safe_out, pass1_snap)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid model file path") from exc
    if not safe_src.is_file():
        raise HTTPException(status_code=400, detail="Build Pass 1 before scanning the flipped side.")

    need_copy = True
    if safe_snap.is_file():
        try:
            need_copy = safe_snap.stat().st_mtime_ns < safe_src.stat().st_mtime_ns
        except OSError:
            need_copy = True
    if need_copy:
        try:
            await asyncio.to_thread(_atomic_copy_regular_file, safe_src, safe_snap, root_dir=SCANS_DIR)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Failed to snapshot Pass 1 STL: {exc}") from exc

    files_to_unlink: List[Path] = []
    dirs_to_rmtree: List[Path] = []
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        if reset_pass2:
            kept: List[Dict] = []
            for f in data.get("frames") or []:
                if _frame_scan_pass(f) == 2:
                    fps, dps = _collect_frame_unlink_targets(sdir, f)
                    files_to_unlink.extend(fps)
                    dirs_to_rmtree.extend(dps)
                else:
                    kept.append(f)
            data["frames"] = kept
        pass2_frames = _frames_for_pass(data.get("frames") or [], 2)
        prev_fp = data.get("flip_pass") if isinstance(data.get("flip_pass"), dict) else {}
        p2_stl_exists = (not (safe_out / _PASS2_STL_NAME).is_symlink()) and (safe_out / _PASS2_STL_NAME).is_file()
        fp: Dict[str, Any] = {
            **prev_fp,
            "status": "capturing" if pass2_frames else "ready_to_capture",
            "pass1_stl": _PASS1_STL_NAME,
            "pass2_stl": None if reset_pass2 else (_PASS2_STL_NAME if p2_stl_exists else None),
            "pass1_metrology": data.get("metrology") or prev_fp.get("pass1_metrology"),
            "pass2_metrology": None if reset_pass2 else prev_fp.get("pass2_metrology"),
            "auto_stitch": auto_stitch,
            "merge_mode": merge_mode,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "error": None,
        }
        data["flip_pass"] = fp
        data["active_scan_pass"] = 2
        data["coverage"] = compute_coverage_radar(pass2_frames)
        _sync_flip_pass_counts(data)
        _save_session(session_id, data)

    if reset_pass2:
        await asyncio.to_thread(_unlink_paths_and_dirs, files_to_unlink, dirs_to_rmtree)
        await asyncio.to_thread(_unlink_pass2_artifacts, safe_out)
    hub.live_hull_manager.evict(session_id)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"ok": True, "active_scan_pass": 2, "flip_pass": data["flip_pass"], "session": data}


@app.post("/api/sessions/{session_id}/flip-pass/cancel")
async def cancel_flip_pass(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Return the project to Pass 1 view, optionally discarding Pass 2 frames and mesh."""
    payload = payload or {}
    discard_pass2 = _parse_strict_bool(payload, "discard_pass2_frames", False)
    _ensure_session_no_active_work(session_id)
    sdir = _session_dir(session_id)
    out_dir = sdir / "output"
    files_to_unlink: List[Path] = []
    dirs_to_rmtree: List[Path] = []

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["active_scan_pass"] = 1
        if discard_pass2:
            kept: List[Dict] = []
            for f in data.get("frames") or []:
                if _frame_scan_pass(f) == 2:
                    fps, dps = _collect_frame_unlink_targets(sdir, f)
                    files_to_unlink.extend(fps)
                    dirs_to_rmtree.extend(dps)
                else:
                    kept.append(f)
            data["frames"] = kept
            data.pop("flip_pass", None)
        elif isinstance(data.get("flip_pass"), dict):
            p2_path = out_dir / _PASS2_STL_NAME
            p2_ok = (not out_dir.is_symlink()) and (not p2_path.is_symlink()) and p2_path.is_file()
            data["flip_pass"]["status"] = "ready_to_stitch" if p2_ok else "paused"
            _sync_flip_pass_counts(data)
        data["coverage"] = compute_coverage_radar(_frames_for_pass(data.get("frames") or [], 1))
        _save_session(session_id, data)

    if discard_pass2:
        await asyncio.to_thread(_unlink_paths_and_dirs, files_to_unlink, dirs_to_rmtree)
        await asyncio.to_thread(_unlink_pass2_artifacts, out_dir)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {
        "ok": True,
        "active_scan_pass": 1,
        "flip_pass": data.get("flip_pass"),
        "session": data,
    }


@app.post("/api/sessions/{session_id}/flip-pass/stitch")
async def stitch_same_project_flip_pass(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Stitch this project's Pass 1 STL and flipped Pass 2 STL into stitched_full_360_mm.stl."""
    payload = payload or {}
    data = await asyncio.to_thread(_load_session, session_id)
    fp = data.get("flip_pass") if isinstance(data.get("flip_pass"), dict) else {}
    merge_mode = payload.get("merge_mode", fp.get("merge_mode") or "auto")
    if merge_mode not in _STITCH_MERGE_MODES:
        raise HTTPException(status_code=400, detail="merge_mode must be one of: auto, poisson, union")
    flip_pass_b = _parse_strict_bool(payload, "flip_pass_b", True)
    allow_scale: Optional[bool] = None
    if "allow_scale" in payload and payload.get("allow_scale") is not None:
        allow_scale = _parse_strict_bool(payload, "allow_scale", False)

    _ensure_session_no_active_work(session_id)
    hub.active_stitches.append(session_id)
    try:
        async with heavy_job_runner.slot(
            job_id=f"stitch_{session_id}",
            kind="stitch",
            scan_id=session_id,
        ):
            return await _execute_same_project_stitch_unlocked(
                session_id,
                merge_mode=merge_mode,
                flip_pass_b=flip_pass_b,
                allow_scale=allow_scale,
                track_active_stitch=False,
            )
    finally:
        if session_id in hub.active_stitches:
            hub.active_stitches.remove(session_id)


@app.post("/api/sessions/{session_id}/stitch-flip")
async def run_session_stitch_flip(session_id: str, payload: Dict) -> Dict:
    use_same = _parse_strict_bool(payload, "use_same_project_pass2", False)
    if use_same:
        merge_mode = payload.get("merge_mode", "auto")
        if merge_mode not in _STITCH_MERGE_MODES:
            raise HTTPException(status_code=400, detail="merge_mode must be one of: auto, poisson, union")
        flip_pass_b = _parse_strict_bool(payload, "flip_pass_b", True)
        allow_scale: Optional[bool] = None
        if "allow_scale" in payload and payload.get("allow_scale") is not None:
            allow_scale = _parse_strict_bool(payload, "allow_scale", False)
        _ensure_session_no_active_work(session_id)
        hub.active_stitches.append(session_id)
        try:
            async with heavy_job_runner.slot(
                job_id=f"stitch_{session_id}",
                kind="stitch",
                scan_id=session_id,
            ):
                return await _execute_same_project_stitch_unlocked(
                    session_id,
                    merge_mode=merge_mode,
                    flip_pass_b=flip_pass_b,
                    allow_scale=allow_scale,
                    track_active_stitch=False,
                )
        finally:
            if session_id in hub.active_stitches:
                hub.active_stitches.remove(session_id)

    hub.active_stitches.append(session_id)
    try:
        async with heavy_job_runner.slot(
            job_id=f"stitch_{session_id}",
            kind="stitch",
            scan_id=session_id,
        ):
            return await _stitch_flip(session_id, payload)
    finally:
        if session_id in hub.active_stitches:
            hub.active_stitches.remove(session_id)


async def _stitch_flip(session_id: str, payload: Dict) -> Dict:
    """Align & merge a flipped bottom-pass scan onto this session's top-pass scan via Trimmed SVD ICP + CSG union."""
    flip_sid = str(payload.get("flip_session_id") or "").strip()
    if not flip_sid:
        raise HTTPException(status_code=400, detail="flip_session_id is required")
    if flip_sid == session_id:
        raise HTTPException(status_code=400, detail="Choose a different session for the flipped Pass B scan.")

    merge_mode = payload.get("merge_mode", "auto")
    if merge_mode not in _STITCH_MERGE_MODES:
        raise HTTPException(status_code=400, detail="merge_mode must be one of: auto, poisson, union")
    flip_pass_b = _parse_strict_bool(payload, "flip_pass_b", True)

    calibrated = [
        (_load_session(sid).get("metrology") or {}).get("calibrated") is True for sid in (session_id, flip_sid)
    ]
    # Two passes measured on the mat already share one scale; otherwise the stitch may have to correct it.
    allow_scale = _parse_strict_bool(payload, "allow_scale", not all(calibrated))

    pass_a_stl = _session_dir(session_id) / "output" / "calibrated_part_mm.stl"
    pass_b_stl = _session_dir(flip_sid) / "output" / "calibrated_part_mm.stl"
    if not pass_a_stl.exists():
        raise HTTPException(status_code=404, detail="Current session does not have calibrated_part_mm.stl yet.")
    if not pass_b_stl.exists():
        raise HTTPException(status_code=404, detail=f"Flipped session '{flip_sid}' does not have calibrated_part_mm.stl yet.")

    out_stl = _session_dir(session_id) / "output" / "stitched_full_360_mm.stl"
    try:
        report = await asyncio.to_thread(
            stitch_dual_pass_meshes,
            pass_a_stl,
            pass_b_stl,
            out_stl,
            flip_pass_b=flip_pass_b,
            merge_mode=merge_mode,
            allow_scale=allow_scale,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # M8: Invalidate any older print_ready_cad_mm.stl derived from Pass A alone so handoff serves the 360° stitch!
    stitch_out_dir = _session_dir(session_id) / "output"
    stale_clean = stitch_out_dir / "print_ready_cad_mm.stl"
    if not stitch_out_dir.is_symlink() and not stale_clean.is_symlink() and stale_clean.is_file():
        try:
            safe_stitch_dir = ensure_within_dir(SCANS_DIR, stitch_out_dir)
            ensure_within_dir(safe_stitch_dir, stale_clean).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass

    report["flip_session_id"] = flip_sid
    report["download_url"] = f"/api/sessions/{session_id}/artifacts/{out_stl.name}"
    report["invalidated_stale_cleanup"] = True

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data.pop("cad_cleanup", None)
        data["dual_pass_stitch"] = report
        _save_session(session_id, data)
    await mesh_edit_sessions.scan_changed(session_id)
    asyncio.create_task(asyncio.to_thread(prewarm_viewport_mesh_safe, out_stl, stitch_out_dir))
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return report


@app.delete("/api/sessions/{session_id}/stitch-flip")
async def revert_session_stitch_flip(session_id: str) -> Dict:
    """Go back to the top pass on its own. Both passes' scans are kept; a cleanup the stitch replaced is not restored."""
    _load_session(session_id)
    out_dir = _session_dir(session_id) / "output"
    stitched = out_dir / "stitched_full_360_mm.stl"
    async with hub.session_lock(session_id):
        # Checked before resolving: a link could otherwise lead to the scan and delete that instead.
        if out_dir.is_symlink() or stitched.is_symlink():
            raise HTTPException(status_code=400, detail="Invalid model file")
        try:
            safe_out_dir = ensure_within_dir(SCANS_DIR, out_dir)
            safe_stitched = ensure_within_dir(safe_out_dir, stitched)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid model file") from exc
        safe_stitched.unlink(missing_ok=True)
        data = _load_session(session_id)
        data.pop("dual_pass_stitch", None)
        p2_path = safe_out_dir / _PASS2_STL_NAME
        if isinstance(data.get("flip_pass"), dict) and not p2_path.is_symlink() and p2_path.is_file():
            data["flip_pass"]["status"] = "ready_to_stitch"
        _save_session(session_id, data)
    await mesh_edit_sessions.scan_changed(session_id)
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {"ok": True, "reverted": True, "pipeline_handoff": _compute_pipeline_handoff(session_id, data)}


def _parse_strict_bool(payload: Dict, key: str, default: bool) -> bool:
    if key not in payload or payload.get(key) is None:
        return default
    raw = payload.get(key)
    if not isinstance(raw, bool):
        raise HTTPException(status_code=400, detail=f"{key} must be a boolean")
    return raw is True


def _validate_elevation_angles(angles_raw: Any, *, max_deg: float = 68.0) -> List[float]:
    if not isinstance(angles_raw, list) or len(angles_raw) == 0 or len(angles_raw) > 12:
        raise HTTPException(status_code=400, detail="elevation_angles must be a non-empty list of 1..12 numbers")
    elevation_angles: List[float] = []
    for a in angles_raw:
        if isinstance(a, bool):
            raise HTTPException(status_code=400, detail="elevation_angles entries must be finite numbers")
        try:
            fv = float(a)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="elevation_angles entries must be finite numbers") from exc
        if not math.isfinite(fv) or fv < 0.0 or fv > 90.0:
            raise HTTPException(status_code=400, detail="elevation_angles entries must be finite degrees between 0 and 90")
        elevation_angles.append(max(12.0, min(float(max_deg), fv)))
    return elevation_angles


def _manual_arm_next_suggested_deg(ring_index: int, guidance_angles: Optional[List[float]]) -> Optional[float]:
    if guidance_angles:
        return float(guidance_angles[ring_index]) if 0 <= ring_index < len(guidance_angles) else None
    if ring_index == 1:
        return 30.0
    if ring_index == 2:
        return 46.0
    if ring_index == 3:
        return 62.0
    return None


def _manual_arm_paused_message(ring_index: int, captured_photos: int, next_suggested_deg: Optional[float]) -> str:
    ring_word = "ring" if ring_index == 1 else "rings"
    summary = f"{ring_index} {ring_word} done · {captured_photos} photos saved"
    if next_suggested_deg is not None:
        guidance = f"Move the arm to ~{round(next_suggested_deg)}°, then start Ring {ring_index + 1}."
    elif ring_index == 1:
        guidance = "Move the arm to a mid-low angle (around 30°), then start Ring 2."
    elif ring_index == 2:
        guidance = "Move the arm to a mid-high angle (around 46°), then start Ring 3."
    elif ring_index == 3:
        guidance = "Move the arm to a high angle (around 62°), then start Ring 4 — or finish now."
    else:
        guidance = "Adjust the arm for another angle if needed, or finish your scan."
    return f"Ring {ring_index} Complete — Move Arm ({summary}). {guidance}"


_FOCUS_BRACKET_MIN = 1
_FOCUS_BRACKET_MAX = 5
_CLOSE_2X_ZOOM_FACTOR = 2.0


def _capture_profile_zoom_hint(capture_profile: str) -> Optional[float]:
    """Return optical zoom factor hint for capture profiles that require close framing."""
    if str(capture_profile or "").strip().lower() == "close_2x_telephoto":
        return _CLOSE_2X_ZOOM_FACTOR
    return None


def _normalize_focus_bracket_count(raw: Any, *, default: int = 1, strict: bool = True) -> int:
    """Validate and clamp Auto-Scan focus_bracket_count into [_FOCUS_BRACKET_MIN, _FOCUS_BRACKET_MAX]."""
    safe_default = max(_FOCUS_BRACKET_MIN, min(_FOCUS_BRACKET_MAX, int(default)))
    if raw is None:
        return safe_default
    if isinstance(raw, bool):
        if strict:
            raise HTTPException(status_code=400, detail="focus_bracket_count must be an integer between 1 and 5")
        return safe_default
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        if strict:
            raise HTTPException(status_code=400, detail="focus_bracket_count must be an integer between 1 and 5") from exc
        return safe_default
    if not math.isfinite(val) or val < 1.0:
        if strict:
            raise HTTPException(status_code=400, detail="focus_bracket_count must be >= 1")
        return safe_default
    return max(_FOCUS_BRACKET_MIN, min(_FOCUS_BRACKET_MAX, int(round(val))))


def _compute_focus_bracket_positions(
    count: int,
    *,
    center: Optional[float] = None,
    spread: float = 0.14,
) -> List[float]:
    """Generate `count` normalized focus positions in [0.0, 1.0] centered around `center`."""
    n = max(_FOCUS_BRACKET_MIN, min(_FOCUS_BRACKET_MAX, int(count)))
    if n <= 1:
        return []
    c = 0.5
    if isinstance(center, (int, float)) and not isinstance(center, bool) and math.isfinite(float(center)):
        c = max(0.0, min(1.0, float(center)))
    half = max(0.04, min(0.45, float(spread)))
    lo = max(0.0, c - half)
    hi = min(1.0, c + half)
    if hi - lo < 0.04:
        lo = max(0.0, min(1.0 - 0.08, c - 0.04))
        hi = min(1.0, lo + 0.08)
    step = (hi - lo) / float(n - 1)
    return [round(lo + i * step, 4) for i in range(n)]


def _normalize_focus_bracket_positions(
    raw: Any,
    count: int,
    *,
    center: Optional[float] = None,
    strict: bool = True,
) -> List[float]:
    """Validate optional explicit focus_bracket_positions or synthesize defaults for `count`."""
    if count <= 1:
        return []
    if raw is None:
        return _compute_focus_bracket_positions(count, center=center)
    if not isinstance(raw, list) or len(raw) < 2 or len(raw) > _FOCUS_BRACKET_MAX:
        if strict:
            raise HTTPException(
                status_code=400,
                detail="focus_bracket_positions must be a list of 2 to 5 normalized focus positions in [0.0, 1.0]",
            )
        return _compute_focus_bracket_positions(count, center=center)
    parsed: List[float] = []
    for item in raw:
        if isinstance(item, bool):
            if strict:
                raise HTTPException(status_code=400, detail="focus_bracket_positions entries must be finite floats in [0.0, 1.0]")
            return _compute_focus_bracket_positions(count, center=center)
        try:
            fv = float(item)
        except (TypeError, ValueError) as exc:
            if strict:
                raise HTTPException(status_code=400, detail="focus_bracket_positions entries must be finite floats in [0.0, 1.0]") from exc
            return _compute_focus_bracket_positions(count, center=center)
        if not math.isfinite(fv) or fv < 0.0 or fv > 1.0:
            if strict:
                raise HTTPException(status_code=400, detail="focus_bracket_positions entries must be within [0.0, 1.0]")
            return _compute_focus_bracket_positions(count, center=center)
        parsed.append(round(fv, 4))
    return parsed


def _normalize_prescan_scale_reference(
    raw_ref: Any,
    raw_scale: Any,
    *,
    strict: bool = True,
) -> tuple[Optional[Dict[str, Any]], Optional[float]]:
    """Validate and normalize optional pre-scan metric scale reference metadata for close-framed captures."""
    scale_val: Optional[float] = None
    if raw_scale is not None:
        if isinstance(raw_scale, bool):
            if strict:
                raise HTTPException(status_code=400, detail="calibration_scale_mm_per_unit must be a positive finite number")
        else:
            try:
                sv = float(raw_scale)
            except (TypeError, ValueError) as exc:
                if strict:
                    raise HTTPException(status_code=400, detail="calibration_scale_mm_per_unit must be a positive finite number") from exc
                sv = float("nan")
            if not math.isfinite(sv) or sv <= 0.0 or sv > 1_000_000.0:
                if strict:
                    raise HTTPException(status_code=400, detail="calibration_scale_mm_per_unit must be in (0, 1000000]")
            else:
                scale_val = round(sv, 6)

    clean_ref: Optional[Dict[str, Any]] = None
    if raw_ref is not None:
        if not isinstance(raw_ref, dict):
            if strict:
                raise HTTPException(status_code=400, detail="prescan_scale_reference must be a JSON object")
            return None, scale_val
        clean_ref = {}
        src_token = _sanitize_short_token(raw_ref.get("source"), max_len=64)
        clean_ref["source"] = src_token or "prescan_mat"

        ref_scale_raw = raw_ref.get("scale_mm_per_unit")
        if ref_scale_raw is None:
            ref_scale_raw = raw_ref.get("calibration_scale_mm_per_unit")
        if ref_scale_raw is not None:
            if isinstance(ref_scale_raw, bool):
                if strict:
                    raise HTTPException(status_code=400, detail="prescan_scale_reference.scale_mm_per_unit must be positive")
            else:
                try:
                    rsv = float(ref_scale_raw)
                except (TypeError, ValueError) as exc:
                    if strict:
                        raise HTTPException(status_code=400, detail="prescan_scale_reference.scale_mm_per_unit must be numeric") from exc
                    rsv = float("nan")
                if not math.isfinite(rsv) or rsv <= 0.0 or rsv > 1_000_000.0:
                    if strict:
                        raise HTTPException(status_code=400, detail="prescan_scale_reference.scale_mm_per_unit must be in (0, 1000000]")
                else:
                    clean_ref["scale_mm_per_unit"] = round(rsv, 6)
                    if scale_val is None:
                        scale_val = clean_ref["scale_mm_per_unit"]

        for str_key in ("mat_preset", "captured_at"):
            tok = _sanitize_short_token(raw_ref.get(str_key), max_len=64)
            if tok is not None:
                clean_ref[str_key] = tok
        notes_tok = _sanitize_short_token(raw_ref.get("notes"), max_len=240)
        if notes_tok is not None:
            clean_ref["notes"] = notes_tok
        for float_key in ("rms_error_mm", "distance_mm", "turntable_radius_mm"):
            rv = raw_ref.get(float_key)
            if rv is not None and not isinstance(rv, bool):
                try:
                    fv = float(rv)
                    if math.isfinite(fv) and fv >= 0.0:
                        clean_ref[float_key] = round(fv, 4)
                except (TypeError, ValueError) as exc:
                    if strict:
                        raise HTTPException(
                            status_code=400,
                            detail=f"prescan_scale_reference.{float_key} must be finite >= 0",
                        ) from exc
        dm_raw = raw_ref.get("detected_markers")
        if dm_raw is not None and not isinstance(dm_raw, bool):
            try:
                dm_int = int(dm_raw)
                if dm_int >= 0:
                    clean_ref["detected_markers"] = dm_int
            except (TypeError, ValueError) as exc:
                if strict:
                    raise HTTPException(
                        status_code=400,
                        detail="prescan_scale_reference.detected_markers must be an integer >= 0",
                    ) from exc
        raw_fids = raw_ref.get("frame_ids")
        if isinstance(raw_fids, list):
            fids = [t for t in (_sanitize_short_token(x, max_len=64) for x in raw_fids[:16]) if t]
            if fids:
                clean_ref["frame_ids"] = fids

        if scale_val is not None and "scale_mm_per_unit" not in clean_ref:
            clean_ref["scale_mm_per_unit"] = scale_val

    return clean_ref, scale_val


def _build_set_capture_profile_msg(
    capture_profile: str,
    *,
    lock_ae_wb: bool = False,
    focus_bracket_count: int = 1,
    focus_bracket_positions: Optional[List[float]] = None,
    zoom_factor_override: Optional[float] = None,
) -> Dict[str, Any]:
    """Construct `set_capture_profile` WS payload (preserving exact legacy schema for existing profiles)."""
    msg: Dict[str, Any] = {
        "type": "set_capture_profile",
        "profile": str(capture_profile),
        "lock_ae_wb": bool(lock_ae_wb),
    }
    if (
        zoom_factor_override is not None
        and not isinstance(zoom_factor_override, bool)
        and math.isfinite(float(zoom_factor_override))
    ):
        msg["zoom_factor"] = round(float(zoom_factor_override), 2)
    else:
        zoom_hint = _capture_profile_zoom_hint(capture_profile)
        if zoom_hint is not None:
            msg["zoom_factor"] = zoom_hint
    fb_count = _normalize_focus_bracket_count(focus_bracket_count, default=1, strict=False)
    if fb_count > 1:
        msg["focus_bracket_count"] = fb_count
        msg["focus_bracket_positions"] = list(
            focus_bracket_positions or _compute_focus_bracket_positions(fb_count)
        )
    return msg


def _record_autoscan_received_frames(state: Dict[str, Any], frames: List[Dict[str, Any]]) -> None:
    """Update Auto-Scan captured photo counters, tracking focus-stacked frames vs single-frame fallback."""
    if not frames:
        return
    state["captured_photos"] = int(state.get("captured_photos") or 0) + len(frames)
    want_focus_bracket = int(state.get("focus_bracket_count") or 1) > 1
    for fr in frames:
        if isinstance(fr, dict) and fr.get("is_focus_stacked") is True:
            state["focus_stacked_photos"] = int(state.get("focus_stacked_photos") or 0) + 1
        elif want_focus_bracket:
            state["single_frame_fallback_photos"] = int(state.get("single_frame_fallback_photos") or 0) + 1


def _attach_autoscan_resume_context(state: Dict[str, Any]) -> None:
    """Attach structured `resume_context` and `can_resume` when a motorized or manual-arm Auto-Scan stops."""
    if not isinstance(state, dict):
        return
    if state.get("is_cleanup"):
        state["can_resume"] = False
        state.pop("resume_context", None)
        return

    manual_arm = bool(state.get("manual_arm", False))
    elevation_angles = [float(a) for a in (state.get("elevation_angles") or [])]
    shots_per_ring = max(1, int(state.get("shots_per_ring") or 18))
    capture_mode = str(state.get("capture_mode") or "stop_and_go")
    capture_profile = str(state.get("capture_profile") or "standard_rear_1x")
    shots_multiplier = len(_PHOTOMETRIC_LED_QUADRANTS) if capture_profile == "photometric_4led" else 1
    completed_shots = max(0, int(state.get("completed_shots") or 0))
    ring_completed_shots = max(0, int(state.get("ring_completed_shots") or 0))
    ring_index = max(1, int(state.get("ring_index") or 1))
    captured_photos = max(0, int(state.get("captured_photos") or 0))

    advance_ring_on_resume = False
    if manual_arm:
        if ring_completed_shots >= shots_per_ring:
            last_ring_idx = ring_index - 1
            last_shot_idx = shots_per_ring - 1
            next_ring_idx = ring_index
            next_shot_idx = 0
            advance_ring_on_resume = True
        else:
            last_ring_idx = ring_index - 1
            last_shot_idx = ring_completed_shots - 1
            next_ring_idx = ring_index - 1
            next_shot_idx = ring_completed_shots
        can_resume = True
    elif capture_mode == "continuous_sweep":
        raw_next_ring = state.get("_next_ring_idx")
        if isinstance(raw_next_ring, int) and not isinstance(raw_next_ring, bool) and raw_next_ring >= 0:
            next_ring_idx = raw_next_ring
        else:
            next_ring_idx = completed_shots // shots_per_ring
        last_ring_idx = max(0, next_ring_idx - 1) if next_ring_idx > 0 else 0
        last_shot_idx = (shots_per_ring - 1) if next_ring_idx > 0 else -1
        next_shot_idx = 0
        can_resume = bool(elevation_angles) and next_ring_idx < len(elevation_angles)
    else:
        raw_next_ring = state.get("_next_ring_idx")
        raw_next_shot = state.get("_next_shot_idx")
        if (
            isinstance(raw_next_ring, int)
            and not isinstance(raw_next_ring, bool)
            and raw_next_ring >= 0
            and isinstance(raw_next_shot, int)
            and not isinstance(raw_next_shot, bool)
            and raw_next_shot >= 0
        ):
            next_ring_idx = raw_next_ring
            next_shot_idx = raw_next_shot
        else:
            done_positions = completed_shots // shots_multiplier
            next_ring_idx = done_positions // shots_per_ring
            next_shot_idx = done_positions % shots_per_ring

        raw_last_ring = state.get("_last_completed_ring_idx")
        raw_last_shot = state.get("_last_completed_shot_idx")
        if (
            isinstance(raw_last_ring, int)
            and not isinstance(raw_last_ring, bool)
            and isinstance(raw_last_shot, int)
            and not isinstance(raw_last_shot, bool)
        ):
            last_ring_idx = raw_last_ring
            last_shot_idx = raw_last_shot
        elif next_ring_idx == 0 and next_shot_idx == 0:
            last_ring_idx = 0
            last_shot_idx = -1
        else:
            prev_pos = max(0, next_ring_idx * shots_per_ring + next_shot_idx - 1)
            last_ring_idx = prev_pos // shots_per_ring
            last_shot_idx = prev_pos % shots_per_ring
        can_resume = bool(elevation_angles) and next_ring_idx < len(elevation_angles) and next_shot_idx < shots_per_ring

    state["can_resume"] = can_resume
    if can_resume:
        state["resume_context"] = {
            "elevation_angles": elevation_angles,
            "shots_per_ring": shots_per_ring,
            "settle_ms": int(state.get("settle_ms") if state.get("settle_ms") is not None else 200),
            "upload_timeout_s": float(state.get("upload_timeout_s") or 12.0),
            "auto_reconstruct": bool(state.get("auto_reconstruct", True)),
            "dry_run": bool(state.get("dry_run", False)),
            "detail": str(state.get("detail") or "full"),
            "max_polys": _normalize_poly_budget(state.get("max_polys")),
            "preset": state.get("preset"),
            "cpu_mode": state.get("cpu_mode"),
            "manual_arm": manual_arm,
            "capture_mode": capture_mode,
            "capture_profile": capture_profile,
            "zoom_factor": state.get("zoom_factor"),
            "focus_bracket_count": _normalize_focus_bracket_count(state.get("focus_bracket_count"), default=1, strict=False),
            "focus_bracket_positions": list(state.get("focus_bracket_positions") or []),
            "focus_stacked_photos": int(state.get("focus_stacked_photos") or 0),
            "single_frame_fallback_photos": int(state.get("single_frame_fallback_photos") or 0),
            "prescan_scale_reference": dict(state["prescan_scale_reference"]) if isinstance(state.get("prescan_scale_reference"), dict) else None,
            "calibration_scale_mm_per_unit": state.get("calibration_scale_mm_per_unit"),
            "surface_mode": str(state.get("surface_mode") or "standard"),
            "auto_torch": bool(state.get("auto_torch", False)),
            "auto_torch_below_deg": float(
                state.get("auto_torch_below_deg") if state.get("auto_torch_below_deg") is not None else 50.0
            ),
            "auto_focus_platter": bool(state.get("auto_focus_platter", True)),
            "sweep_speed_deg_s": float(state.get("sweep_speed_deg_s") or 30.0),
            "scan_pass": 2 if state.get("scan_pass") == 2 else 1,
            "completed_shots": completed_shots,
            "ring_completed_shots": ring_completed_shots,
            "ring_index": ring_index,
            "last_ring_idx": last_ring_idx,
            "last_shot_idx": last_shot_idx,
            "next_ring_idx": next_ring_idx,
            "next_shot_idx": next_shot_idx,
            "captured_photos": captured_photos,
            "scan_start_deg": state.get("_scan_start_deg"),
            "scan_sign": state.get("_scan_sign"),
            "ring_start_deg": state.get("_ring_start_deg"),
            "advance_ring_on_resume": advance_ring_on_resume,
            "can_resume": True,
        }
    else:
        state.pop("resume_context", None)


async def _start_manual_arm_ring(
    session_id: str,
    *,
    auto_reconstruct_override: Optional[bool] = None,
) -> Dict:
    """Advance an existing Manual Arm scan from `waiting_for_arm` to the next 360° ring."""
    _load_session(session_id)
    if not hub.rig.connected:
        raise HTTPException(
            status_code=400,
            detail="ESP32 motorized rig is offline. Power on orbitscan-rig.local or tap Simulate Rig.",
        )

    state = hub.auto_scans.get(session_id)
    if not isinstance(state, dict) or state.get("manual_arm") is not True or state.get("status") != "waiting_for_arm":
        raise HTTPException(
            status_code=409,
            detail="No Manual Arm scan is paused waiting for the next ring on this session.",
        )

    for other_sid, other_task in list(hub.auto_scan_tasks.items()):
        if other_task and not other_task.done():
            raise HTTPException(
                status_code=409,
                detail=f"Motorized rig is already busy running an Auto-Scan for session '{other_sid}'. Stop it first.",
            )
    for other_sid, other_st in list(hub.auto_scans.items()):
        if isinstance(other_st, dict) and other_st.get("status") == "running":
            raise HTTPException(
                status_code=409,
                detail=f"Motorized rig is already busy running an Auto-Scan for session '{other_sid}'. Stop it first.",
            )

    prev_state = copy.deepcopy(state)
    await hub.hardware_lease.acquire(
        "auto_scan",
        session_id=session_id,
        label="Auto-Scan (Manual Arm)",
        allow_reentrant=False,
    )
    if not hub.hardware_lease.is_held_by("auto_scan", session_id=session_id):
        raise HTTPException(
            status_code=409,
            detail="Hardware lease was preempted by Emergency Stop before Auto-Scan started.",
        )
    if hub.auto_scans.get(session_id) is not state or state.get("status") != "waiting_for_arm":
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise HTTPException(
            status_code=409,
            detail="No Manual Arm scan is paused waiting for the next ring on this session.",
        )
    try:
        hub.rig._stop_requested = False
        if auto_reconstruct_override is not None:
            state["auto_reconstruct"] = auto_reconstruct_override

        shots_per_ring = int(state.get("shots_per_ring") or 18)
        next_ring = int(state.get("ring_index") or 0) + 1
        state["ring_index"] = next_ring
        state["total_rings"] = None
        state["ring_completed_shots"] = 0
        state["total_shots"] = next_ring * shots_per_ring
        state["status"] = "running"
        state["stop_requested"] = False
        state["can_resume"] = False
        state.pop("resume_context", None)
        state["error"] = None
        state["next_suggested_deg"] = None
        state["message"] = f"Ring {next_ring} · Spinning 360°"
        state["arm_deg"] = hub.rig.arm_deg
        state["turntable_deg"] = hub.rig.turntable_deg

        task = asyncio.create_task(_run_manual_arm_ring_loop(session_id))
        hub.auto_scan_tasks[session_id] = task
    except BaseException:
        hub.auto_scans[session_id] = prev_state
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise
    await hub.broadcast(
        session_id,
        {
            "type": "autoscan_update",
            "auto_scan": state,
            "rig": hub.rig.status_dict(),
        },
    )
    return state


@app.post("/api/sessions/{session_id}/auto-scan/start")
async def start_auto_scan(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Hands-free ESP32 Automated 360° Multi-Angle Scan (Full Auto 2-Axis or Auto Turntable · Manual Arm)!

    In Full Auto mode, sweeps the motorized elevation arm across each requested angle ring,
    steps the motorized Lazy Susan 360°, pauses to eliminate vibration, triggers the connected
    iPhone(s) + verifies sharpness, and optionally launches Apple Silicon 3D reconstruction.

    In Manual Arm mode (`manual_arm: true`), drives ONLY the turntable 360° per ring without
    ever homing or commanding the elevation arm, pausing in `waiting_for_arm` between rings.
    """
    payload = payload or {}
    session_data_for_pass = _load_session(session_id)
    active_scan_pass = 2 if session_data_for_pass.get("active_scan_pass") == 2 else 1
    if not hub.rig.connected and payload.get("auto_connect_rig", True):
        try:
            st = await asyncio.wait_for(
                hub.rig.connect("http://orbitscan-rig.local", studio_callback_url=_rig_callback_url()),
                timeout=2.5,
            )
            await _broadcast_rig_updated(st)
        except Exception:
            pass
    if not hub.rig.connected:
        raise HTTPException(status_code=400, detail="ESP32 motorized rig is offline. Power on orbitscan-rig.local or tap Simulate Rig.")

    # Enforce a rig-wide lock so two sessions can NEVER drive the same motorized rig simultaneously!
    for other_sid, other_task in list(hub.auto_scan_tasks.items()):
        if other_task and not other_task.done():
            if other_sid == session_id:
                raise HTTPException(status_code=409, detail="An Auto-Scan is already running for this session.")
            raise HTTPException(
                status_code=409,
                detail=f"Motorized rig is already busy running an Auto-Scan for session '{other_sid}'. Stop it first.",
            )
    for other_sid, other_st in list(hub.auto_scans.items()):
        if isinstance(other_st, dict) and other_st.get("status") in ("running", "waiting_for_arm"):
            is_waiting = other_st.get("status") == "waiting_for_arm"
            if other_sid == session_id:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "A Manual Arm scan is paused waiting for the next ring on this session. "
                        "Start the next ring, finish, or stop it first."
                        if is_waiting
                        else "An Auto-Scan is already running for this session."
                    ),
                )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Motorized rig is busy with a turntable scan waiting for the next ring on session '{other_sid}'. "
                    "Finish or stop it first."
                    if is_waiting
                    else f"Motorized rig is already busy running an Auto-Scan for session '{other_sid}'. Stop it first."
                ),
            )

    manual_arm = _parse_strict_bool(payload, "manual_arm", False)
    auto_reconstruct = _parse_strict_bool(payload, "auto_reconstruct", True)
    skip_prescan_setup = _parse_strict_bool(payload, "skip_prescan_setup", False)
    dry_run = bool(payload.get("dry_run", False))
    norm_ap = _normalize_auto_pipeline(session_data_for_pass.get("auto_pipeline"))
    if "ai_prescan_setup" in payload and payload.get("ai_prescan_setup") is not None:
        ai_prescan_setup = _parse_strict_bool(payload, "ai_prescan_setup", False)
    else:
        ai_prescan_setup = bool(norm_ap.get("ai_prescan_setup", False))
    if ai_prescan_setup and not dry_run and not skip_prescan_setup:
        return await prescan_setup_routes.start_prescan_setup_then_scan(session_id, dict(payload))
    prescan_optics_plan = (
        dict(norm_ap["prescan_optics_plan"])
        if isinstance(norm_ap.get("prescan_optics_plan"), dict)
        else None
    )

    angles_raw = payload.get("elevation_angles")
    if manual_arm:
        elevation_angles = _validate_elevation_angles(angles_raw, max_deg=68.0) if angles_raw is not None else []
    else:
        if angles_raw is None:
            angles_raw = [20.0, 50.0]
        elevation_angles = _validate_elevation_angles(angles_raw, max_deg=85.0)

    def _parse_bounded_num(
        key: str,
        default: float,
        lo: float,
        hi: float,
        *,
        as_int: bool = False,
        reject_below: Optional[float] = None,
    ):
        raw = payload.get(key)
        if raw is None:
            return int(default) if as_int else float(default)
        if isinstance(raw, bool):
            raise HTTPException(status_code=400, detail=f"{key} must be a valid number")
        try:
            val = float(raw)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"{key} must be a valid number") from exc
        if not math.isfinite(val):
            raise HTTPException(status_code=400, detail=f"{key} must be finite")
        if reject_below is not None and val < reject_below:
            raise HTTPException(status_code=400, detail=f"{key} must be >= {reject_below}")
        clamped = max(lo, min(hi, val))
        return int(round(clamped)) if as_int else float(clamped)

    shots_per_ring = _parse_bounded_num("shots_per_ring", 18, 6, 36, as_int=True, reject_below=1.0)
    settle_ms = _parse_bounded_num("settle_ms", 200, 0, 3000, as_int=True, reject_below=0.0)
    upload_timeout_s = _parse_bounded_num("upload_timeout_s", 12.0, 0.2, 30.0, as_int=False, reject_below=0.05)
    raw_sweep_speed = payload.get("sweep_speed_deg_s")
    if raw_sweep_speed is not None:
        if isinstance(raw_sweep_speed, bool):
            raise HTTPException(status_code=400, detail="sweep_speed_deg_s must be a finite number between 5 and 90")
        try:
            speed_val = float(raw_sweep_speed)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="sweep_speed_deg_s must be a finite number between 5 and 90") from exc
        if not math.isfinite(speed_val) or not (5.0 <= speed_val <= 90.0):
            raise HTTPException(status_code=400, detail="sweep_speed_deg_s must be between 5 and 90 deg/s")
        sweep_speed_deg_s = round(speed_val, 2)
    else:
        sweep_speed_deg_s = 30.0

    raw_preset = str(payload.get("preset") or "").strip()
    preset_obj = get_recon_preset(raw_preset) if raw_preset else None
    recon_preset = preset_obj.id if preset_obj is not None else None

    raw_capture_mode = str(payload.get("capture_mode") or "stop_and_go").strip().lower()
    if raw_capture_mode not in ("stop_and_go", "continuous_sweep"):
        raise HTTPException(status_code=400, detail="capture_mode must be 'stop_and_go' or 'continuous_sweep'")

    raw_capture_profile = payload.get("capture_profile")
    if raw_capture_profile is None and bool(payload.get("photometric_4led", False)):
        capture_profile = "photometric_4led"
    elif (
        raw_capture_profile is None
        and isinstance(prescan_optics_plan, dict)
        and isinstance(prescan_optics_plan.get("capture_profile"), str)
        and prescan_optics_plan["capture_profile"] in _CAPTURE_PROFILES
    ):
        capture_profile = str(prescan_optics_plan["capture_profile"]).strip().lower()
    elif raw_capture_profile is None and preset_obj is not None and preset_obj.capture_profile:
        capture_profile = str(preset_obj.capture_profile).strip().lower()
    else:
        capture_profile = str(raw_capture_profile or "standard_rear_1x").strip().lower()
    if capture_profile not in _CAPTURE_PROFILES:
        raise HTTPException(
            status_code=400,
            detail=f"capture_profile must be one of {sorted(_CAPTURE_PROFILES)}",
        )

    default_fb_count = int(preset_obj.focus_bracket_count) if preset_obj is not None else 1
    raw_fb_count = payload.get("focus_bracket_count")
    raw_fb_positions = payload.get("focus_bracket_positions")
    if raw_fb_count is None and isinstance(prescan_optics_plan, dict) and int(prescan_optics_plan.get("focus_bracket_count") or 1) > 1:
        raw_fb_count = int(prescan_optics_plan["focus_bracket_count"])
        if raw_fb_positions is None and isinstance(prescan_optics_plan.get("focus_bracket_positions"), list) and prescan_optics_plan["focus_bracket_positions"]:
            raw_fb_positions = list(prescan_optics_plan["focus_bracket_positions"])
    focus_bracket_count = _normalize_focus_bracket_count(
        raw_fb_count,
        default=default_fb_count,
        strict=True,
    )
    has_explicit_fb_positions = raw_fb_positions is not None
    focus_bracket_positions = _normalize_focus_bracket_positions(
        raw_fb_positions,
        focus_bracket_count,
        strict=True,
    )
    zoom_hint = _capture_profile_zoom_hint(capture_profile)
    if (
        isinstance(prescan_optics_plan, dict)
        and isinstance(prescan_optics_plan.get("zoom_factor"), (int, float))
        and not isinstance(prescan_optics_plan.get("zoom_factor"), bool)
    ):
        zoom_factor = round(float(prescan_optics_plan["zoom_factor"]), 2)
    else:
        zoom_factor = zoom_hint if zoom_hint is not None else (
            round(float(preset_obj.zoom_factor), 2) if (preset_obj is not None and float(preset_obj.zoom_factor) > 0.0) else 1.0
        )

    prescan_scale_ref, calibration_scale_mm_per_unit = _normalize_prescan_scale_reference(
        payload.get("prescan_scale_reference"),
        payload.get("calibration_scale_mm_per_unit"),
        strict=True,
    )
    # Carry forward previously saved session pre-scan scale metadata when omitted from this start payload
    if prescan_scale_ref is None and calibration_scale_mm_per_unit is None:
        prescan_scale_ref, calibration_scale_mm_per_unit = _normalize_prescan_scale_reference(
            session_data_for_pass.get("prescan_scale_reference"),
            session_data_for_pass.get("calibration_scale_mm_per_unit"),
            strict=False,
        )
    elif payload.get("prescan_scale_reference") is not None or payload.get("calibration_scale_mm_per_unit") is not None:
        async with hub.session_lock(session_id):
            s_data = _load_session(session_id)
            if prescan_scale_ref is not None:
                s_data["prescan_scale_reference"] = dict(prescan_scale_ref)
            if calibration_scale_mm_per_unit is not None:
                s_data["calibration_scale_mm_per_unit"] = calibration_scale_mm_per_unit
            _save_session(session_id, s_data)

    surface_mode = str(payload.get("surface_mode") or "standard").strip().lower()
    if surface_mode not in _SURFACE_MODES:
        raise HTTPException(status_code=400, detail="surface_mode must be 'standard' or 'smooth_plastic'")

    if capture_profile == "photometric_4led":
        if not hub.rig.led_sequence_supported:
            raise HTTPException(
                status_code=400,
                detail="4-LED photometric stereo requires an ESP32 rig with led_sequence_supported=true.",
            )
        if not hub.rig.arm_homed:
            raise HTTPException(
                status_code=409,
                detail="Elevation arm must be homed (arm_homed=true) before starting a 4-LED photometric scan.",
            )
        host_res = get_host_resources()
        total_ram_mb = float(host_res.get("ram_total_mb") or 0.0)
        avail_ram_mb = float(host_res.get("ram_available_mb") or 0.0)
        if total_ram_mb > 0.0 and avail_ram_mb < _PHOTOMETRIC_MIN_FREE_RAM_MB:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"Insufficient free RAM ({avail_ram_mb / 1024.0:.2f} GB < 3.00 GB required) "
                    "to safely launch 4-LED photometric Auto-Scan on this host."
                ),
            )

    recon_detail = str(payload.get("detail") or "full")
    recon_max_polys = _normalize_poly_budget(
        payload.get("max_polys")
        if "max_polys" in payload
        else (session_data_for_pass.get("auto_pipeline") or {}).get("recon_max_polys")
    )
    recon_cpu_mode = _normalize_recon_cpu_mode(payload.get("cpu_mode"))
    raw_auto_torch = payload.get("auto_torch")
    default_auto_torch = bool(not dry_run and capture_profile == "standard_rear_1x")
    if raw_auto_torch is None and isinstance(prescan_optics_plan, dict) and isinstance(prescan_optics_plan.get("auto_torch"), bool):
        auto_torch = bool(
            prescan_optics_plan["auto_torch"]
            and not dry_run
            and capture_profile != "photometric_4led"
        )
    elif raw_auto_torch is None:
        auto_torch = default_auto_torch
    else:
        auto_torch = bool(
            _parse_strict_bool(payload, "auto_torch", default_auto_torch)
            and not dry_run
            and capture_profile != "photometric_4led"
        )
    auto_torch_below_deg = float(
        _parse_bounded_num("auto_torch_below_deg", 50.0, 0.0, 90.0, as_int=False, reject_below=0.0)
    )
    auto_focus_platter = _parse_strict_bool(payload, "auto_focus_platter", True)
    if (
        isinstance(prescan_optics_plan, dict)
        and prescan_optics_plan.get("focus_mode") == "manual"
        and isinstance(prescan_optics_plan.get("focus_position"), (int, float))
        and not isinstance(prescan_optics_plan.get("focus_position"), bool)
    ):
        auto_focus_platter = False

    if manual_arm:
        state = {
            "status": "running",
            "stop_requested": False,
            "can_resume": False,
            "manual_arm": True,
            "scan_pass": active_scan_pass,
            "capture_mode": "stop_and_go",
            "capture_profile": capture_profile,
            "zoom_factor": zoom_factor,
            "focus_bracket_count": focus_bracket_count,
            "focus_bracket_positions": list(focus_bracket_positions),
            "_explicit_focus_bracket_positions": has_explicit_fb_positions,
            "focus_stacked_photos": 0,
            "single_frame_fallback_photos": 0,
            "prescan_scale_reference": dict(prescan_scale_ref) if prescan_scale_ref is not None else None,
            "calibration_scale_mm_per_unit": calibration_scale_mm_per_unit,
            "prescan_optics_plan": dict(prescan_optics_plan) if prescan_optics_plan is not None else None,
            "surface_mode": surface_mode,
            "auto_focus_platter": auto_focus_platter,
            "led_mask": int(hub.rig.led_mask),
            "auto_reconstruct": auto_reconstruct,
            "dry_run": dry_run,
            "settle_ms": settle_ms,
            "upload_timeout_s": upload_timeout_s,
            "detail": recon_detail,
            "max_polys": recon_max_polys,
            "preset": recon_preset,
            "cpu_mode": recon_cpu_mode,
            "elevation_angles": elevation_angles,
            "shots_per_ring": shots_per_ring,
            "ring_index": 1,
            "total_rings": None,
            "ring_completed_shots": 0,
            "completed_shots": 0,
            "captured_photos": 0,
            "total_shots": shots_per_ring,
            "next_suggested_deg": None,
            "arm_deg": hub.rig.arm_deg,
            "turntable_deg": hub.rig.turntable_deg,
            "message": "Ring 1 · Spinning 360°",
        }
        await hub.hardware_lease.acquire(
            "auto_scan",
            session_id=session_id,
            label="Auto-Scan (Manual Arm)",
            allow_reentrant=False,
        )
        if not hub.hardware_lease.is_held_by("auto_scan", session_id=session_id):
            raise HTTPException(
                status_code=409,
                detail="Hardware lease was preempted by Emergency Stop before Auto-Scan started.",
            )
        if hub.active_autoscan_session() is not None:
            await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
            raise HTTPException(
                status_code=409,
                detail="An Auto-Scan is already active. Stop or finish it first.",
            )
        hub.rig._stop_requested = False
        hub.auto_scans[session_id] = state
        try:
            task = asyncio.create_task(_run_manual_arm_ring_loop(session_id))
            hub.auto_scan_tasks[session_id] = task
        except BaseException:
            hub.auto_scans.pop(session_id, None)
            await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
            raise
        return state

    effective_capture_mode = (
        "stop_and_go"
        if (capture_profile == "photometric_4led" or focus_bracket_count > 1)
        else raw_capture_mode
    )
    sweep_fallback_reason: Optional[str] = None
    if capture_profile == "photometric_4led" and raw_capture_mode == "continuous_sweep":
        sweep_fallback_reason = "4-LED photometric stereo requires stationary per-pose lighting — using stop-and-go."
    elif focus_bracket_count > 1 and raw_capture_mode == "continuous_sweep":
        sweep_fallback_reason = "Multi-plane focus bracketing requires stationary per-pose capture — using stop-and-go."
    elif effective_capture_mode == "continuous_sweep":
        devices = hub.connected_devices(session_id)
        rig_supports_sweep = bool(hub.rig.sweep_supported)
        ios_supports_sweep = dry_run or any(bool(d.get("supports_continuous_sweep")) for d in devices)
        if not rig_supports_sweep:
            effective_capture_mode = "stop_and_go"
            sweep_fallback_reason = "Rig firmware does not advertise sweep_supported=true — falling back to stop-and-go."
        elif not ios_supports_sweep:
            effective_capture_mode = "stop_and_go"
            sweep_fallback_reason = "Connected iPhone does not advertise continuous-sweep support — falling back to stop-and-go."

    shots_multiplier = len(_PHOTOMETRIC_LED_QUADRANTS) if capture_profile == "photometric_4led" else 1
    total_shots = len(elevation_angles) * shots_per_ring * shots_multiplier
    state = {
        "status": "running",
        "stop_requested": False,
        "can_resume": False,
        "manual_arm": False,
        "scan_pass": active_scan_pass,
        "capture_mode": effective_capture_mode,
        "requested_capture_mode": raw_capture_mode,
        "capture_profile": capture_profile,
        "zoom_factor": zoom_factor,
        "focus_bracket_count": focus_bracket_count,
        "focus_bracket_positions": list(focus_bracket_positions),
        "_explicit_focus_bracket_positions": has_explicit_fb_positions,
        "focus_stacked_photos": 0,
        "single_frame_fallback_photos": 0,
        "prescan_scale_reference": dict(prescan_scale_ref) if prescan_scale_ref is not None else None,
        "calibration_scale_mm_per_unit": calibration_scale_mm_per_unit,
        "prescan_optics_plan": dict(prescan_optics_plan) if prescan_optics_plan is not None else None,
        "surface_mode": surface_mode,
        "auto_torch": bool(auto_torch and effective_capture_mode != "continuous_sweep"),
        "auto_torch_below_deg": auto_torch_below_deg,
        "auto_focus_platter": auto_focus_platter,
        "torch_enabled": False,
        "led_mask": int(hub.rig.led_mask),
        "sweep_speed_deg_s": sweep_speed_deg_s,
        "sweep_fallback_reason": sweep_fallback_reason,
        "auto_reconstruct": auto_reconstruct,
        "dry_run": dry_run,
        "settle_ms": settle_ms,
        "upload_timeout_s": upload_timeout_s,
        "detail": recon_detail,
        "max_polys": recon_max_polys,
        "preset": recon_preset,
        "cpu_mode": recon_cpu_mode,
        "elevation_angles": elevation_angles,
        "shots_per_ring": shots_per_ring,
        "ring_index": 1,
        "total_rings": len(elevation_angles),
        "ring_completed_shots": 0,
        "completed_shots": 0,
        "captured_photos": 0,
        "total_shots": total_shots,
        "next_suggested_deg": None,
        "arm_deg": hub.rig.arm_deg,
        "turntable_deg": hub.rig.turntable_deg,
        "message": (
            sweep_fallback_reason
            if sweep_fallback_reason
            else (
                f"Starting 4-LED photometric scan ({len(elevation_angles)} rings × {shots_per_ring} stops × 4 LEDs)..."
                if capture_profile == "photometric_4led"
                else (
                    f"Starting continuous fast sweep ({len(elevation_angles)} rings @ {sweep_speed_deg_s:.0f}°/s)..."
                    if effective_capture_mode == "continuous_sweep"
                    else f"Starting automated 360° scan ({len(elevation_angles)} rings × {shots_per_ring} shots)..."
                )
            )
        ),
    }
    await hub.hardware_lease.acquire(
        "auto_scan",
        session_id=session_id,
        label="Auto-Scan",
        allow_reentrant=False,
    )
    if not hub.hardware_lease.is_held_by("auto_scan", session_id=session_id):
        raise HTTPException(
            status_code=409,
            detail="Hardware lease was preempted by Emergency Stop before Auto-Scan started.",
        )
    if hub.active_autoscan_session() is not None:
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise HTTPException(
            status_code=409,
            detail="An Auto-Scan is already active. Stop or finish it first.",
        )
    hub.rig._stop_requested = False
    hub.auto_scans[session_id] = state
    try:
        if effective_capture_mode == "continuous_sweep":
            task = asyncio.create_task(
                _run_continuous_sweep_loop(
                    session_id=session_id,
                    elevation_angles=elevation_angles,
                    shots_per_ring=shots_per_ring,
                    sweep_speed_deg_s=sweep_speed_deg_s,
                    settle_ms=settle_ms,
                    auto_reconstruct=auto_reconstruct,
                    recon_detail=recon_detail,
                    dry_run=dry_run,
                    auto_focus_platter=auto_focus_platter,
                )
            )
        else:
            task = asyncio.create_task(
                _run_auto_scan_loop(
                    session_id=session_id,
                    elevation_angles=elevation_angles,
                    shots_per_ring=shots_per_ring,
                    settle_ms=settle_ms,
                    upload_timeout_s=upload_timeout_s,
                    auto_reconstruct=auto_reconstruct,
                    recon_detail=recon_detail,
                    dry_run=dry_run,
                    capture_profile=capture_profile,
                    auto_torch=auto_torch,
                    auto_torch_below_deg=auto_torch_below_deg,
                    auto_focus_platter=auto_focus_platter,
                    focus_bracket_count=focus_bracket_count,
                    focus_bracket_positions=focus_bracket_positions if has_explicit_fb_positions else None,
                )
            )
        hub.auto_scan_tasks[session_id] = task
    except BaseException:
        hub.auto_scans.pop(session_id, None)
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise
    return state


@app.post("/api/sessions/{session_id}/auto-scan/next-ring")
async def next_auto_scan_ring(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Start the next 360° turntable ring for a paused Manual Arm scan."""
    payload = payload or {}
    auto_reconstruct_override: Optional[bool] = None
    if "auto_reconstruct" in payload and payload.get("auto_reconstruct") is not None:
        auto_reconstruct_override = _parse_strict_bool(payload, "auto_reconstruct", True)
    return await _start_manual_arm_ring(session_id, auto_reconstruct_override=auto_reconstruct_override)


@app.post("/api/sessions/{session_id}/auto-scan/finish")
async def finish_auto_scan(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Complete a paused Manual Arm scan and optionally launch 3D reconstruction (never homes arm)."""
    payload = payload or {}
    data = await asyncio.to_thread(_load_session, session_id)
    state = hub.auto_scans.get(session_id)
    if not isinstance(state, dict) or state.get("manual_arm") is not True or state.get("status") != "waiting_for_arm":
        raise HTTPException(
            status_code=409,
            detail="No Manual Arm scan is paused waiting for finish on this session.",
        )
    active_task = hub.auto_scan_tasks.get(session_id)
    if active_task and not active_task.done():
        raise HTTPException(
            status_code=409,
            detail="A ring is currently running on this session. Wait for it to pause or stop it first.",
        )

    if "auto_reconstruct" in payload and payload.get("auto_reconstruct") is not None:
        auto_recon = _parse_strict_bool(payload, "auto_reconstruct", bool(state.get("auto_reconstruct", True)))
        state["auto_reconstruct"] = auto_recon
    else:
        auto_recon = bool(state.get("auto_reconstruct", True))

    # Wait briefly if any upload waiters exist for this session so final uploads finish cleanly
    pending_waiters = [
        ev for (sid, _pid), (ev, _rec) in list(hub.upload_waiters.items())
        if sid == session_id and not ev.is_set()
    ]
    if pending_waiters:
        wait_timeout = min(1.5, float(state.get("upload_timeout_s") or 1.5))
        wait_tasks = [asyncio.create_task(ev.wait()) for ev in pending_waiters]
        try:
            await asyncio.wait(wait_tasks, timeout=wait_timeout)
        finally:
            for wt in wait_tasks:
                if not wt.done():
                    wt.cancel()
        data = await asyncio.to_thread(_load_session, session_id)

    rings = max(1, int(state.get("ring_index") or 1))
    ring_word = "ring" if rings == 1 else "rings"
    photos = int(state.get("captured_photos") or 0)
    state["status"] = "completed"
    state["stop_requested"] = False
    state["can_resume"] = False
    state.pop("resume_context", None)
    state["next_suggested_deg"] = None
    state["arm_deg"] = hub.rig.arm_deg
    state["turntable_deg"] = hub.rig.turntable_deg

    state_pass = 2 if state.get("scan_pass") == 2 else 1
    usable = [f for f in _frames_for_pass(data.get("frames", []), state_pass) if f.get("analysis", {}).get("verdict") != "reject"]
    will_build = auto_recon and len(usable) >= 6
    if state.get("dry_run") and photos == 0 and not auto_recon:
        state["message"] = (
            f"360° Manual-Arm Dry-Run Complete ({rings} {ring_word} · {state.get('completed_shots', 0)} positions)."
        )
    elif will_build:
        state["message"] = (
            f"Scan complete ({rings} {ring_word} · {photos} photos saved) — "
            "launching Apple Silicon GPU 3D reconstruction automatically!"
        )
    elif auto_recon:
        state["message"] = (
            f"360° Manual-Arm Scan Complete ({rings} {ring_word} · {photos} photos saved). "
            "Capture at least 6 usable photos to build a 3D model."
        )
    elif state.get("dry_run") and photos == 0:
        state["message"] = (
            f"360° Manual-Arm Dry-Run Complete ({rings} {ring_word} · {state.get('completed_shots', 0)} positions)."
        )
    else:
        state["message"] = f"360° Manual-Arm Scan Complete ({rings} {ring_word} · {photos} photos saved)."

    if isinstance(state.get("prescan_optics_plan"), dict):
        await _reset_prescan_optics_after_scan(session_id)
        state["torch_enabled"] = False
    try:
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
    except Exception:
        pass

    await hub.broadcast(
        session_id,
        {
            "type": "autoscan_update",
            "auto_scan": state,
            "rig": hub.rig.status_dict(),
        },
    )

    if will_build:
        recon_payload = _build_autoscan_recon_payload(
            state,
            recon_detail=state.get("detail") or "full",
            scan_pass=state_pass,
        )
        recon_job = await _maybe_auto_start_reconstruction(
            session_id,
            state,
            recon_payload,
            preloaded_data=data,
            push_fn=lambda: hub.broadcast(
                session_id,
                {"type": "autoscan_update", "auto_scan": state, "rig": hub.rig.status_dict()},
            ),
        )
        return {**state, "reconstruction": recon_job}

    return state


@app.post("/api/sessions/{session_id}/auto-scan/stop")
async def stop_auto_scan(session_id: str) -> Dict:
    await prescan_setup_routes.cancel_prescan_setup_if_active(session_id)
    state = hub.auto_scans.get(session_id)
    if state:
        state["stop_requested"] = True
        state["next_suggested_deg"] = None
        state["message"] = "Stopping Auto-Scan safely..."
    try:
        rig_st = await hub.emergency_stop_rig(attempts=3, session_id=session_id)
    except Exception as exc:
        err_txt = str(exc)
        if state:
            state["stop_failed"] = True
            state["stop_error"] = err_txt
            state["status"] = "stop_failed"
            state["error"] = f"STOP FAILED — CUT POWER IMMEDIATELY: {err_txt}"
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
        await hub.broadcast(session_id, {"type": "autoscan_update", "auto_scan": state, "rig": hub.rig.status_dict()})
        raise HTTPException(
            status_code=502,
            detail=f"STOP FAILED: CUT POWER TO RIG IMMEDIATELY ({err_txt})",
        ) from exc
    if state:
        state["stop_failed"] = False
        state["stop_error"] = None
        active_task = hub.auto_scan_tasks.get(session_id)
        no_live_task = active_task is None or active_task.done()
        if state.get("status") in ("stop_failed", "waiting_for_arm") or (
            state.get("status") == "running" and no_live_task
        ):
            state["status"] = "stopped"
            state["error"] = None
            state["message"] = (
                f"Auto-Scan stopped after {state.get('completed_shots', 0)} positions. Rig halted safely."
            )
            _attach_autoscan_resume_context(state)
        elif state.get("status") == "stopped" and "resume_context" not in state:
            _attach_autoscan_resume_context(state)
    await hub.broadcast(session_id, {"type": "autoscan_update", "auto_scan": state, "rig": rig_st})
    if state and state.get("status") == "stopped":
        _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
    try:
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
    except Exception:
        pass
    return state or {"status": "idle"}


@app.post("/api/sessions/{session_id}/auto-scan/resume")
async def resume_auto_scan(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Resume a stopped motorized or manual-arm Auto-Scan from its saved ring/shot position without wiping frames."""
    payload = payload or {}
    _load_session(session_id)

    # Enforce rig-wide lock (returns 409 if this or another session is running or waiting_for_arm)
    for other_sid, other_task in list(hub.auto_scan_tasks.items()):
        if other_task and not other_task.done():
            if other_sid == session_id:
                raise HTTPException(status_code=409, detail="An Auto-Scan is already running for this session.")
            raise HTTPException(
                status_code=409,
                detail=f"Motorized rig is already busy running an Auto-Scan for session '{other_sid}'. Stop it first.",
            )
    for other_sid, other_st in list(hub.auto_scans.items()):
        if isinstance(other_st, dict) and other_st.get("status") in ("running", "waiting_for_arm"):
            is_waiting = other_st.get("status") == "waiting_for_arm"
            if other_sid == session_id:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "A Manual Arm scan is paused waiting for the next ring on this session. "
                        "Start the next ring, finish, or stop it first."
                        if is_waiting
                        else "An Auto-Scan is already running for this session."
                    ),
                )
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Motorized rig is busy with a turntable scan waiting for the next ring on session '{other_sid}'. "
                    "Finish or stop it first."
                    if is_waiting
                    else f"Motorized rig is already busy running an Auto-Scan for session '{other_sid}'. Stop it first."
                ),
            )

    state = hub.auto_scans.get(session_id)
    if (
        not isinstance(state, dict)
        or state.get("status") != "stopped"
        or state.get("can_resume") is not True
        or not isinstance(state.get("resume_context"), dict)
    ):
        raise HTTPException(
            status_code=400,
            detail="No stopped Auto-Scan with resume context exists for this session.",
        )

    ctx = dict(state["resume_context"])
    manual_arm = bool(ctx.get("manual_arm", False))
    elevation_angles = [float(a) for a in (ctx.get("elevation_angles") or [])]
    shots_per_ring = max(1, int(ctx.get("shots_per_ring") or 18))
    capture_mode = str(ctx.get("capture_mode") or "stop_and_go")
    capture_profile = str(ctx.get("capture_profile") or "standard_rear_1x")
    shots_multiplier = len(_PHOTOMETRIC_LED_QUADRANTS) if capture_profile == "photometric_4led" else 1
    next_ring_idx = max(0, int(ctx.get("next_ring_idx") or 0))
    next_shot_idx = max(0, int(ctx.get("next_shot_idx") or 0))

    if not manual_arm:
        if not elevation_angles or next_ring_idx >= len(elevation_angles) or next_shot_idx >= shots_per_ring:
            raise HTTPException(
                status_code=400,
                detail="Stopped Auto-Scan has no remaining positions to resume.",
            )

    if not hub.rig.connected and payload.get("auto_connect_rig", True):
        try:
            st = await asyncio.wait_for(
                hub.rig.connect("http://orbitscan-rig.local", studio_callback_url=_rig_callback_url()),
                timeout=2.5,
            )
            await _broadcast_rig_updated(st)
        except Exception:
            pass
    if not hub.rig.connected:
        raise HTTPException(
            status_code=400,
            detail="ESP32 motorized rig is offline. Power on orbitscan-rig.local or tap Simulate Rig.",
        )

    # Preserve hardware safety interlocks before clearing _stop_requested or commanding any motion
    if not manual_arm and hub.rig.elev_mode == "stepper" and not hub.rig.arm_homed:
        raise HTTPException(
            status_code=409,
            detail="Elevation arm must be homed (arm_homed=true) before resuming a Full Auto scan.",
        )
    if capture_profile == "photometric_4led":
        if not hub.rig.led_sequence_supported:
            raise HTTPException(
                status_code=400,
                detail="4-LED photometric stereo requires an ESP32 rig with led_sequence_supported=true.",
            )
        if not hub.rig.arm_homed:
            raise HTTPException(
                status_code=409,
                detail="Elevation arm must be homed (arm_homed=true) before resuming a 4-LED photometric scan.",
            )
        host_res = get_host_resources()
        total_ram_mb = float(host_res.get("ram_total_mb") or 0.0)
        avail_ram_mb = float(host_res.get("ram_available_mb") or 0.0)
        if total_ram_mb > 0.0 and avail_ram_mb < _PHOTOMETRIC_MIN_FREE_RAM_MB:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"Insufficient free RAM ({avail_ram_mb / 1024.0:.2f} GB < 3.00 GB required) "
                    "to safely resume 4-LED photometric Auto-Scan on this host."
                ),
            )

    prev_state = copy.deepcopy(state)
    await hub.hardware_lease.acquire(
        "auto_scan",
        session_id=session_id,
        label="Auto-Scan",
        allow_reentrant=False,
    )
    if not hub.hardware_lease.is_held_by("auto_scan", session_id=session_id):
        raise HTTPException(
            status_code=409,
            detail="Hardware lease was preempted by Emergency Stop before Auto-Scan resumed.",
        )
    if (
        hub.auto_scans.get(session_id) is not state
        or state.get("status") != "stopped"
        or not isinstance(state.get("resume_context"), dict)
    ):
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise HTTPException(
            status_code=409,
            detail="Auto-Scan state changed before resume could start.",
        )
    try:
        hub.rig._stop_requested = False

        state["status"] = "running"
        state["stop_requested"] = False
        state["stop_failed"] = False
        state["stop_error"] = None
        state["error"] = None
        state["can_resume"] = False
        state["resumed"] = True
        state["next_suggested_deg"] = None
        state["arm_deg"] = hub.rig.arm_deg
        state["turntable_deg"] = hub.rig.turntable_deg
        state.pop("resume_context", None)

        settle_ms = int(ctx.get("settle_ms") if ctx.get("settle_ms") is not None else 200)
        upload_timeout_s = float(ctx.get("upload_timeout_s") or 12.0)
        auto_reconstruct = bool(ctx.get("auto_reconstruct", True))
        recon_detail = str(ctx.get("detail") or "full")
        dry_run = bool(ctx.get("dry_run", False))
        auto_torch = bool(ctx.get("auto_torch", False))
        auto_torch_below_deg = float(
            ctx.get("auto_torch_below_deg") if ctx.get("auto_torch_below_deg") is not None else 50.0
        )
        auto_focus_platter = bool(ctx.get("auto_focus_platter", True))
        sweep_speed_deg_s = float(ctx.get("sweep_speed_deg_s") or 30.0)
        focus_bracket_count = _normalize_focus_bracket_count(ctx.get("focus_bracket_count"), default=1, strict=False)
        focus_bracket_positions = _normalize_focus_bracket_positions(
            ctx.get("focus_bracket_positions") if ctx.get("focus_bracket_positions") else None,
            focus_bracket_count,
            strict=False,
        )
        zoom_hint = _capture_profile_zoom_hint(capture_profile)
        raw_ctx_zoom = ctx.get("zoom_factor")
        zoom_factor = (
            zoom_hint
            if zoom_hint is not None
            else (
                round(float(raw_ctx_zoom), 2)
                if isinstance(raw_ctx_zoom, (int, float)) and not isinstance(raw_ctx_zoom, bool) and math.isfinite(float(raw_ctx_zoom)) and float(raw_ctx_zoom) > 0.0
                else 1.0
            )
        )
        prescan_scale_ref, calibration_scale_mm_per_unit = _normalize_prescan_scale_reference(
            ctx.get("prescan_scale_reference"),
            ctx.get("calibration_scale_mm_per_unit"),
            strict=False,
        )

        state["elevation_angles"] = elevation_angles
        state["shots_per_ring"] = shots_per_ring
        state["settle_ms"] = settle_ms
        state["upload_timeout_s"] = upload_timeout_s
        state["auto_reconstruct"] = auto_reconstruct
        state["detail"] = recon_detail
        state["max_polys"] = _normalize_poly_budget(ctx.get("max_polys"))
        state["preset"] = ctx.get("preset")
        state["cpu_mode"] = ctx.get("cpu_mode")
        state["dry_run"] = dry_run
        state["manual_arm"] = manual_arm
        state["capture_mode"] = capture_mode
        state["capture_profile"] = capture_profile
        state["zoom_factor"] = zoom_factor
        state["focus_bracket_count"] = focus_bracket_count
        state["focus_bracket_positions"] = list(focus_bracket_positions)
        state["focus_stacked_photos"] = int(ctx.get("focus_stacked_photos") or 0)
        state["single_frame_fallback_photos"] = int(ctx.get("single_frame_fallback_photos") or 0)
        state["prescan_scale_reference"] = dict(prescan_scale_ref) if prescan_scale_ref is not None else None
        state["calibration_scale_mm_per_unit"] = calibration_scale_mm_per_unit
        state["surface_mode"] = str(ctx.get("surface_mode") or "standard")
        state["auto_torch"] = auto_torch
        state["auto_torch_below_deg"] = auto_torch_below_deg
        state["auto_focus_platter"] = auto_focus_platter
        state["sweep_speed_deg_s"] = sweep_speed_deg_s
        state["scan_pass"] = 2 if ctx.get("scan_pass") == 2 else 1
        state.setdefault("completed_shots", int(ctx.get("completed_shots") or 0))
        state.setdefault("captured_photos", int(ctx.get("captured_photos") or 0))

        if manual_arm:
            advance_ring = bool(ctx.get("advance_ring_on_resume", False))
            if advance_ring:
                next_ring_num = max(1, int(ctx.get("ring_index") or 1)) + 1
                state["ring_index"] = next_ring_num
                state["ring_completed_shots"] = 0
                state["total_shots"] = next_ring_num * shots_per_ring
                state["message"] = f"Resuming Manual Arm · Ring {next_ring_num} spinning 360°"
                task = asyncio.create_task(_run_manual_arm_ring_loop(session_id, start_shot_idx=0))
            else:
                cur_ring_num = max(1, int(ctx.get("ring_index") or 1))
                start_shot = max(0, min(shots_per_ring - 1, next_shot_idx))
                state["ring_index"] = cur_ring_num
                state["ring_completed_shots"] = start_shot
                state["total_shots"] = max(int(state.get("total_shots") or 0), cur_ring_num * shots_per_ring)
                state["message"] = f"Resuming Ring {cur_ring_num} from shot {start_shot + 1}/{shots_per_ring}..."
                task = asyncio.create_task(
                    _run_manual_arm_ring_loop(
                        session_id,
                        start_shot_idx=start_shot,
                        ring_start_deg=ctx.get("ring_start_deg"),
                        scan_sign=ctx.get("scan_sign"),
                    )
                )
        elif capture_mode == "continuous_sweep":
            state["ring_index"] = next_ring_idx + 1
            state["ring_completed_shots"] = 0
            state["message"] = f"Resuming Continuous Sweep at Ring {next_ring_idx + 1}/{len(elevation_angles)}..."
            task = asyncio.create_task(
                _run_continuous_sweep_loop(
                    session_id=session_id,
                    elevation_angles=elevation_angles,
                    shots_per_ring=shots_per_ring,
                    sweep_speed_deg_s=sweep_speed_deg_s,
                    settle_ms=settle_ms,
                    auto_reconstruct=auto_reconstruct,
                    recon_detail=recon_detail,
                    dry_run=dry_run,
                    auto_focus_platter=auto_focus_platter,
                    start_ring_idx=next_ring_idx,
                )
            )
        else:
            state["ring_index"] = next_ring_idx + 1
            state["ring_completed_shots"] = next_shot_idx * shots_multiplier
            state["message"] = (
                f"Resuming Auto-Scan at Ring {next_ring_idx + 1}/{len(elevation_angles)}, "
                f"shot {next_shot_idx + 1}/{shots_per_ring}..."
            )
            task = asyncio.create_task(
                _run_auto_scan_loop(
                    session_id=session_id,
                    elevation_angles=elevation_angles,
                    shots_per_ring=shots_per_ring,
                    settle_ms=settle_ms,
                    upload_timeout_s=upload_timeout_s,
                    auto_reconstruct=auto_reconstruct,
                    recon_detail=recon_detail,
                    dry_run=dry_run,
                    capture_profile=capture_profile,
                    auto_torch=auto_torch,
                    auto_torch_below_deg=auto_torch_below_deg,
                    auto_focus_platter=auto_focus_platter,
                    focus_bracket_count=focus_bracket_count,
                    focus_bracket_positions=focus_bracket_positions if focus_bracket_count > 1 else None,
                    start_ring_idx=next_ring_idx,
                    start_shot_idx=next_shot_idx,
                    scan_start_deg=ctx.get("scan_start_deg"),
                    scan_sign=ctx.get("scan_sign"),
                )
            )
        hub.auto_scan_tasks[session_id] = task
    except BaseException:
        hub.auto_scans[session_id] = prev_state
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise
    await hub.broadcast(
        session_id,
        {
            "type": "autoscan_update",
            "auto_scan": state,
            "rig": hub.rig.status_dict(),
        },
    )
    return state


@app.post("/api/sessions/{session_id}/auto-scan/discard")
async def discard_auto_scan(session_id: str) -> Dict:
    """Discard a stopped (or non-running) Auto-Scan by clearing captured frames and resetting scan state to idle."""
    _session_dir(session_id)
    active_task = hub.auto_scan_tasks.get(session_id)
    if active_task and not active_task.done():
        raise HTTPException(
            status_code=409,
            detail="Stop the running Auto-Scan before discarding captured frames.",
        )
    cur_scan = hub.auto_scans.get(session_id)
    if isinstance(cur_scan, dict) and cur_scan.get("status") == "running":
        raise HTTPException(
            status_code=409,
            detail="Stop the running Auto-Scan before discarding captured frames.",
        )
    if (hub.active_jobs.get(session_id) or {}).get("status") in ("queued", "running"):
        raise HTTPException(
            status_code=409,
            detail="Cancel the running 3D build before discarding captured frames.",
        )

    deleted_count, remaining_count, data = await _clear_session_frames_atomic(
        session_id,
        reset_scan_outputs=True,
    )
    idle_state: Dict[str, Any] = {"status": "idle", "can_resume": False}
    hub.auto_scans[session_id] = idle_state
    hub.auto_scan_tasks.pop(session_id, None)
    try:
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
    except Exception:
        pass

    await hub.broadcast(
        session_id,
        {
            "type": "autoscan_update",
            "auto_scan": idle_state,
            "rig": hub.rig.status_dict(),
        },
    )
    await hub.broadcast(session_id, {"type": "session_updated", "session": data})
    return {
        "ok": True,
        "session_id": session_id,
        "status": "idle",
        "can_resume": False,
        "deleted": deleted_count,
        "remaining": remaining_count,
        "auto_scan": idle_state,
    }


async def _wait_for_phone_reconnect(
    *,
    session_id: str,
    state: Dict,
    ring_num: int,
    target_angle: float,
    reconnect_grace_s: float,
    push: Any,
) -> bool:
    """Hold turntable in place waiting up to `reconnect_grace_s` for an iPhone to reconnect.

    Returns True if a phone reconnected, False if stop was requested, or raises RuntimeError on timeout.
    """
    _append_connection_log(
        "AUTOSCAN_RECONNECT_WAIT",
        session=session_id,
        ring=ring_num,
        angle=f"{target_angle:.1f}",
        grace_s=f"{reconnect_grace_s:.1f}",
        status="waiting",
    )
    state["message"] = "iPhone connection interrupted — pausing turntable while waiting to reconnect…"
    await push()
    deadline = time.monotonic() + max(0.0, float(reconnect_grace_s))
    last_push = time.monotonic()
    _push_rig_lcd("Phone Reconnect", f"Paused  Wait {max(0, int(round(reconnect_grace_s)))}s")
    while True:
        if state.get("stop_requested") or hub.rig._stop_requested:
            state["stop_requested"] = True
            _append_connection_log(
                "AUTOSCAN_RECONNECT_WAIT",
                session=session_id,
                ring=ring_num,
                angle=f"{target_angle:.1f}",
                status="stopped",
            )
            return False
        if len(hub.connected_devices(session_id)) > 0:
            _append_connection_log(
                "AUTOSCAN_RECONNECT_WAIT",
                session=session_id,
                ring=ring_num,
                angle=f"{target_angle:.1f}",
                status="reconnected",
            )
            return True
        now = time.monotonic()
        if now >= deadline:
            _append_connection_log(
                "AUTOSCAN_RECONNECT_WAIT",
                session=session_id,
                ring=ring_num,
                angle=f"{target_angle:.1f}",
                status="expired",
            )
            raise RuntimeError(
                f"iPhone disconnected mid-scan and did not reconnect within {int(round(reconnect_grace_s))}s"
            )
        if now - last_push >= 2.0:
            rem_s = max(0, int(round(deadline - now)))
            _push_rig_lcd("Phone Reconnect", f"Paused  Wait {rem_s}s")
            await push()
            last_push = now
        await asyncio.sleep(min(0.25, max(0.01, deadline - now)))


async def _reap_ready_uploads(
    *,
    session_id: str,
    state: Dict,
    pending_uploads: List[tuple[str, asyncio.Event, List[Dict]]],
) -> None:
    still_pending: List[tuple[str, asyncio.Event, List[Dict]]] = []
    for pair_id, ev, rec in pending_uploads:
        if ev.is_set():
            hub.upload_waiters.pop((session_id, pair_id), None)
            hub.shot_rig_poses.pop((session_id, pair_id), None)
            if rec:
                _record_autoscan_received_frames(state, rec)
        else:
            still_pending.append((pair_id, ev, rec))
    pending_uploads[:] = still_pending


async def _drain_pending_uploads(
    *,
    session_id: str,
    state: Dict,
    pending_uploads: List[tuple[str, asyncio.Event, List[Dict]]],
    upload_timeout_s: float,
    push: Any,
    keep_at_most: int = 0,
) -> None:
    await _reap_ready_uploads(session_id=session_id, state=state, pending_uploads=pending_uploads)
    while len(pending_uploads) > keep_at_most:
        if state.get("stop_requested") or hub.rig._stop_requested:
            break
        pair_id, ev, rec = pending_uploads.pop(0)
        try:
            await asyncio.wait_for(ev.wait(), timeout=upload_timeout_s)
            if rec:
                _record_autoscan_received_frames(state, rec)
        except asyncio.TimeoutError:
            _append_connection_log(
                "AUTOSCAN_UPLOAD_TIMEOUT",
                session=session_id,
                pair_id=pair_id,
                connected=len(hub.connected_devices(session_id)),
                pipelined=1,
            )
            state["message"] = f"Timed out waiting for pipelined upload {pair_id} — continuing..."
            await push()
        finally:
            hub.upload_waiters.pop((session_id, pair_id), None)
            hub.shot_rig_poses.pop((session_id, pair_id), None)
        await _reap_ready_uploads(session_id=session_id, state=state, pending_uploads=pending_uploads)


def _cleanup_pending_waiters(
    session_id: str,
    pending_uploads: List[tuple[str, asyncio.Event, List[Dict]]],
) -> None:
    for pair_id, _ev, _rec in pending_uploads:
        hub.upload_waiters.pop((session_id, pair_id), None)
        hub.shutter_waiters.pop((session_id, pair_id), None)
        hub.shot_rig_poses.pop((session_id, pair_id), None)
    pending_uploads.clear()


async def _trigger_and_capture_shot(
    *,
    session_id: str,
    state: Dict,
    ring_num: int,
    target_angle: float,
    upload_timeout_s: float,
    push: Any,
    dry_run: bool = False,
    reconnect_grace_s: float = 30.0,
    pending_uploads: Optional[List[tuple[str, asyncio.Event, List[Dict]]]] = None,
    max_in_flight: int = 3,
    led_mask: Optional[int] = None,
    ps_group_id: Optional[str] = None,
    lock_ae_wb: Optional[bool] = None,
    depth_source: Optional[str] = None,
    capture_profile: Optional[str] = None,
    zoom_factor: Optional[float] = None,
    focus_bracket_count: Optional[int] = None,
    focus_bracket_positions: Optional[List[float]] = None,
) -> None:
    """Trigger connected iPhone shutter & pipeline upload behind rotation (or wait for full upload if client omits shutter_captured)."""
    disconnect_retried = False
    blur_retried = False
    while True:
        if state.get("stop_requested") or hub.rig._stop_requested:
            state["stop_requested"] = True
            return

        if pending_uploads is not None:
            await _drain_pending_uploads(
                session_id=session_id,
                state=state,
                pending_uploads=pending_uploads,
                upload_timeout_s=upload_timeout_s,
                push=push,
                keep_at_most=max(0, max_in_flight - 1),
            )
            if state.get("stop_requested") or hub.rig._stop_requested:
                state["stop_requested"] = True
                return

        connected = hub.connected_devices(session_id)
        if len(connected) == 0:
            if dry_run:
                async with hub.session_lock(session_id):
                    data = _load_session(session_id)
                    data["pair_counter"] = int(data.get("pair_counter", 0)) + 1
                    _save_session(session_id, data)
                await asyncio.sleep(0.05)
                return
            reconnected = await _wait_for_phone_reconnect(
                session_id=session_id,
                state=state,
                ring_num=ring_num,
                target_angle=target_angle,
                reconnect_grace_s=reconnect_grace_s,
                push=push,
            )
            if not reconnected:
                return

        async with hub.session_lock(session_id):
            data = _load_session(session_id)
            data["pair_counter"] = int(data.get("pair_counter", 0)) + 1
            pair_id = f"auto_r{ring_num}_{data['pair_counter']:03d}"
            _save_session(session_id, data)

        upload_ev = asyncio.Event()
        shutter_ev = asyncio.Event()
        received: List[Dict] = []
        disconnect_seq_before = hub.phone_disconnect_seq.get(session_id, 0)
        hub.upload_waiters[(session_id, pair_id)] = (upload_ev, received)
        hub.shutter_waiters[(session_id, pair_id)] = shutter_ev
        if len(hub.shot_rig_poses) >= 256:
            oldest_key = next(iter(hub.shot_rig_poses))
            hub.shot_rig_poses.pop(oldest_key, None)
        shot_pose: Dict[str, Any] = {
            "turntable_deg": round(float(target_angle), 2),
            "arm_deg": round(float(hub.rig.arm_deg), 1),
            "from_autoscan": True,
            "manual_arm": bool(state.get("manual_arm", False)),
        }
        if led_mask is not None:
            shot_pose["led_mask"] = int(led_mask)
        if ps_group_id is not None:
            shot_pose["ps_group_id"] = str(ps_group_id)
        if depth_source is not None:
            shot_pose["depth_source"] = str(depth_source)
        if capture_profile is not None:
            shot_pose["sensor_mode"] = str(capture_profile)
        if zoom_factor is not None:
            shot_pose["zoom_factor"] = round(float(zoom_factor), 2)
        fb_count = _normalize_focus_bracket_count(focus_bracket_count, default=1, strict=False) if focus_bracket_count is not None else 1
        if fb_count > 1:
            shot_pose["focus_bracket_count"] = fb_count
        hub.shot_rig_poses[(session_id, pair_id)] = shot_pose
        keep_upload_waiter = False
        use_w3_capture_msg = (
            any(v is not None for v in (led_mask, ps_group_id, lock_ae_wb, depth_source, capture_profile, zoom_factor))
            or fb_count > 1
        )
        ws_capture_payload: Dict[str, Any] = {
            "type": "capture_photo" if use_w3_capture_msg else "fire_shutter",
            "pair_id": pair_id,
            "capture_mode": "focus_bracket" if fb_count > 1 else "single",
            "fire_at_server_ms": _now_ms() + 25,
            "server_now_ms": _now_ms(),
        }
        if use_w3_capture_msg:
            ws_capture_payload["led_mask"] = int(led_mask) if led_mask is not None else None
            ws_capture_payload["ps_group_id"] = str(ps_group_id) if ps_group_id is not None else None
            ws_capture_payload["lock_ae_wb"] = bool(lock_ae_wb) if lock_ae_wb is not None else None
            ws_capture_payload["depth_source"] = str(depth_source) if depth_source is not None else None
            if capture_profile is not None:
                ws_capture_payload["capture_profile"] = str(capture_profile)
            if zoom_factor is not None:
                ws_capture_payload["zoom_factor"] = round(float(zoom_factor), 2)
            if fb_count > 1:
                ws_capture_payload["focus_bracket_count"] = fb_count
                ws_capture_payload["focus_bracket_positions"] = list(
                    focus_bracket_positions or _compute_focus_bracket_positions(fb_count)
                )
                ws_capture_payload["upload_endpoint"] = f"/api/sessions/{session_id}/upload-focus-bracket"
        try:
            await hub.broadcast(
                session_id,
                ws_capture_payload,
                roles={"single", "studio"},
            )
            shutter_task = asyncio.create_task(shutter_ev.wait())
            upload_task = asyncio.create_task(upload_ev.wait())
            try:
                done, pending = await asyncio.wait(
                    [shutter_task, upload_task],
                    timeout=upload_timeout_s,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                for t in (shutter_task, upload_task):
                    if not t.done():
                        t.cancel()
                await asyncio.gather(shutter_task, upload_task, return_exceptions=True)

            if not done:
                phone_dropped = (
                    len(hub.connected_devices(session_id)) == 0
                    or hub.phone_disconnect_seq.get(session_id, 0) > disconnect_seq_before
                )
                _append_connection_log(
                    "AUTOSCAN_UPLOAD_TIMEOUT",
                    session=session_id,
                    ring=ring_num,
                    angle=f"{target_angle:.1f}",
                    pair_id=pair_id,
                    connected=len(hub.connected_devices(session_id)),
                    dropped=int(phone_dropped),
                )
                if not dry_run and not disconnect_retried and phone_dropped:
                    disconnect_retried = True
                    reconnected = await _wait_for_phone_reconnect(
                        session_id=session_id,
                        state=state,
                        ring_num=ring_num,
                        target_angle=target_angle,
                        reconnect_grace_s=reconnect_grace_s,
                        push=push,
                    )
                    if not reconnected:
                        return
                    continue
                state["message"] = f"Timed out waiting for iPhone upload at {target_angle:.0f}° — continuing..."
                return

            if shutter_ev.is_set() and not upload_ev.is_set() and pending_uploads is not None:
                # Exposure finished! Rotate turntable immediately while the 48MP upload runs in background.
                pending_uploads.append((pair_id, upload_ev, received))
                keep_upload_waiter = True
                return

            if not upload_ev.is_set():
                try:
                    await asyncio.wait_for(upload_ev.wait(), timeout=upload_timeout_s)
                except asyncio.TimeoutError:
                    state["message"] = f"Timed out waiting for iPhone upload at {target_angle:.0f}° — continuing..."
                    return

            if received:
                _record_autoscan_received_frames(state, received)
            # Auto-retry once if the frame came back blurry!
            if not blur_retried and received and all(r.get("analysis", {}).get("verdict") == "reject" for r in received):
                blur_retried = True
                state["message"] = f"Blur detected at {target_angle:.0f}° — waiting extra 350ms and retrying..."
                await push()
                await asyncio.sleep(0.35)
                continue
            return
        finally:
            hub.shutter_waiters.pop((session_id, pair_id), None)
            if not keep_upload_waiter:
                hub.upload_waiters.pop((session_id, pair_id), None)
                hub.shot_rig_poses.pop((session_id, pair_id), None)


async def _focus_phone_on_platter(
    session_id: str,
    state: Dict[str, Any],
    push: Callable[[], Awaitable[None]],
    *,
    timeout_s: float = 4.5,
    dry_run: bool = False,
) -> Optional[float]:
    """Focus & lock the connected iPhone on the platter/part before Ring 1 (preserving manual/point locks)."""
    if dry_run:
        return None
    single_metas = [
        m for m in hub.clients.get(session_id, {}).values()
        if isinstance(m, dict) and m.get("role") == "single"
    ]
    if not single_metas:
        return None

    for m in single_metas:
        if m.get("focus_locked") is True and str(m.get("focus_source") or "").lower() in ("manual", "point"):
            fpos = m.get("focus_position")
            if isinstance(fpos, (int, float)) and not isinstance(fpos, bool) and math.isfinite(float(fpos)):
                return round(float(fpos), 4)
            return None

    should_wait = any(m.get("focus_supported") is True for m in single_metas)
    ev: Optional[asyncio.Event] = None
    if should_wait:
        ev = asyncio.Event()
        hub.focus_waiters[session_id] = ev
        state["message"] = "Focusing iPhone on platter before Ring 1..."
        await push()

    try:
        await hub.broadcast(
            session_id,
            {"type": "set_focus", "focus_position": "platter"},
            roles={"single"},
        )
        if ev is not None:
            deadline = time.monotonic() + max(0.2, float(timeout_s))
            while not ev.is_set():
                if state.get("stop_requested") or hub.rig._stop_requested:
                    state["stop_requested"] = True
                    return None
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    break
                try:
                    await asyncio.wait_for(ev.wait(), timeout=min(0.05, rem))
                except asyncio.TimeoutError:
                    continue
    finally:
        if ev is not None and hub.focus_waiters.get(session_id) is ev:
            hub.focus_waiters.pop(session_id, None)

    locked_pos: Optional[float] = None
    for m in hub.clients.get(session_id, {}).values():
        if isinstance(m, dict) and m.get("role") == "single" and m.get("focus_locked") is True:
            fpos = m.get("focus_position")
            if isinstance(fpos, (int, float)) and not isinstance(fpos, bool) and math.isfinite(float(fpos)):
                locked_pos = round(float(fpos), 4)
                break
    if locked_pos is not None:
        state["focus_position"] = locked_pos
        state["message"] = f"Platter focus locked ({locked_pos:.2f}) · starting Ring 1..."
        await push()
    return locked_pos


async def _apply_prescan_optics_plan_to_phone(
    session_id: str,
    plan: Dict[str, Any],
    *,
    is_photometric: bool = False,
) -> Dict[str, Any]:
    """Apply locked continuous `prescan_optics_plan` to connected phone without snapping zoom."""
    applied: Dict[str, Any] = {"zoom_factor": None, "torch_on": False, "manual_focus": False}
    raw_zoom = plan.get("zoom_factor")
    if isinstance(raw_zoom, (int, float)) and not isinstance(raw_zoom, bool) and math.isfinite(float(raw_zoom)):
        exact_zoom = round(float(raw_zoom), 2)
        await hub.broadcast(session_id, {"type": "set_zoom", "zoom": exact_zoom}, roles={"single"})
        applied["zoom_factor"] = exact_zoom
    focus_mode = str(plan.get("focus_mode") or "auto").strip().lower()
    raw_fp = plan.get("focus_position")
    if (
        focus_mode == "manual"
        and isinstance(raw_fp, (int, float))
        and not isinstance(raw_fp, bool)
        and math.isfinite(float(raw_fp))
    ):
        await hub.broadcast(
            session_id,
            {"type": "set_focus", "focus_position": round(float(raw_fp), 4)},
            roles={"single"},
        )
        applied["manual_focus"] = True
    else:
        await hub.broadcast(
            session_id,
            {"type": "set_focus", "focus_position": "auto"},
            roles={"single"},
        )
    raw_ev = plan.get("ev_bias")
    ev_out = 0.0
    if isinstance(raw_ev, (int, float)) and not isinstance(raw_ev, bool) and math.isfinite(float(raw_ev)):
        ev_out = round(float(raw_ev), 3)
        await hub.broadcast(
            session_id,
            {"type": "set_exposure_bias", "ev_bias": ev_out},
            roles={"single"},
        )
    if not is_photometric:
        want_torch = bool(plan.get("torch") is True)
        await hub.broadcast(session_id, {"type": "set_torch", "enabled": want_torch}, roles={"single"})
        applied["torch_on"] = want_torch
    await hub.broadcast(
        session_id,
        {
            "type": "camera_optics_updated",
            "session_id": session_id,
            "zoom_factor": applied.get("zoom_factor"),
            "focus_mode": focus_mode,
            "focus_position": round(float(raw_fp), 4) if applied["manual_focus"] else "auto",
            "torch_enabled": bool(applied["torch_on"]),
            "ev_bias": ev_out,
            "source": "auto_scan",
        },
        roles={"studio"},
    )
    return applied


async def _reset_prescan_optics_after_scan(session_id: str) -> None:
    """Best-effort reset phone optics after an Auto-Scan that used `prescan_optics_plan`."""
    for msg in (
        {"type": "set_torch", "enabled": False},
        {"type": "set_zoom", "zoom": 1.0},
        {"type": "set_focus", "focus_position": "auto"},
        {"type": "set_exposure_bias", "ev_bias": 0.0},
    ):
        try:
            await hub.broadcast(session_id, msg, roles={"single"})
        except Exception as exc:
            logger.warning("Failed to reset optics (%s) in Auto-Scan finally for %s: %s", msg["type"], session_id, exc)
    try:
        await hub.broadcast(
            session_id,
            {
                "type": "camera_optics_updated",
                "session_id": session_id,
                "zoom_factor": 1.0,
                "focus_mode": "auto",
                "focus_position": "auto",
                "torch_enabled": False,
                "ev_bias": 0.0,
                "source": "auto_scan_reset",
            },
            roles={"studio"},
        )
    except Exception as exc:
        logger.debug("Failed to broadcast optics reset to studio for %s: %s", session_id, exc)


async def _run_manual_arm_ring_loop(
    session_id: str,
    *,
    start_shot_idx: int = 0,
    ring_start_deg: Optional[float] = None,
    scan_sign: Optional[float] = None,
) -> None:
    """Spin turntable 360° for one Manual Arm ring (NEVER homes or moves elevation arm)."""
    state = hub.auto_scans[session_id]
    shots_per_ring = int(state.get("shots_per_ring") or 18)
    settle_ms = int(state.get("settle_ms") if state.get("settle_ms") is not None else 200)
    upload_timeout_s = float(state.get("upload_timeout_s") or 12.0)
    dry_run = bool(state.get("dry_run", False))
    prescan_plan = state.get("prescan_optics_plan") if isinstance(state.get("prescan_optics_plan"), dict) else None
    auto_focus_platter = bool(state.get("auto_focus_platter", True)) and prescan_plan is None
    capture_profile = str(state.get("capture_profile") or "standard_rear_1x")
    zoom_hint = _capture_profile_zoom_hint(capture_profile)
    plan_zoom: Optional[float] = (
        round(float(prescan_plan["zoom_factor"]), 2)
        if (
            prescan_plan is not None
            and isinstance(prescan_plan.get("zoom_factor"), (int, float))
            and not isinstance(prescan_plan.get("zoom_factor"), bool)
        )
        else None
    )
    eff_zoom_factor = plan_zoom if plan_zoom is not None else zoom_hint
    prescan_optics_applied = False
    fb_count = _normalize_focus_bracket_count(state.get("focus_bracket_count"), default=1, strict=False)
    explicit_fb_positions = bool(state.get("_explicit_focus_bracket_positions"))
    fb_positions = _normalize_focus_bracket_positions(
        state.get("focus_bracket_positions") if state.get("focus_bracket_positions") else None,
        fb_count,
        strict=False,
    )
    ring_num = max(1, int(state.get("ring_index") or 1))
    guidance_angles = state.get("elevation_angles") or []
    pending_uploads: List[tuple[str, asyncio.Event, List[Dict]]] = []
    start_step = max(0, min(shots_per_ring, int(start_shot_idx)))

    async def push() -> None:
        state["arm_deg"] = hub.rig.arm_deg
        state["turntable_deg"] = hub.rig.turntable_deg
        await hub.broadcast(
            session_id,
            {
                "type": "autoscan_update",
                "auto_scan": state,
                "rig": hub.rig.status_dict(),
            },
        )

    try:
        if not dry_run and len(hub.connected_devices(session_id)) == 0 and int(state.get("captured_photos") or 0) == 0:
            state["status"] = "failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["next_suggested_deg"] = None
            state["error"] = "No photos were captured — connect an iPhone before starting Auto-Scan."
            state["message"] = "No photos were captured — connect an iPhone before starting Auto-Scan."
            await push()
            return

        step_deg = 360.0 / float(shots_per_ring)
        cur_ring_start_deg = float(ring_start_deg) if ring_start_deg is not None else float(hub.rig.turntable_deg)
        sign = float(scan_sign) if scan_sign in (-1.0, 1.0) else (-1.0 if (cur_ring_start_deg + 360.0 > 35500.0) else 1.0)
        state["_ring_start_deg"] = cur_ring_start_deg
        state["_scan_sign"] = sign

        if ring_num == 1 and start_step == 0 and (capture_profile != "standard_rear_1x" or fb_count > 1):
            await hub.broadcast(
                session_id,
                _build_set_capture_profile_msg(
                    capture_profile,
                    lock_ae_wb=False,
                    focus_bracket_count=fb_count,
                    focus_bracket_positions=fb_positions,
                    zoom_factor_override=plan_zoom,
                ),
                roles={"single", "studio"},
            )

        if not dry_run and prescan_plan is not None and start_step == 0:
            applied = await _apply_prescan_optics_plan_to_phone(session_id, prescan_plan, is_photometric=False)
            prescan_optics_applied = True
            if applied.get("zoom_factor") is not None:
                state["zoom_factor"] = applied["zoom_factor"]
            if applied.get("torch_on"):
                state["torch_enabled"] = True

        if ring_num == 1 and start_step == 0 and auto_focus_platter:
            locked_focus = await _focus_phone_on_platter(session_id, state, push, dry_run=dry_run)
            if locked_focus is not None and fb_count > 1 and not explicit_fb_positions:
                fb_positions = _compute_focus_bracket_positions(fb_count, center=locked_focus)
                state["focus_bracket_positions"] = list(fb_positions)
            if state["stop_requested"] or hub.rig._stop_requested:
                state["stop_requested"] = True
                state["status"] = "stopped"
                state["next_suggested_deg"] = None
                _attach_autoscan_resume_context(state)
                state["message"] = f"Auto-Scan stopped after {state['completed_shots']} positions. Rig halted in place."
                _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
                await push()
                return

        for step_idx in range(start_step, shots_per_ring):
            if state["stop_requested"] or hub.rig._stop_requested:
                state["stop_requested"] = True
                break
            target_angle = round(cur_ring_start_deg + sign * step_idx * step_deg, 2)
            state["message"] = f"Ring {ring_num} · Spinning 360°"
            await push()
            # CRITICAL SAFETY: NEVER pass arm_deg or call hub.rig.home() in manual-arm mode!
            await hub.rig.move(turntable_deg=target_angle)
            if settle_ms > 0:
                await asyncio.sleep(settle_ms / 1000.0)

            _push_rig_lcd(
                f"Ring {ring_num}   {int(state.get('ring_completed_shots') or 0)}/{shots_per_ring}",
                f"TT:{int(round(target_angle)) % 360}d   Manual",
            )
            manual_shot_kwargs: Dict[str, Any] = {}
            if capture_profile != "standard_rear_1x":
                manual_shot_kwargs["capture_profile"] = capture_profile
            if eff_zoom_factor is not None:
                manual_shot_kwargs["zoom_factor"] = eff_zoom_factor
            if fb_count > 1:
                manual_shot_kwargs["focus_bracket_count"] = fb_count
                manual_shot_kwargs["focus_bracket_positions"] = fb_positions
            await _trigger_and_capture_shot(
                session_id=session_id,
                state=state,
                ring_num=ring_num,
                target_angle=target_angle,
                upload_timeout_s=upload_timeout_s,
                push=push,
                dry_run=dry_run,
                reconnect_grace_s=float(state.get("reconnect_grace_s") or 30.0),
                pending_uploads=pending_uploads,
                **manual_shot_kwargs,
            )

            if state["stop_requested"] or hub.rig._stop_requested:
                state["stop_requested"] = True
                break
            state["ring_completed_shots"] = int(state.get("ring_completed_shots") or 0) + 1
            state["completed_shots"] = int(state.get("completed_shots") or 0) + 1
            await push()

        if state.get("stop_failed"):
            state["status"] = "stop_failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if state["stop_requested"] or hub.rig._stop_requested:
            state["status"] = "stopped"
            state["next_suggested_deg"] = None
            _attach_autoscan_resume_context(state)
            state["message"] = f"Auto-Scan stopped after {state['completed_shots']} positions. Rig halted in place."
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        # Complete the final step_deg move while the last shot uploads in parallel
        final_angle = round(cur_ring_start_deg + sign * 360.0, 2)
        await hub.rig.move(turntable_deg=final_angle)
        await _drain_pending_uploads(
            session_id=session_id,
            state=state,
            pending_uploads=pending_uploads,
            upload_timeout_s=upload_timeout_s,
            push=push,
        )

        if state.get("stop_failed"):
            state["status"] = "stop_failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if state["stop_requested"] or hub.rig._stop_requested:
            state["status"] = "stopped"
            state["next_suggested_deg"] = None
            _attach_autoscan_resume_context(state)
            state["message"] = f"Auto-Scan stopped after {state['completed_shots']} positions. Rig halted in place."
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if int(state.get("captured_photos") or 0) == 0 and not dry_run:
            state["status"] = "failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["next_suggested_deg"] = None
            state["error"] = "No photos were captured — connect an iPhone before starting Auto-Scan."
            state["message"] = "No photos were captured — connect an iPhone before starting Auto-Scan."
            await push()
            return

        next_deg = _manual_arm_next_suggested_deg(ring_num, guidance_angles)
        state["status"] = "waiting_for_arm"
        state["can_resume"] = False
        state.pop("resume_context", None)
        state["next_suggested_deg"] = next_deg
        state["message"] = _manual_arm_paused_message(ring_num, int(state.get("captured_photos") or 0), next_deg)
        _push_rig_lcd(
            f"Move Arm -> ~{int(round(next_deg))}d" if next_deg is not None else "Manual Ring Done",
            f"Tap Btn: Ring {ring_num + 1}",
        )
        await push()
    except asyncio.CancelledError:
        state["stop_requested"] = True
        state["status"] = "stopped"
        state["next_suggested_deg"] = None
        _attach_autoscan_resume_context(state)
        state["message"] = "Auto-Scan cancelled — halting rig safely."
        raise
    except Exception as exc:
        if state.get("stop_failed"):
            state["status"] = "stop_failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return
        if state.get("stop_requested") or hub.rig._stop_requested:
            state["status"] = "stopped"
            state["next_suggested_deg"] = None
            _attach_autoscan_resume_context(state)
            state["message"] = f"Auto-Scan stopped after {state.get('completed_shots', 0)} positions. Rig halted in place."
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return
        err_text = _format_autoscan_exc(exc)
        logger.exception("Manual-arm Auto-Scan failed for session %s: %s", session_id, err_text)
        state["status"] = "failed"
        state["can_resume"] = False
        state.pop("resume_context", None)
        state["next_suggested_deg"] = None
        state["error"] = err_text
        state["message"] = f"Auto-Scan error: {err_text}"
        try:
            await hub.emergency_stop_rig(attempts=3, session_id=session_id)
        except Exception as stop_exc:
            stop_text = _format_autoscan_exc(stop_exc)
            logger.exception("Emergency stop failed after manual-arm Auto-Scan error for %s: %s", session_id, stop_text)
            state["stop_failed"] = True
            state["stop_error"] = stop_text
            state["status"] = "stop_failed"
            state["error"] = f"STOP FAILED — CUT POWER IMMEDIATELY: {stop_text}"
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            await hub._broadcast_stop_failure(stop_text, session_id)
        _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
        await push()
    finally:
        _cleanup_pending_waiters(session_id, pending_uploads)
        if prescan_optics_applied and state.get("status") in ("stopped", "failed", "stop_failed", "completed"):
            await _reset_prescan_optics_after_scan(session_id)
            state["torch_enabled"] = False
        try:
            await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        except Exception:
            pass


async def _run_continuous_sweep_loop(
    session_id: str,
    elevation_angles: List[float],
    shots_per_ring: int,
    sweep_speed_deg_s: float,
    settle_ms: int,
    auto_reconstruct: bool,
    recon_detail: str,
    dry_run: bool = False,
    auto_focus_platter: bool = True,
    start_ring_idx: int = 0,
) -> None:
    """Continuous fast sweep orchestrator: 100 Hz UDP beacon + iOS WS burst + ESP32 POST /sweep."""
    state = hub.auto_scans[session_id]
    state["capture_mode"] = "continuous_sweep"
    state["sweep_speed_deg_s"] = sweep_speed_deg_s
    state.setdefault("ring_index", 1)
    state.setdefault("total_rings", len(elevation_angles))
    state.setdefault("shots_per_ring", shots_per_ring)
    first_ring_idx = max(0, int(start_ring_idx))
    state["_next_ring_idx"] = first_ring_idx
    state["_next_shot_idx"] = 0

    async def push() -> None:
        state["arm_deg"] = hub.rig.arm_deg
        state["turntable_deg"] = hub.rig.turntable_deg
        await hub.broadcast(
            session_id,
            {
                "type": "autoscan_update",
                "auto_scan": state,
                "rig": hub.rig.status_dict(),
            },
        )

    beacon = SweepBeaconListener(port=0)
    completed_cleanly = False
    ws_sweep_active = False
    current_sweep_id: Optional[str] = None

    try:
        if not dry_run and len(hub.connected_devices(session_id)) == 0 and int(state.get("captured_photos") or 0) == 0:
            state["status"] = "failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["error"] = "No photos were captured — connect an iPhone before starting Continuous Sweep."
            state["message"] = "Continuous Sweep failed: no iPhone connected."
            await push()
            completed_cleanly = True
            return

        if hub.rig.elev_mode == "stepper" and not hub.rig.arm_homed:
            state["message"] = "Homing planetary NEMA 17 elevation arm to 15° limit switch..."
            await push()
            await hub.rig.home()
            if not hub.rig.arm_homed:
                raise RigNotHomedError("Elevation stepper failed to confirm home position. Check 15° limit switch wiring.")
            await push()

        udp_port = await beacon.start()
        hub.sweep_beacons[session_id] = beacon
        state["udp_port"] = udp_port

        for ring_idx in range(first_ring_idx, len(elevation_angles)):
            arm_deg = elevation_angles[ring_idx]
            if state["stop_requested"] or hub.rig._stop_requested:
                state["stop_requested"] = True
                break

            state["_next_ring_idx"] = ring_idx
            state["ring_index"] = ring_idx + 1
            state["ring_completed_shots"] = 0
            state["message"] = f"Moving arm to {arm_deg:.0f}° for Continuous Sweep Ring {ring_idx + 1}/{len(elevation_angles)}..."
            await push()
            await hub.rig.move(arm_deg=arm_deg)
            if not dry_run and not hub.rig.is_simulated and settle_ms > 0 and (
                hub.has_live_imu(max_age_s=0.6) or _resolve_saved_settle_s(is_arm_move=True) is not None
            ):
                await _wait_for_arm_settle(
                    is_arm_move=True,
                    base_settle_s=max(0.15, settle_ms / 1000.0),
                    stop_check=lambda: bool(state.get("stop_requested")),
                )
            else:
                await asyncio.sleep(max(0.15, settle_ms / 1000.0))

            if state["stop_requested"] or hub.rig._stop_requested:
                state["stop_requested"] = True
                break

            if ring_idx == 0 and first_ring_idx == 0 and auto_focus_platter:
                await _focus_phone_on_platter(session_id, state, push, dry_run=dry_run)
                if state["stop_requested"] or hub.rig._stop_requested:
                    state["stop_requested"] = True
                    break

            current_sweep_id = f"sw_{session_id[:6]}_r{ring_idx + 1}_{uuid.uuid4().hex[:6]}"
            beacon.set_allowed_sweep_id(current_sweep_id)
            state["sweep_id"] = current_sweep_id
            state["message"] = f"Continuous Sweep Ring {ring_idx + 1}/{len(elevation_angles)} ({arm_deg:.0f}° @ {sweep_speed_deg_s:.0f}°/s)..."
            await push()

            await hub.broadcast(
                session_id,
                {
                    "type": "start_continuous_sweep",
                    "sweep_id": current_sweep_id,
                    "ring_index": ring_idx + 1,
                    "total_rings": len(elevation_angles),
                    "arm_deg": arm_deg,
                    "speed_deg_s": sweep_speed_deg_s,
                    "target_shots": shots_per_ring,
                },
                roles={"single", "studio"},
            )
            ws_sweep_active = True

            try:
                await hub.rig.start_sweep(
                    sweep_id=current_sweep_id,
                    target_deg=360.0,
                    speed_deg_s=sweep_speed_deg_s,
                    arm_deg=arm_deg,
                    udp_port=udp_port,
                    udp_host=hub.lan_ip,
                )
            finally:
                if ws_sweep_active:
                    ws_sweep_active = False
                    await hub.broadcast(
                        session_id,
                        {
                            "type": "stop_continuous_sweep",
                            "sweep_id": current_sweep_id,
                            "ring_index": ring_idx + 1,
                        },
                        roles={"single", "studio"},
                    )

            state["ring_completed_shots"] = shots_per_ring
            state["completed_shots"] = int(state.get("completed_shots") or 0) + shots_per_ring
            state["_last_completed_ring_idx"] = ring_idx
            state["_last_completed_shot_idx"] = shots_per_ring - 1
            state["_next_ring_idx"] = ring_idx + 1
            await push()
            if not (state["stop_requested"] or hub.rig._stop_requested):
                await asyncio.sleep(0.25)

        if state["stop_requested"] or hub.rig._stop_requested:
            state["status"] = "stopped"
            _attach_autoscan_resume_context(state)
            state["message"] = f"Continuous Sweep stopped after Ring {state['ring_index']}. Rig halted safely."
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if int(state.get("captured_photos") or 0) == 0 and not dry_run:
            state["status"] = "failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["error"] = "No photos were captured during Continuous Sweep."
            state["message"] = "Continuous Sweep failed: 0 photos received."
            await push()
            return

        await hub.rig.home()
        completed_cleanly = True
        state["status"] = "completed"
        state["can_resume"] = False
        state.pop("resume_context", None)
        state["message"] = (
            f"Continuous Fast Sweep Complete ({state.get('captured_photos', 0)} photos across {len(elevation_angles)} rings)!"
        )
        _push_rig_lcd("Sweep Complete!", f"{int(state.get('captured_photos') or 0)} photos saved", ttl_s=12.0)
        await push()

        if auto_reconstruct:
            data = _load_session(session_id)
            state_pass = 2 if state.get("scan_pass") == 2 else 1
            usable = [f for f in _frames_for_pass(data.get("frames", []), state_pass) if f.get("analysis", {}).get("verdict") != "reject"]
            if len(usable) >= 6:
                await _maybe_auto_start_reconstruction(
                    session_id,
                    state,
                    _build_autoscan_recon_payload(state, recon_detail=recon_detail, scan_pass=state_pass),
                    preloaded_data=data,
                    running_message="Continuous Sweep done — launching Apple Silicon GPU 3D reconstruction!",
                    push_fn=push,
                )
    except asyncio.CancelledError:
        state["stop_requested"] = True
        state["status"] = "stopped"
        _attach_autoscan_resume_context(state)
        state["message"] = "Continuous Sweep cancelled — halting rig safely."
        raise
    except Exception as exc:
        err_text = _format_autoscan_exc(exc)
        logger.exception("Continuous Sweep failed for session %s: %s", session_id, err_text)
        state["status"] = "failed"
        state["can_resume"] = False
        state.pop("resume_context", None)
        state["error"] = err_text
        state["message"] = f"Continuous Sweep error: {err_text}"
        _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
        await push()
    finally:
        if ws_sweep_active:
            try:
                await hub.broadcast(
                    session_id,
                    {
                        "type": "stop_continuous_sweep",
                        "sweep_id": current_sweep_id,
                    },
                    roles={"single", "studio"},
                )
            except Exception:
                pass
        if hub.sweep_beacons.get(session_id) is beacon:
            hub.sweep_beacons.pop(session_id, None)
        await beacon.stop()
        if not completed_cleanly:
            try:
                await hub.emergency_stop_rig(attempts=3, session_id=session_id)
            except Exception as stop_exc:
                stop_text = _format_autoscan_exc(stop_exc)
                logger.exception("Emergency stop failed after Continuous Sweep error for %s: %s", session_id, stop_text)
                state["stop_failed"] = True
                state["stop_error"] = stop_text
                state["status"] = "stop_failed"
                state["error"] = f"STOP FAILED — CUT POWER IMMEDIATELY: {stop_text}"
                state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
                try:
                    await hub._broadcast_stop_failure(stop_text, session_id)
                except Exception:
                    pass
        try:
            await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        except Exception:
            pass


async def _run_auto_scan_loop(
    session_id: str,
    elevation_angles: List[float],
    shots_per_ring: int,
    settle_ms: int,
    upload_timeout_s: float,
    auto_reconstruct: bool,
    recon_detail: str,
    dry_run: bool = False,
    capture_profile: str = "standard_rear_1x",
    auto_torch: bool = False,
    auto_torch_below_deg: float = 50.0,
    auto_focus_platter: bool = True,
    focus_bracket_count: Optional[int] = None,
    focus_bracket_positions: Optional[List[float]] = None,
    start_ring_idx: int = 0,
    start_shot_idx: int = 0,
    scan_start_deg: Optional[float] = None,
    scan_sign: Optional[float] = None,
) -> None:
    state = hub.auto_scans[session_id]
    state.setdefault("manual_arm", False)
    state.setdefault("auto_reconstruct", auto_reconstruct)
    state.setdefault("capture_profile", capture_profile)
    eff_fb_count = _normalize_focus_bracket_count(
        focus_bracket_count if focus_bracket_count is not None else state.get("focus_bracket_count"),
        default=1,
        strict=False,
    )
    has_explicit_fb_positions = bool(
        focus_bracket_positions is not None or state.get("_explicit_focus_bracket_positions")
    )
    eff_fb_positions = _normalize_focus_bracket_positions(
        focus_bracket_positions
        if focus_bracket_positions is not None
        else (state.get("focus_bracket_positions") if state.get("focus_bracket_positions") else None),
        eff_fb_count,
        strict=False,
    )
    prescan_plan = state.get("prescan_optics_plan") if isinstance(state.get("prescan_optics_plan"), dict) else None
    if prescan_plan is not None:
        auto_focus_platter = False
        if isinstance(prescan_plan.get("auto_torch"), bool):
            auto_torch = prescan_plan["auto_torch"]
    plan_zoom: Optional[float] = (
        round(float(prescan_plan["zoom_factor"]), 2)
        if (
            prescan_plan is not None
            and isinstance(prescan_plan.get("zoom_factor"), (int, float))
            and not isinstance(prescan_plan.get("zoom_factor"), bool)
        )
        else None
    )
    zoom_hint = _capture_profile_zoom_hint(capture_profile)
    eff_zoom_factor = plan_zoom if plan_zoom is not None else zoom_hint
    prescan_force_torch = bool(prescan_plan is not None and prescan_plan.get("torch") is True)
    prescan_optics_applied = False
    state["focus_bracket_count"] = eff_fb_count
    state["focus_bracket_positions"] = list(eff_fb_positions)
    state.setdefault("focus_stacked_photos", 0)
    state.setdefault("single_frame_fallback_photos", 0)
    if plan_zoom is not None:
        state["zoom_factor"] = plan_zoom
    elif zoom_hint is not None:
        state["zoom_factor"] = zoom_hint
    state.setdefault("ring_index", 1)
    state.setdefault("total_rings", len(elevation_angles))
    state.setdefault("ring_completed_shots", 0)
    state.setdefault("shots_per_ring", shots_per_ring)
    state.setdefault("next_suggested_deg", None)
    pending_uploads: List[tuple[str, asyncio.Event, List[Dict]]] = []
    is_photometric = capture_profile == "photometric_4led"
    completed_cleanly = False
    emergency_stopped = False
    torch_is_on = False
    torch_touched = False
    first_ring_idx = max(0, int(start_ring_idx))
    first_shot_idx = max(0, int(start_shot_idx))
    is_resuming = bool(first_ring_idx > 0 or first_shot_idx > 0 or scan_start_deg is not None)
    state["_next_ring_idx"] = first_ring_idx
    state["_next_shot_idx"] = first_shot_idx

    async def push() -> None:
        state["arm_deg"] = hub.rig.arm_deg
        state["turntable_deg"] = hub.rig.turntable_deg
        state["led_mask"] = int(hub.rig.led_mask)
        await hub.broadcast(session_id, {
            "type": "autoscan_update",
            "auto_scan": state,
            "rig": hub.rig.status_dict(),
        })

    try:
        if not dry_run and len(hub.connected_devices(session_id)) == 0 and int(state.get("captured_photos") or 0) == 0:
            state["status"] = "failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["error"] = "No photos were captured — connect an iPhone before starting Auto-Scan."
            state["message"] = (
                "Auto-Scan failed: no iPhone connected. "
                "Connect your iPhone scanner (or enable Motion Dry-Run for a test without photos)."
            )
            await push()
            completed_cleanly = True
            return

        step_deg = 360.0 / float(shots_per_ring)
        if hub.rig.elev_mode == "stepper" and not hub.rig.arm_homed:
            state["message"] = "Homing planetary NEMA 17 elevation arm to 15° limit switch..."
            await push()
            await hub.rig.home()
            if not hub.rig.arm_homed:
                raise RigNotHomedError("Elevation stepper failed to confirm home position. Check 15° limit switch wiring.")
            await push()

        if is_photometric or capture_profile != "standard_rear_1x" or eff_fb_count > 1:
            await hub.broadcast(
                session_id,
                _build_set_capture_profile_msg(
                    capture_profile,
                    lock_ae_wb=bool(is_photometric),
                    focus_bracket_count=eff_fb_count,
                    focus_bracket_positions=eff_fb_positions,
                    zoom_factor_override=plan_zoom,
                ),
                roles={"single", "studio"},
            )

        if not dry_run and prescan_plan is not None:
            applied = await _apply_prescan_optics_plan_to_phone(
                session_id,
                prescan_plan,
                is_photometric=is_photometric,
            )
            prescan_optics_applied = True
            if applied.get("zoom_factor") is not None:
                state["zoom_factor"] = applied["zoom_factor"]
            if applied.get("torch_on"):
                torch_is_on = True
                torch_touched = True
                state["torch_enabled"] = True

        cur_scan_start_deg = float(scan_start_deg) if scan_start_deg is not None else float(hub.rig.turntable_deg)
        total_sweep_deg = float(len(elevation_angles)) * 360.0
        sign = (
            float(scan_sign)
            if scan_sign in (-1.0, 1.0)
            else (-1.0 if (cur_scan_start_deg + total_sweep_deg + 20.0 > 35500.0) else 1.0)
        )
        # Forward backlash preload before Ring 1 Shot 0 on fresh runs so gears engage consistently from the first frame.
        if not is_resuming and not dry_run and hub.rig.connected and elevation_angles:
            cur_scan_start_deg = round(cur_scan_start_deg + sign * 15.0, 2)
            await hub.rig.move(turntable_deg=cur_scan_start_deg, arm_deg=elevation_angles[0])
            await asyncio.sleep(max(0.15, settle_ms / 1000.0))

        state["_scan_start_deg"] = cur_scan_start_deg
        state["_scan_sign"] = sign

        shots_multiplier = len(_PHOTOMETRIC_LED_QUADRANTS) if is_photometric else 1
        total_shots = len(elevation_angles) * shots_per_ring * shots_multiplier
        profile_depth_source: Optional[str] = None
        if capture_profile == "front_truedepth_ir":
            profile_depth_source = "truedepth"
        elif capture_profile == "two_pass_lidar_macro":
            profile_depth_source = "lidar"
        # photometric_4led and standard_rear_1x keep None so iOS reports "lidar" if depth was captured.

        for ring_idx in range(first_ring_idx, len(elevation_angles)):
            arm_deg = elevation_angles[ring_idx]
            if state["stop_requested"] or hub.rig._stop_requested:
                state["stop_requested"] = True
                break
            ring_start_deg = cur_scan_start_deg + sign * float(ring_idx) * 360.0
            ring_first_step = first_shot_idx if ring_idx == first_ring_idx else 0
            state["ring_index"] = ring_idx + 1
            state["ring_completed_shots"] = ring_first_step * shots_multiplier
            state["_next_ring_idx"] = ring_idx
            state["_next_shot_idx"] = ring_first_step
            state["message"] = f"Moving iPhone elevation arm to {arm_deg:.0f}° (Ring {ring_idx + 1}/{len(elevation_angles)})..."
            await push()
            await hub.rig.move(arm_deg=arm_deg)
            if not dry_run and not hub.rig.is_simulated and settle_ms > 0 and (
                hub.has_live_imu(max_age_s=0.6) or _resolve_saved_settle_s(is_arm_move=True) is not None
            ):
                await _wait_for_arm_settle(
                    is_arm_move=True,
                    base_settle_s=max(0.15, settle_ms / 1000.0),
                    stop_check=lambda: bool(state.get("stop_requested")),
                )
            else:
                await asyncio.sleep(max(0.15, settle_ms / 1000.0))

            want_torch = bool(
                not dry_run
                and not is_photometric
                and (
                    prescan_force_torch
                    or (auto_torch and float(arm_deg) < float(auto_torch_below_deg))
                )
            )
            if want_torch != torch_is_on:
                await hub.broadcast(
                    session_id,
                    {"type": "set_torch", "enabled": want_torch},
                    roles={"single"},
                )
                torch_is_on = want_torch
                torch_touched = True
                state["torch_enabled"] = torch_is_on
                if settle_ms > 0:
                    await asyncio.sleep(min(0.25, max(0.10, settle_ms / 1000.0)))

            if ring_idx == 0 and ring_first_step == 0 and auto_focus_platter:
                locked_focus = await _focus_phone_on_platter(session_id, state, push, dry_run=dry_run)
                if locked_focus is not None and eff_fb_count > 1 and not has_explicit_fb_positions:
                    eff_fb_positions = _compute_focus_bracket_positions(eff_fb_count, center=locked_focus)
                    state["focus_bracket_positions"] = list(eff_fb_positions)
                if state["stop_requested"] or hub.rig._stop_requested:
                    state["stop_requested"] = True
                    break

            for step_idx in range(ring_first_step, shots_per_ring):
                if state["stop_requested"] or hub.rig._stop_requested:
                    state["stop_requested"] = True
                    break
                state["_next_ring_idx"] = ring_idx
                state["_next_shot_idx"] = step_idx
                target_angle = round(ring_start_deg + sign * step_idx * step_deg, 2)
                display_angle = int(round(target_angle)) % 360
                state["message"] = f"Ring {ring_idx + 1}/{len(elevation_angles)} ({arm_deg:.0f}°) · Turntable {display_angle}°..."
                await push()
                await hub.rig.move(turntable_deg=target_angle)
                if settle_ms > 0:
                    if not dry_run and not hub.rig.is_simulated and (
                        hub.has_live_imu(max_age_s=0.6) or _resolve_saved_settle_s(is_arm_move=False) is not None
                    ):
                        await _wait_for_arm_settle(
                            is_arm_move=False,
                            base_settle_s=settle_ms / 1000.0,
                            stop_check=lambda: bool(state.get("stop_requested")),
                        )
                    else:
                        await asyncio.sleep(settle_ms / 1000.0)

                if is_photometric:
                    ps_group_id = f"ps_r{ring_idx + 1}_s{step_idx + 1}_{uuid.uuid4().hex[:6]}"
                    state["ps_group_id"] = ps_group_id
                    for q_idx, q_mask in enumerate(_PHOTOMETRIC_LED_QUADRANTS, start=1):
                        if state["stop_requested"] or hub.rig._stop_requested:
                            state["stop_requested"] = True
                            break
                        await hub.rig.set_leds(mask=q_mask)
                        if settle_ms > 0:
                            await asyncio.sleep(min(0.15, settle_ms / 1000.0))
                        state["led_mask"] = q_mask
                        state["message"] = (
                            f"Ring {ring_idx + 1}/{len(elevation_angles)} ({arm_deg:.0f}°) · "
                            f"{display_angle}° · LED Q{q_idx} (mask {q_mask})"
                        )
                        _push_rig_lcd(
                            f"4LED R{ring_idx + 1} Q{q_idx} {int(state.get('completed_shots') or 0)}/{total_shots}",
                            f"TT:{display_angle}d  Arm:{int(round(arm_deg))}d",
                        )
                        await push()
                        await _trigger_and_capture_shot(
                            session_id=session_id,
                            state=state,
                            ring_num=ring_idx + 1,
                            target_angle=target_angle,
                            upload_timeout_s=upload_timeout_s,
                            push=push,
                            dry_run=dry_run,
                            reconnect_grace_s=float(state.get("reconnect_grace_s") or 30.0),
                            pending_uploads=pending_uploads,
                            led_mask=q_mask,
                            ps_group_id=ps_group_id,
                            lock_ae_wb=True,
                            depth_source=profile_depth_source,
                            capture_profile="photometric_4led",
                        )
                        if state["stop_requested"] or hub.rig._stop_requested:
                            state["stop_requested"] = True
                            break
                        state["ring_completed_shots"] = int(state.get("ring_completed_shots") or 0) + 1
                        state["completed_shots"] += 1
                        await push()
                    await hub.rig.set_leds(mask=0)
                    state["led_mask"] = 0
                    if state["stop_requested"] or hub.rig._stop_requested:
                        state["stop_requested"] = True
                        break
                    state["_last_completed_ring_idx"] = ring_idx
                    state["_last_completed_shot_idx"] = step_idx
                    state["_next_ring_idx"] = ring_idx + 1 if (step_idx + 1 >= shots_per_ring) else ring_idx
                    state["_next_shot_idx"] = 0 if (step_idx + 1 >= shots_per_ring) else (step_idx + 1)
                else:
                    _push_rig_lcd(
                        f"Ring {ring_idx + 1}/{len(elevation_angles)}  {int(state.get('completed_shots') or 0)}/{total_shots}",
                        f"TT:{display_angle}d  Arm:{int(round(arm_deg))}d",
                    )
                    w3_shot_kwargs: Dict[str, Any] = {}
                    if capture_profile != "standard_rear_1x":
                        w3_shot_kwargs["capture_profile"] = capture_profile
                        w3_shot_kwargs["depth_source"] = profile_depth_source
                    if eff_zoom_factor is not None:
                        w3_shot_kwargs["zoom_factor"] = eff_zoom_factor
                    if eff_fb_count > 1:
                        w3_shot_kwargs["focus_bracket_count"] = eff_fb_count
                        w3_shot_kwargs["focus_bracket_positions"] = eff_fb_positions
                    await _trigger_and_capture_shot(
                        session_id=session_id,
                        state=state,
                        ring_num=ring_idx + 1,
                        target_angle=target_angle,
                        upload_timeout_s=upload_timeout_s,
                        push=push,
                        dry_run=dry_run,
                        reconnect_grace_s=float(state.get("reconnect_grace_s") or 30.0),
                        pending_uploads=pending_uploads,
                        **w3_shot_kwargs,
                    )

                    if state["stop_requested"] or hub.rig._stop_requested:
                        state["stop_requested"] = True
                        break
                    state["ring_completed_shots"] = int(state.get("ring_completed_shots") or 0) + 1
                    state["completed_shots"] += 1
                    state["_last_completed_ring_idx"] = ring_idx
                    state["_last_completed_shot_idx"] = step_idx
                    state["_next_ring_idx"] = ring_idx + 1 if (step_idx + 1 >= shots_per_ring) else ring_idx
                    state["_next_shot_idx"] = 0 if (step_idx + 1 >= shots_per_ring) else (step_idx + 1)
                    await push()

            await _drain_pending_uploads(
                session_id=session_id,
                state=state,
                pending_uploads=pending_uploads,
                upload_timeout_s=upload_timeout_s,
                push=push,
            )

        if state.get("stop_failed"):
            state["status"] = "stop_failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if state["stop_requested"] or hub.rig._stop_requested:
            state["status"] = "stopped"
            _attach_autoscan_resume_context(state)
            state["message"] = f"Auto-Scan stopped after {state['completed_shots']} positions. Rig halted in place."
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if int(state.get("captured_photos") or 0) == 0 and not dry_run:
            state["status"] = "failed"
            state["can_resume"] = False
            state.pop("resume_context", None)
            state["error"] = "No photos were captured — connect an iPhone before starting Auto-Scan."
            state["message"] = (
                f"Auto-Scan failed: 0 photos captured across {state['completed_shots']} positions. "
                "Connect your iPhone scanner (or enable Motion Dry-Run for a test without photos)."
            )
            await push()
            completed_cleanly = True
            return

        await hub.rig.home()
        completed_cleanly = True
        state["status"] = "completed"
        state["can_resume"] = False
        state.pop("resume_context", None)
        if dry_run and int(state.get("captured_photos") or 0) == 0:
            state["message"] = f"360° Motion Dry-Run Complete ({state['completed_shots']} positions across {len(elevation_angles)} rings)."
        else:
            state["message"] = (
                f"360° Multi-Angle Capture Complete ({state['captured_photos']} photos across "
                f"{state['completed_shots']} positions, {len(elevation_angles)} rings)!"
            )
        _push_rig_lcd("Scan Complete!", f"{int(state.get('captured_photos') or 0)} photos saved", ttl_s=12.0)
        await push()

        # Automatically kick off Apple Silicon GPU 3D reconstruction if enough sharp photos exist!
        if auto_reconstruct:
            data = _load_session(session_id)
            state_pass = 2 if state.get("scan_pass") == 2 else 1
            usable = [f for f in _frames_for_pass(data.get("frames", []), state_pass) if f.get("analysis", {}).get("verdict") != "reject"]
            if len(usable) >= 6:
                await _maybe_auto_start_reconstruction(
                    session_id,
                    state,
                    _build_autoscan_recon_payload(state, recon_detail=recon_detail, scan_pass=state_pass),
                    preloaded_data=data,
                    running_message="Capture done — launching Apple Silicon GPU 3D reconstruction automatically!",
                    push_fn=push,
                )
    except asyncio.CancelledError:
        state["stop_requested"] = True
        state["status"] = "stopped"
        _attach_autoscan_resume_context(state)
        state["message"] = "Auto-Scan cancelled — halting rig safely."
        raise
    except Exception as exc:
        err_text = _format_autoscan_exc(exc)
        logger.exception("Auto-Scan failed for session %s: %s", session_id, err_text)
        state["status"] = "failed"
        state["can_resume"] = False
        state.pop("resume_context", None)
        state["error"] = err_text
        state["message"] = f"Auto-Scan error: {err_text}"
        emergency_stopped = True
        try:
            await hub.emergency_stop_rig(attempts=3, session_id=session_id)
        except Exception as stop_exc:
            stop_text = _format_autoscan_exc(stop_exc)
            logger.exception("Emergency stop failed after Auto-Scan error for %s: %s", session_id, stop_text)
            state["stop_failed"] = True
            state["stop_error"] = stop_text
            state["status"] = "stop_failed"
            state["error"] = f"STOP FAILED — CUT POWER IMMEDIATELY: {stop_text}"
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            await hub._broadcast_stop_failure(stop_text, session_id)
        _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
        await push()
    finally:
        _cleanup_pending_waiters(session_id, pending_uploads)
        if is_photometric:
            try:
                await hub.rig.set_leds(mask=0)
            except Exception as led_exc:
                logger.warning("Failed to drive LEDs OFF in photometric_4led finally for %s: %s", session_id, led_exc)
            state["led_mask"] = 0
        if prescan_optics_applied:
            await _reset_prescan_optics_after_scan(session_id)
            state["torch_enabled"] = False
        elif torch_touched or torch_is_on:
            try:
                await hub.broadcast(
                    session_id,
                    {"type": "set_torch", "enabled": False},
                    roles={"single"},
                )
            except Exception as torch_exc:
                logger.warning("Failed to drive torch OFF in Auto-Scan finally for %s: %s", session_id, torch_exc)
            state["torch_enabled"] = False
        if not completed_cleanly and not emergency_stopped and not state.get("stop_failed"):
            try:
                await hub.emergency_stop_rig(attempts=3, session_id=session_id)
            except Exception as stop_exc:
                stop_text = _format_autoscan_exc(stop_exc)
                logger.exception("Emergency stop failed in Auto-Scan finally for %s: %s", session_id, stop_text)
                state["stop_failed"] = True
                state["stop_error"] = stop_text
                state["status"] = "stop_failed"
                state["error"] = f"STOP FAILED — CUT POWER IMMEDIATELY: {stop_text}"
                state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
                try:
                    await hub._broadcast_stop_failure(stop_text, session_id)
                except Exception:
                    pass
        try:
            await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        except Exception:
            pass


async def _remove_frame_silently(session_id: str, frame_id: str) -> None:
    """Remove a failed blurry cleanup retake so retries do not clutter the filmstrip."""
    sdir = _session_dir(session_id)
    files_to_unlink: List[Path] = []
    dirs_to_rmtree: List[Path] = []
    updated: Optional[Dict] = None
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        kept: List[Dict] = []
        found = False
        for f in data.get("frames") or []:
            if f.get("id") == frame_id:
                found = True
                fps, dps = _collect_frame_unlink_targets(sdir, f)
                files_to_unlink.extend(fps)
                dirs_to_rmtree.extend(dps)
            else:
                kept.append(f)
        if found:
            data["frames"] = kept
            data["coverage"] = compute_coverage_radar(kept)
            _save_session(session_id, data)
            updated = data
    if files_to_unlink or dirs_to_rmtree:
        await asyncio.to_thread(_unlink_paths_and_dirs, files_to_unlink, dirs_to_rmtree)
    if updated is not None:
        await hub.broadcast(session_id, {"type": "session_updated", "session": updated})


async def _capture_cleanup_target(
    *,
    session_id: str,
    state: Dict,
    target: Dict,
    ring_num: int,
    upload_timeout_s: float,
    max_retries: int,
    push: Any,
    dry_run: bool = False,
    reconnect_grace_s: float = 30.0,
) -> bool:
    """Recapture one blurry rig pose with full upload wait and automatic sharpness retries.

    Returns True when a sharp/usable photo was captured and saved, False otherwise.
    """
    arm_deg = float(target["arm_deg"])
    tt_mod = round(float(target["turntable_deg"]) % 360.0, 2)
    tt_disp = int(round(tt_mod)) % 360

    for attempt in range(max_retries + 1):
        if state.get("stop_requested") or hub.rig._stop_requested:
            state["stop_requested"] = True
            return False

        if dry_run:
            async with hub.session_lock(session_id):
                data = _load_session(session_id)
                data["pair_counter"] = int(data.get("pair_counter", 0)) + 1
                data["cleanup_targets"] = [
                    x for x in (data.get("cleanup_targets") or []) if x.get("id") != target.get("id")
                ]
                _save_session(session_id, data)
            state["cleanup_resolved"] = int(state.get("cleanup_resolved") or 0) + 1
            await asyncio.sleep(0.05)
            return True

        if len(hub.connected_devices(session_id)) == 0:
            reconnected = await _wait_for_phone_reconnect(
                session_id=session_id,
                state=state,
                ring_num=ring_num,
                target_angle=tt_mod,
                reconnect_grace_s=reconnect_grace_s,
                push=push,
            )
            if not reconnected:
                return False

        async with hub.session_lock(session_id):
            data = _load_session(session_id)
            data["pair_counter"] = int(data.get("pair_counter", 0)) + 1
            pair_id = f"cleanup_r{ring_num}_{data['pair_counter']:03d}"
            _save_session(session_id, data)

        upload_ev = asyncio.Event()
        received: List[Dict] = []
        disconnect_seq_before = hub.phone_disconnect_seq.get(session_id, 0)
        hub.upload_waiters[(session_id, pair_id)] = (upload_ev, received)
        if len(hub.shot_rig_poses) >= 256:
            oldest_key = next(iter(hub.shot_rig_poses))
            hub.shot_rig_poses.pop(oldest_key, None)
        hub.shot_rig_poses[(session_id, pair_id)] = {
            "turntable_deg": tt_mod,
            "arm_deg": round(arm_deg, 1),
            "from_autoscan": True,
            "from_cleanup": True,
        }
        try:
            await hub.broadcast(
                session_id,
                {
                    "type": "fire_shutter",
                    "pair_id": pair_id,
                    "capture_mode": "single",
                    "fire_at_server_ms": _now_ms() + 25,
                    "server_now_ms": _now_ms(),
                },
                roles={"single", "studio"},
            )
            try:
                await asyncio.wait_for(upload_ev.wait(), timeout=upload_timeout_s)
            except asyncio.TimeoutError:
                phone_dropped = (
                    len(hub.connected_devices(session_id)) == 0
                    or hub.phone_disconnect_seq.get(session_id, 0) > disconnect_seq_before
                )
                if phone_dropped:
                    reconnected = await _wait_for_phone_reconnect(
                        session_id=session_id,
                        state=state,
                        ring_num=ring_num,
                        target_angle=tt_mod,
                        reconnect_grace_s=reconnect_grace_s,
                        push=push,
                    )
                    if not reconnected:
                        return False
                    continue
                if attempt < max_retries:
                    state["message"] = (
                        f"Timed out at {tt_disp}° — retrying ({attempt + 1}/{max_retries})..."
                    )
                    await push()
                    await asyncio.sleep(0.35)
                    continue
                return False
        finally:
            hub.upload_waiters.pop((session_id, pair_id), None)
            hub.shot_rig_poses.pop((session_id, pair_id), None)

        if received and any((r.get("analysis") or {}).get("verdict") != "reject" for r in received):
            usable_count = sum(1 for r in received if (r.get("analysis") or {}).get("verdict") != "reject")
            async with hub.session_lock(session_id):
                data = _load_session(session_id)
                data["cleanup_targets"] = [
                    x for x in (data.get("cleanup_targets") or []) if x.get("id") != target.get("id")
                ]
                _save_session(session_id, data)
            state["captured_photos"] = int(state.get("captured_photos") or 0) + usable_count
            state["cleanup_resolved"] = int(state.get("cleanup_resolved") or 0) + 1
            await hub.broadcast(session_id, {"type": "session_updated", "session": data})
            return True

        # Retake came back blurry — remove failed retake frame so the filmstrip stays clean
        for r in received:
            rid = str(r.get("id") or "").strip()
            if rid:
                await _remove_frame_silently(session_id, rid)

        if attempt < max_retries:
            state["message"] = (
                f"Still blurry at {tt_disp}° — settling 600ms and retrying ({attempt + 1}/{max_retries})..."
            )
            await push()
            await asyncio.sleep(0.60)
            continue

    # All attempts exhausted: bump attempts counter and leave target queued
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        for item in data.get("cleanup_targets") or []:
            if item.get("id") == target.get("id"):
                item["attempts"] = int(item.get("attempts") or 0) + 1
                break
        _save_session(session_id, data)
    return False


async def _run_cleanup_scan_loop(
    *,
    session_id: str,
    targets: List[Dict],
    manual_arm: bool,
    settle_ms: int,
    max_retries: int,
    upload_timeout_s: float,
    auto_reconstruct: bool,
    recon_detail: str,
    dry_run: bool = False,
) -> None:
    """Drive the rig only to queued blurry positions, sweeping smoothly forward per elevation."""
    state = hub.auto_scans[session_id]

    async def push() -> None:
        state["arm_deg"] = hub.rig.arm_deg
        state["turntable_deg"] = hub.rig.turntable_deg
        await hub.broadcast(session_id, {
            "type": "autoscan_update",
            "auto_scan": state,
            "rig": hub.rig.status_dict(),
        })

    try:
        if not dry_run and len(hub.connected_devices(session_id)) == 0:
            state["status"] = "failed"
            state["error"] = "No iPhone connected — connect your iPhone before starting a Clean-Up Scan."
            state["message"] = "No iPhone connected — connect your iPhone before starting a Clean-Up Scan."
            await push()
            return

        if not manual_arm and hub.rig.elev_mode == "stepper" and not hub.rig.arm_homed:
            state["message"] = "Homing planetary NEMA 17 elevation arm to 15° limit switch..."
            await push()
            await hub.rig.home()
            if not hub.rig.arm_homed:
                raise RigNotHomedError("Elevation stepper failed to confirm home position. Check 15° limit switch wiring.")
            await push()

        groups: Dict[float, List[Dict]] = {}
        for tgt in targets:
            arm_key = round(float(tgt["arm_deg"]), 1)
            groups.setdefault(arm_key, []).append(tgt)
        sorted_arms = sorted(groups.keys())
        if manual_arm and sorted_arms:
            sorted_arms = sorted_arms[:1]

        selected_total = sum(len(groups[a]) for a in sorted_arms)
        state["total_shots"] = selected_total
        state["completed_shots"] = 0
        shot_idx = 0

        for grp_idx, arm_deg in enumerate(sorted_arms):
            if state.get("stop_requested") or hub.rig._stop_requested:
                state["stop_requested"] = True
                break
            ring_num = int(groups[arm_deg][0].get("ring_index") or (grp_idx + 1))
            state["ring_index"] = ring_num
            if not manual_arm:
                state["message"] = (
                    f"Clean-Up: moving arm to {arm_deg:.0f}° "
                    f"({len(groups[arm_deg])} spot{'s' if len(groups[arm_deg]) != 1 else ''})..."
                )
                await push()
                await hub.rig.move(arm_deg=arm_deg)
                await asyncio.sleep(max(0.35, settle_ms / 1000.0))

            cur_tt = float(hub.rig.turntable_deg)
            ordered = sorted(
                groups[arm_deg],
                key=lambda item: (float(item["turntable_deg"]) - cur_tt) % 360.0,
            )
            for tgt in ordered:
                if state.get("stop_requested") or hub.rig._stop_requested:
                    state["stop_requested"] = True
                    break
                cur_now = float(hub.rig.turntable_deg)
                delta = (float(tgt["turntable_deg"]) - cur_now) % 360.0
                if cur_now + delta > 35500.0:
                    delta -= 360.0
                target_abs = round(cur_now + delta, 2)
                tt_disp = int(round(float(tgt["turntable_deg"]))) % 360

                state["message"] = (
                    f"Clean-Up {shot_idx + 1}/{selected_total} · Arm {arm_deg:.0f}° · Turntable {tt_disp}°..."
                )
                await push()
                await hub.rig.move(turntable_deg=target_abs)
                if settle_ms > 0:
                    await asyncio.sleep(settle_ms / 1000.0)

                _push_rig_lcd(
                    f"CleanUp {shot_idx + 1}/{selected_total}",
                    f"TT:{tt_disp}d Arm:{int(round(arm_deg))}d",
                )
                await _capture_cleanup_target(
                    session_id=session_id,
                    state=state,
                    target=tgt,
                    ring_num=ring_num,
                    upload_timeout_s=upload_timeout_s,
                    max_retries=max_retries,
                    push=push,
                    dry_run=dry_run,
                    reconnect_grace_s=float(state.get("reconnect_grace_s") or 30.0),
                )
                if state.get("stop_requested") or hub.rig._stop_requested:
                    state["stop_requested"] = True
                    break
                shot_idx += 1
                state["completed_shots"] = shot_idx
                await push()

        if state.get("stop_failed"):
            state["status"] = "stop_failed"
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if state.get("stop_requested") or hub.rig._stop_requested:
            state["status"] = "stopped"
            state["message"] = f"Clean-Up Scan stopped after {state['completed_shots']}/{selected_total} spots."
            _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
            await push()
            return

        if not manual_arm:
            await hub.rig.home()

        data = _load_session(session_id)
        rem_targets = list(data.get("cleanup_targets") or [])
        resolved = int(state.get("cleanup_resolved") or 0)
        state["cleanup_remaining"] = len(rem_targets)
        state["status"] = "completed"
        if manual_arm and rem_targets:
            next_arm = sorted({round(float(t["arm_deg"]), 1) for t in rem_targets})[0]
            state["message"] = (
                f"Clean-up ring done ({resolved}/{selected_total} sharp). "
                f"Move arm to ~{int(round(next_arm))}° and tap Run Clean-Up Scan for the remaining {len(rem_targets)} spot(s)."
            )
        elif rem_targets:
            state["message"] = (
                f"Clean-Up Scan complete ({resolved}/{selected_total} sharp). "
                f"{len(rem_targets)} spot(s) still blurry — tap Run Clean-Up Scan to try again."
            )
        else:
            state["message"] = f"Clean-Up Scan complete! Recaptured {resolved}/{selected_total} sharp photo(s)."
        _push_rig_lcd("Clean-Up Done!", f"{resolved}/{selected_total} sharp", ttl_s=10.0)
        await push()
        await hub.broadcast(session_id, {"type": "session_updated", "session": data})

        if auto_reconstruct and not rem_targets:
            usable = [f for f in data.get("frames", []) if (f.get("analysis") or {}).get("verdict") != "reject"]
            if len(usable) >= 6:
                await _maybe_auto_start_reconstruction(
                    session_id,
                    state,
                    _build_autoscan_recon_payload(state, recon_detail=recon_detail),
                    preloaded_data=data,
                    running_message="Clean-Up complete — launching Apple Silicon GPU 3D reconstruction automatically!",
                    push_fn=push,
                )
    except Exception as exc:
        err_text = _format_autoscan_exc(exc)
        logger.exception("Clean-Up Scan failed for session %s: %s", session_id, err_text)
        state["status"] = "failed"
        state["error"] = err_text
        state["message"] = f"Clean-Up Scan error: {err_text}"
        try:
            await hub.emergency_stop_rig(attempts=3, session_id=session_id)
        except Exception as stop_exc:
            stop_text = _format_autoscan_exc(stop_exc)
            logger.exception("Emergency stop failed after Clean-Up Scan error for %s: %s", session_id, stop_text)
            state["stop_failed"] = True
            state["stop_error"] = stop_text
            state["status"] = "stop_failed"
            state["error"] = f"STOP FAILED — CUT POWER IMMEDIATELY: {stop_text}"
            state["message"] = "STOP FAILED: CUT POWER TO RIG IMMEDIATELY!"
            await hub._broadcast_stop_failure(stop_text, session_id)
        _push_rig_lcd("*** STOPPED! ***", "Motors Halted", ttl_s=8.0)
        await push()
    finally:
        try:
            await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        except Exception:
            pass


@app.post("/api/sessions/{session_id}/auto-scan/cleanup")
async def start_cleanup_scan(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    """Re-visit queued blurry rig poses to capture sharper replacement frames."""
    payload = payload or {}
    data = _load_session(session_id)
    all_targets = list(data.get("cleanup_targets") or [])
    if not all_targets:
        raise HTTPException(
            status_code=400,
            detail="No blurry positions are queued for Clean-Up Scan on this session.",
        )

    if not hub.rig.connected and payload.get("auto_connect_rig", True):
        try:
            st = await asyncio.wait_for(
                hub.rig.connect("http://orbitscan-rig.local", studio_callback_url=_rig_callback_url()),
                timeout=2.5,
            )
            await _broadcast_rig_updated(st)
        except Exception:
            pass
    if not hub.rig.connected:
        raise HTTPException(
            status_code=400,
            detail="ESP32 motorized rig is offline. Power on orbitscan-rig.local or tap Simulate Rig.",
        )

    for other_sid, other_task in list(hub.auto_scan_tasks.items()):
        if other_task and not other_task.done():
            raise HTTPException(
                status_code=409,
                detail=(
                    "An Auto-Scan is already running for this session."
                    if other_sid == session_id
                    else f"Motorized rig is already busy running an Auto-Scan for session '{other_sid}'. Stop it first."
                ),
            )
    for other_sid, other_st in list(hub.auto_scans.items()):
        if isinstance(other_st, dict) and other_st.get("status") in ("running", "waiting_for_arm"):
            raise HTTPException(
                status_code=409,
                detail=(
                    "An Auto-Scan is already active on this session. Stop or finish it first."
                    if other_sid == session_id
                    else f"Motorized rig is busy with session '{other_sid}'. Finish or stop it first."
                ),
            )

    manual_arm = _parse_strict_bool(payload, "manual_arm", False)
    auto_reconstruct = _parse_strict_bool(payload, "auto_reconstruct", False)
    dry_run = bool(payload.get("dry_run", False))
    raw_preset = str(payload.get("preset") or "").strip()
    recon_preset = raw_preset if (raw_preset and get_recon_preset(raw_preset) is not None) else None
    recon_detail = str(payload.get("detail") or "full")
    recon_max_polys = _normalize_poly_budget(
        payload.get("max_polys")
        if "max_polys" in payload
        else (data.get("auto_pipeline") or {}).get("recon_max_polys")
    )
    recon_cpu_mode = _normalize_recon_cpu_mode(payload.get("cpu_mode"))

    def _bounded(key: str, default: float, lo: float, hi: float, *, as_int: bool = False):
        raw = payload.get(key)
        if raw is None:
            return int(default) if as_int else float(default)
        if isinstance(raw, bool):
            raise HTTPException(status_code=400, detail=f"{key} must be a valid number")
        try:
            val = float(raw)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"{key} must be a valid number") from exc
        if not math.isfinite(val):
            raise HTTPException(status_code=400, detail=f"{key} must be finite")
        clamped = max(lo, min(hi, val))
        return int(round(clamped)) if as_int else float(clamped)

    settle_ms = _bounded("settle_ms", 500, 0, 3000, as_int=True)
    max_retries = _bounded("max_retries", 2, 0, 4, as_int=True)
    upload_timeout_s = _bounded("upload_timeout_s", 12.0, 0.2, 30.0, as_int=False)

    if manual_arm:
        first_arm = min(round(float(t["arm_deg"]), 1) for t in all_targets)
        selected_count = sum(1 for t in all_targets if round(float(t["arm_deg"]), 1) == first_arm)
    else:
        selected_count = len(all_targets)

    state = {
        "status": "running",
        "stop_requested": False,
        "is_cleanup": True,
        "manual_arm": manual_arm,
        "auto_reconstruct": auto_reconstruct,
        "dry_run": dry_run,
        "settle_ms": settle_ms,
        "max_retries": max_retries,
        "upload_timeout_s": upload_timeout_s,
        "detail": recon_detail,
        "max_polys": recon_max_polys,
        "preset": recon_preset,
        "cpu_mode": recon_cpu_mode,
        "ring_index": 1,
        "total_rings": len({round(float(t["arm_deg"]), 1) for t in all_targets}),
        "completed_shots": 0,
        "captured_photos": 0,
        "cleanup_resolved": 0,
        "cleanup_remaining": len(all_targets),
        "total_shots": selected_count,
        "next_suggested_deg": None,
        "arm_deg": hub.rig.arm_deg,
        "turntable_deg": hub.rig.turntable_deg,
        "message": f"Starting Clean-Up Scan ({selected_count} blurry spot{'s' if selected_count != 1 else ''})...",
    }
    await hub.hardware_lease.acquire(
        "auto_scan",
        session_id=session_id,
        label="Clean-Up Scan",
        allow_reentrant=False,
    )
    if not hub.hardware_lease.is_held_by("auto_scan", session_id=session_id):
        raise HTTPException(
            status_code=409,
            detail="Hardware lease was preempted by Emergency Stop before Clean-Up Scan started.",
        )
    if hub.active_autoscan_session() is not None:
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise HTTPException(
            status_code=409,
            detail="An Auto-Scan is already active. Stop or finish it first.",
        )
    hub.rig._stop_requested = False
    hub.auto_scans[session_id] = state
    try:
        task = asyncio.create_task(
            _run_cleanup_scan_loop(
                session_id=session_id,
                targets=all_targets,
                manual_arm=manual_arm,
                settle_ms=settle_ms,
                max_retries=max_retries,
                upload_timeout_s=upload_timeout_s,
                auto_reconstruct=auto_reconstruct,
                recon_detail=recon_detail,
                dry_run=dry_run,
            )
        )
        hub.auto_scan_tasks[session_id] = task
    except BaseException:
        hub.auto_scans.pop(session_id, None)
        await asyncio.shield(hub.hardware_lease.release("auto_scan", session_id=session_id, force=True))
        raise
    return state


def _build_autoscan_recon_payload(
    state: Dict[str, Any],
    *,
    recon_detail: Optional[str] = None,
    scan_pass: Optional[int] = None,
) -> Dict[str, Any]:
    """Build a RAM-safe reconstruction payload for Auto-Scan handoff (preserving validated presets)."""
    eff_detail = str(recon_detail or state.get("detail") or "full").strip().lower() or "full"
    raw_preset = str(state.get("preset") or "").strip()
    preset_obj = get_recon_preset(raw_preset) if raw_preset else None
    out: Dict[str, Any] = {
        "engine": "auto",
        "detail": eff_detail,
        "sensitivity": "high",
        "cpu_mode": state.get("cpu_mode"),
    }
    if scan_pass is not None:
        out["scan_pass"] = scan_pass
    has_bounded_preset_dim = bool(preset_obj is not None and int(getattr(preset_obj, "max_image_dim", 0) or 0) > 0)
    if preset_obj is not None:
        out["preset"] = preset_obj.id
    state_max_polys = _normalize_poly_budget(state.get("max_polys"))
    if state_max_polys > 0:
        out["max_polys"] = state_max_polys
    if eff_detail == "raw" and not has_bounded_preset_dim:
        host_res = get_host_resources()
        total_ram_mb = float(host_res.get("ram_total_mb") or 0.0)
        host_ram_gb = (total_ram_mb / 1024.0) if total_ram_mb > 0.0 else 16.0
        if host_ram_gb <= 16.5:
            out["detail"] = "full"
    return out


async def _launch_reconstruction_job(
    session_id: str,
    payload: Optional[Dict] = None,
    *,
    preloaded_data: Optional[Dict] = None,
    is_nbv_rebuild: bool = False,
) -> Dict:
    payload = payload or {}
    data = preloaded_data if preloaded_data is not None else await asyncio.to_thread(_load_session, session_id)

    active = hub.active_jobs.get(session_id)
    if active and active.get("status") in ("running", "queued"):
        raise HTTPException(status_code=409, detail="A 3D reconstruction is already running or queued for this session.")
    if session_id in hub.active_stitches:
        raise HTTPException(status_code=409, detail="A dual-pass stitch is currently running or queued for this session.")

    engine = str(payload.get("engine") or "realitykit").lower()
    if engine not in ("realitykit", "hypermesh", "auto", "colmap"):
        engine = "realitykit"
    engine_caps = EngineCapabilities(ready=False)
    if engine in ("realitykit", "hypermesh", "auto"):
        verify_swift_engine_binary(SWIFT_ENGINE_BIN, ROOT_DIR, allow_test_scans_dir=SCANS_DIR)
        engine_caps = await hub.probe_swift_engine_capabilities()
    raw_voxel_mm = payload.get("voxel_size_mm")
    voxel_size_mm: Optional[float] = None
    if raw_voxel_mm is not None and raw_voxel_mm != "":
        try:
            voxel_size_mm = max(0.1, min(5.0, float(raw_voxel_mm)))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="voxel_size_mm must be a number") from exc
    if engine == "colmap":
        colmap_tools = check_metrology_pro_tools()
        if not colmap_tools["colmap_available"]:
            raise HTTPException(
                status_code=400,
                detail="COLMAP is not installed on this machine. Run `brew install colmap` or use Apple Silicon RealityKit GPU.",
            )
        if not colmap_tools["colmap_dense_gpu_supported"]:
            raise HTTPException(
                status_code=400,
                detail=colmap_tools.get("dense_warning")
                or "COLMAP dense PatchMatch stereo requires CUDA/HIP GPU support. Use Apple Silicon RealityKit GPU instead.",
            )

    if "scan_pass" in payload and payload.get("scan_pass") is not None:
        raw_sp = payload.get("scan_pass")
        if isinstance(raw_sp, bool) or raw_sp not in (1, 2):
            raise HTTPException(status_code=400, detail="scan_pass must be 1 or 2")
        scan_pass = int(raw_sp)
    else:
        scan_pass = 2 if data.get("active_scan_pass") == 2 else 1

    fp_existing = data.get("flip_pass") if isinstance(data.get("flip_pass"), dict) else {}
    p1_snap_check: Optional[Path] = None
    p1_def_check: Optional[Path] = None
    if scan_pass == 2:
        auto_stitch = _parse_strict_bool(payload, "auto_stitch", bool(fp_existing.get("auto_stitch", True)))
        stitch_merge_mode = payload.get("merge_mode", fp_existing.get("merge_mode") or "auto")
        if stitch_merge_mode not in _STITCH_MERGE_MODES:
            raise HTTPException(status_code=400, detail="merge_mode must be one of: auto, poisson, union")
        sdir_check = _session_dir(session_id)
        out_check = sdir_check / "output"
        if out_check.is_symlink() or (out_check / _PASS1_STL_NAME).is_symlink() or (out_check / "calibrated_part_mm.stl").is_symlink():
            raise HTTPException(status_code=400, detail="Invalid model file path")
        p1_snap_check = out_check / _PASS1_STL_NAME
        p1_def_check = out_check / "calibrated_part_mm.stl"
        if not p1_snap_check.is_file() and not p1_def_check.is_file():
            raise HTTPException(status_code=400, detail="Build Pass 1 before reconstructing the flipped Pass 2 scan.")
    else:
        auto_stitch = False
        stitch_merge_mode = "auto"

    pass_frames = _frames_for_pass(data.get("frames") or [], scan_pass)

    # Auto-detect whether calibration mat markers and/or motorized rig poses are present.
    # - ArUco rig turntable scans use 2-tier 3D platter+part cylinder masks (preserving 100%
    #   of rotating platter anchors), shadow-only cavity lift, RealityKit `.raw` @ 3600px,
    #   unordered tracking, native Apple EXIF lens model, and Stage-2 ortho ArUco lock.
    # - Bare-platter (no-mat) rig scans keep Vision ANE masking enabled by default.
    frames_with_mat = sum(
        1 for f in pass_frames
        if f.get("analysis", {}).get("pose", {}).get("detected_markers", 0) >= 2
    )
    is_rig_scan = (
        sum(
            1
            for f in pass_frames
            if isinstance(f.get("rig_pose"), dict) and f["rig_pose"].get("turntable_deg") is not None
        )
        >= 6
    )
    distinct_arm_rings: set[int] = set()
    for f in pass_frames:
        rp = f.get("rig_pose")
        if isinstance(rp, dict):
            arm_raw = rp.get("arm_deg")
            if arm_raw is not None and not isinstance(arm_raw, bool):
                try:
                    arm_v = float(arm_raw)
                    if math.isfinite(arm_v):
                        distinct_arm_rings.add(int(round(arm_v / 5.0)))
                except (TypeError, ValueError):
                    pass
    multi_ring_rig = bool(is_rig_scan and len(distinct_arm_rings) >= 2)
    has_mat = frames_with_mat >= 3
    handheld_mode = not has_mat

    preset_obj = get_recon_preset(payload.get("preset"))
    raw_detail_arg = payload.get("detail")
    if raw_detail_arg is not None and str(raw_detail_arg).strip() != "":
        detail = str(raw_detail_arg)
    elif preset_obj is not None:
        detail = preset_obj.detail
    elif has_mat and is_rig_scan:
        detail = "full"
    else:
        detail = "full"
    if detail not in ("preview", "reduced", "medium", "full", "raw", "custom"):
        detail = "full"
    cad_fast = bool(payload.get("cad_fast", preset_obj.cad_fast if preset_obj is not None else False))
    explicit_max_polys = (
        "max_polys" in payload
        and payload.get("max_polys") is not None
        and not isinstance(payload.get("max_polys"), bool)
        and str(payload.get("max_polys")).strip() != ""
    )
    if explicit_max_polys:
        max_polys = _normalize_poly_budget(payload.get("max_polys"))
    else:
        raw_preset_mp = preset_obj.max_polys if preset_obj is not None else 0
        try:
            max_polys = max(0, min(_MAX_POLY_BUDGET, int(raw_preset_mp or 0)))
        except (TypeError, ValueError):
            max_polys = 0
    _rk_custom_poly_ceiling = 250_000
    is_rk_route = engine in ("auto", "realitykit")
    use_boxed_raw = _parse_strict_bool(payload, "use_boxed_raw", False)
    high_poly_raw_requested = False
    boxed_raw_requested = False
    if detail == "custom" and max_polys == 0:
        max_polys = _rk_custom_poly_ceiling if cad_fast else 500_000
    if cad_fast:
        if explicit_max_polys and max_polys > 0 and detail != "raw" and engine_caps.custom_detail_supported:
            detail = "custom"
    elif max_polys > _rk_custom_poly_ceiling and is_rk_route:
        # RealityKit `.custom` hard-clamps scene meshes at 250k triangles.
        # Route >250k budgets under RealityKit to single-pass undecimated `.raw` by default
        # (avoiding Pass-1 -> Pass-2 world-frame drift), with opt-in `use_boxed_raw=True` for 2-pass OBB.
        if explicit_max_polys or detail in ("raw", "custom"):
            detail = "raw"
            high_poly_raw_requested = True
            boxed_raw_requested = bool(use_boxed_raw)
    elif use_boxed_raw and is_rk_route and detail == "raw":
        boxed_raw_requested = True
    elif explicit_max_polys and 0 < max_polys <= _rk_custom_poly_ceiling and detail != "raw" and engine_caps.custom_detail_supported:
        detail = "custom"
    raw_sens = payload.get("sensitivity")
    if raw_sens in ("normal", "high"):
        sensitivity = str(raw_sens)
    else:
        sensitivity = "high" if detail in ("full", "raw", "custom") else "normal"
    raw_order_arg = payload.get("ordering")
    if raw_order_arg is not None and str(raw_order_arg).strip() != "":
        ordering = "unordered" if str(raw_order_arg).strip().lower() == "unordered" else "sequential"
    else:
        ordering = "unordered" if (is_rig_scan or multi_ring_rig) else "sequential"
    cpu_mode = _normalize_recon_cpu_mode(payload.get("cpu_mode"))
    use_blurbg_default = bool(
        has_mat and is_rig_scan and payload.get("vision_mask") is None and payload.get("object_masking") is None
    )
    if use_blurbg_default:
        background_blur_mask = bool(payload.get("background_blur_mask", True))
    else:
        background_blur_mask = bool(payload.get("background_blur_mask", False))
    if payload.get("vision_mask") is True or payload.get("object_masking") is True or not has_mat:
        background_blur_mask = False
    explicit_max_dim = payload.get("max_image_dim") is not None
    raw_max_dim = payload.get("max_image_dim")
    if raw_max_dim is None:
        if high_poly_raw_requested or boxed_raw_requested:
            host_ram_gb = (float(get_host_resources().get("ram_total_mb") or 0.0) / 1024.0) or 16.0
            if host_ram_gb <= 16.5:
                # Preserve 16 GB RackMac pixel-budget cap (3024–3600 px) so high-poly `.raw` never OOMs/swaps.
                raw_max_dim = 3024 if (background_blur_mask or len(pass_frames) >= 96) else 3600
            elif preset_obj is not None and preset_obj.max_image_dim > 0:
                raw_max_dim = preset_obj.max_image_dim
            else:
                raw_max_dim = 4032
        elif background_blur_mask and detail in ("full", "custom") and has_mat and is_rig_scan:
            host_ram_gb = (float(get_host_resources().get("ram_total_mb") or 0.0) / 1024.0) or 16.0
            wants_hi_dim = detail == "custom" and max_polys > 1_000_000
            if host_ram_gb <= 16.5:
                raw_max_dim = 3024 if wants_hi_dim else 2400
            else:
                raw_max_dim = 4032 if wants_hi_dim else 3024
        elif preset_obj is not None:
            raw_max_dim = preset_obj.max_image_dim
        elif not (raw_detail_arg is not None and str(raw_detail_arg).strip() != "") and has_mat and is_rig_scan:
            if background_blur_mask:
                host_ram_gb = (float(get_host_resources().get("ram_total_mb") or 0.0) / 1024.0) or 16.0
                raw_max_dim = 2400 if host_ram_gb <= 16.5 else 3024
            else:
                raw_max_dim = 4032
    export_usdz = bool(
        payload.get("export_usdz", os.environ.get("ORBITSCAN_EXPORT_USDZ", "").strip().lower() in ("1", "true", "yes"))
    )
    include_rejected = bool(payload.get("include_rejected", False))
    try:
        z_crop_mm = max(0.0, min(50.0, float(payload.get("z_crop_mm", 0.45))))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="z_crop_mm must be a number") from exc

    use_platter_cylinder_mask = bool(
        has_mat and is_rig_scan and not background_blur_mask and payload.get("vision_mask") is None
    )
    if background_blur_mask:
        vision_mask = False
        object_masking = False
        enhance_shadows = bool(payload.get("enhance_shadows", True))
    elif use_platter_cylinder_mask:
        vision_mask = False
        object_masking = bool(payload.get("object_masking", True))
        enhance_shadows = bool(payload.get("enhance_shadows", True))
    else:
        vision_mask = bool(payload.get("vision_mask", is_rig_scan and bool(engine_caps.vision_masking)))
        object_masking = bool(payload.get("object_masking", handheld_mode or is_rig_scan or vision_mask))
        enhance_shadows = bool(payload.get("enhance_shadows", False))
    enhance_low_light = bool(payload.get("enhance_low_light", handheld_mode))

    # Auto-exclude blurry frames (unless user overrides), while rescuing smooth-surface
    # frames wrongly rejected by legacy global-only Laplacian scoring OR the overly strict
    # pre-calibration 110.0 `sharpness_edge_p95` threshold.
    selected_frames = [
        f for f in pass_frames
        if include_rejected or f.get("analysis", {}).get("verdict") != "reject"
    ]
    rescued_smooth = 0
    rescued_ids: set[str] = set()
    if not include_rejected and pass_frames:
        rejected_total = sum(1 for f in pass_frames if f.get("analysis", {}).get("verdict") == "reject")
        selected_ids = {str(f.get("id")) for f in selected_frames if f.get("id") is not None}
        for f in pass_frames:
            an = f.get("analysis") or {}
            if an.get("verdict") != "reject":
                continue
            q = an.get("quality") or {}
            has_edge = "sharpness_edge_p95" in q and q.get("sharpness_edge_p95") is not None
            if not has_edge and rejected_total < 0.25 * len(pass_frames):
                continue
            if _is_smooth_part_false_reject(f):
                fid = str(f.get("id")) if f.get("id") is not None else ""
                if fid and fid in selected_ids:
                    continue
                selected_frames.append(f)
                if fid:
                    selected_ids.add(fid)
                    rescued_ids.add(fid)
                rescued_smooth += 1
    outlier_dropped = 0
    if handheld_mode and not include_rejected and len(selected_frames) > 12:
        selected_frames, dropped_outliers = filter_handheld_frame_outliers(
            selected_frames,
            min_keep=12,
            rescued_ids=rescued_ids,
        )
        outlier_dropped = len(dropped_outliers)
    if len(selected_frames) < 6:
        raise HTTPException(
            status_code=400,
            detail=f"Need at least 6 sharp photos for 3D reconstruction (have {len(selected_frames)} usable). Capture 24–60 multi-angle shots for best part accuracy.",
        )

    unclamped_max_dim = _resolve_recon_max_image_dim(detail, raw_max_dim, explicit=True)
    max_image_dim = _resolve_recon_max_image_dim(
        detail,
        raw_max_dim,
        frame_count=len(selected_frames),
        explicit=explicit_max_dim,
    )

    # Contract W3-E (16 GB RackMac Pixel-Budget Gate): refuse unguarded detail="raw" (max_image_dim == 0)
    # on <= 16.5 GB hosts when eff_engine == "realitykit" and >= 48 frames unless allow_unsafe_raw=True.
    eff_engine_for_gate, _ = resolve_effective_recon_engine(
        engine,
        engine_caps=engine_caps,
        session_data=data,
        selected_frames=selected_frames,
    )
    if eff_engine_for_gate != "realitykit":
        high_poly_raw_requested = False
        boxed_raw_requested = False
    if (high_poly_raw_requested or boxed_raw_requested) and not explicit_max_dim:
        host_res_box = get_host_resources()
        total_ram_mb_box = float(host_res_box.get("ram_total_mb") or 0.0)
        host_ram_gb_box = (total_ram_mb_box / 1024.0) if total_ram_mb_box > 0.0 else 16.0
        if host_ram_gb_box <= 16.5:
            box_cap_dim = 3024 if (background_blur_mask or len(selected_frames) >= 96) else 3600
            if max_image_dim == 0 or max_image_dim > box_cap_dim:
                max_image_dim = box_cap_dim
    has_lidar_depth = any(
        str(f.get("depth_source") or (f.get("analysis") or {}).get("depth_source") or "").strip().lower() == "lidar"
        for f in selected_frames
    )
    if payload.get("use_depth_sidecars") is not None:
        use_depth_sidecars = bool(payload.get("use_depth_sidecars"))
    else:
        use_depth_sidecars = not (has_mat or has_lidar_depth)
    if payload.get("use_lens_undistort") is not None:
        use_lens_undistort = bool(payload.get("use_lens_undistort"))
    else:
        use_lens_undistort = eff_engine_for_gate != "realitykit"
    allow_unsafe_raw = _parse_strict_bool(payload, "allow_unsafe_raw", False)
    if (
        detail == "raw"
        and max_image_dim == 0
        and eff_engine_for_gate == "realitykit"
        and len(selected_frames) >= 48
        and not allow_unsafe_raw
    ):
        host_res = get_host_resources()
        total_ram_mb = float(host_res.get("ram_total_mb") or 0.0)
        host_ram_gb = (total_ram_mb / 1024.0) if total_ram_mb > 0.0 else 16.0
        if host_ram_gb <= 16.5:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unguarded detail='raw' (max_image_dim=0) with {len(selected_frames)} frames "
                    f"exceeds the safe pixel budget on this {host_ram_gb:.1f} GB host under RealityKit. "
                    "Switch to detail='full' (3024 px) or engine='hypermesh', "
                    "or pass allow_unsafe_raw=true to explicitly override."
                ),
            )

    ram_guard_note = ""
    if not explicit_max_dim and max_image_dim < unclamped_max_dim:
        ram_guard_note = (
            f"16 GB host RAM guard: capped default max_image_dim to {max_image_dim}px "
            f"for {len(selected_frames)}-frame {detail} scan to stay within 5.5 GB server budget."
        )

    mode_label = (
        "ArUco soft-bokeh full mode"
        if background_blur_mask
        else (
            "ArUco platter-mask metrology mode"
            if use_platter_cylinder_mask
            else (
                "ArUco mat metrology mode"
                if has_mat
                else (
                    "handheld Vision-masked mode"
                    if vision_mask
                    else ("handheld Neural Engine masked mode" if object_masking else "handheld unmasked mode")
                )
            )
        )
    )
    stage_note = f"Staging {len(selected_frames)} sharp frames ({engine} | {mode_label})"
    if rescued_smooth > 0:
        stage_note += f" [Rescued {rescued_smooth} smooth-surface frame(s) from legacy blur threshold.]"
    if outlier_dropped > 0:
        stage_note += f" [filtered {outlier_dropped} blur/exposure outlier(s)]"
    init_logs = [stage_note + "..."]
    if ram_guard_note:
        init_logs.append(ram_guard_note)
    job = {
        "status": "running",
        "stage": "staging",
        "stage_detail": f"Staging 0 / {len(selected_frames)} frames…",
        "progress": 0.02,
        "engine": engine,
        "detail": detail,
        "sensitivity": sensitivity,
        "ordering": ordering,
        "scan_pass": scan_pass,
        "auto_stitch": auto_stitch,
        "is_nbv_rebuild": is_nbv_rebuild,
        "object_masking": object_masking,
        "vision_mask": vision_mask,
        "background_blur_mask": background_blur_mask,
        "enhance_shadows": enhance_shadows,
        "use_lens_undistort": use_lens_undistort,
        "use_depth_sidecars": use_depth_sidecars,
        "cpu_mode": cpu_mode,
        "max_image_dim": max_image_dim,
        "preset": preset_obj.id if preset_obj else None,
        "cad_fast": cad_fast,
        "max_polys": max_polys,
        "high_poly_raw_requested": high_poly_raw_requested,
        "boxed_raw_requested": boxed_raw_requested,
        "boxed_raw_used": False,
        "bbox_summary": None,
        "boxed_raw_fallback_reason": None,
        "engine_capabilities": engine_caps.to_dict(),
        "timings": ReconTimings().to_dict(),
        "usable_frames": len(selected_frames),
        "started_at": time.time(),
        "elapsed_s": 0.0,
        "eta_seconds": None,
        "engine_stage": "staging",
        "cancelled": False,
        "recovery_hint": None,
        "log": init_logs,
    }
    if scan_pass == 2 and p1_snap_check is not None and p1_def_check is not None:
        if not p1_snap_check.is_file() and p1_def_check.is_file():
            try:
                await asyncio.to_thread(_atomic_copy_regular_file, p1_def_check, p1_snap_check, root_dir=SCANS_DIR)
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"Failed to snapshot Pass 1 STL: {exc}") from exc
        async with hub.session_lock(session_id):
            data = _load_session(session_id)
            fp_upd = data.get("flip_pass") if isinstance(data.get("flip_pass"), dict) else {}
            fp_upd.update(
                {
                    "status": "reconstructing",
                    "pass1_stl": _PASS1_STL_NAME,
                    "pass1_metrology": fp_upd.get("pass1_metrology") or data.get("metrology"),
                    "auto_stitch": auto_stitch,
                    "merge_mode": stitch_merge_mode,
                    "error": None,
                }
            )
            data["flip_pass"] = fp_upd
            _sync_flip_pass_counts(data)
            _save_session(session_id, data)
        await hub.broadcast(session_id, {"type": "session_updated", "session": data})

    hub.active_jobs[session_id] = job
    await hub.broadcast(session_id, {"type": "reconstruction_update", "job": job})

    def _on_recon_queued(pos: int) -> None:
        job["status"] = "queued"
        job["stage"] = "queued"
        job["queue_position"] = pos
        job.setdefault("log", []).append(f"Queued behind active heavy job (position #{pos})…")

    def _on_recon_start() -> None:
        job["status"] = "running"
        job["queue_position"] = None

    task = heavy_job_runner.submit(
        job_id=f"recon_nbv_{session_id}" if is_nbv_rebuild else f"recon_{session_id}",
        kind="reconstruction",
        scan_id=session_id,
        coro_factory=lambda: _run_reconstruction_pipeline(
            session_id=session_id,
            selected_frames=selected_frames,
            engine=engine,
            detail=detail,
            sensitivity=sensitivity,
            object_masking=object_masking,
            vision_mask=vision_mask,
            background_blur_mask=background_blur_mask,
            enhance_low_light=enhance_low_light,
            enhance_shadows=enhance_shadows,
            use_lens_undistort=use_lens_undistort,
            use_depth_sidecars=use_depth_sidecars,
            z_crop_mm=z_crop_mm,
            cpu_mode=cpu_mode,
            export_usdz=export_usdz,
            max_image_dim=max_image_dim,
            detect_aruco_mat=has_mat,
            ordering=ordering,
            preloaded_lens_profile=data.get("lens_profile"),
            cad_fast=cad_fast,
            max_polys=max_polys,
            engine_capabilities=engine_caps,
            voxel_size_mm=voxel_size_mm,
            scan_pass=scan_pass,
            auto_stitch=auto_stitch,
            stitch_merge_mode=stitch_merge_mode,
            is_nbv_rebuild=is_nbv_rebuild,
        ),
        on_queued=_on_recon_queued,
        on_start=_on_recon_start,
        task_name=f"orbitscan-recon-{session_id}",
    )
    def _clear_active_task(done_task: asyncio.Task, sid: str = session_id) -> None:
        if hub.active_tasks.get(sid) is done_task:
            hub.active_tasks.pop(sid, None)

    hub.active_tasks[session_id] = task
    task.add_done_callback(_clear_active_task)
    return job


@app.post("/api/sessions/{session_id}/reconstruct")
async def start_reconstruction(session_id: str, payload: Optional[Dict] = Body(default=None)) -> Dict:
    data = await asyncio.to_thread(_load_session, session_id)
    if is_checkpoint_blocking(data, "scan_approval"):
        await _pause_at_checkpoint(
            session_id,
            "scan_approval",
            reason=CHECKPOINT_SPEC_BY_ID["scan_approval"]["default_block_reason"],
            pending_action={
                "kind": "reconstruct",
                "payload": dict(payload or {}),
                "label": "3D Mesh Reconstruction",
            },
            notify=False,
        )
        raise CheckpointRequiredError(build_checkpoint_blocked_payload(data, "scan_approval"))
    return await _launch_reconstruction_job(session_id, payload, preloaded_data=data)


_DEFAULT_START_RECONSTRUCTION = start_reconstruction


@app.post("/api/sessions/{session_id}/reconstruct/cancel")
async def cancel_reconstruction(session_id: str) -> Dict:
    """Cancel an active 3D reconstruction job and terminate its subprocess cleanly."""
    _load_session(session_id)
    job = hub.active_jobs.get(session_id)
    proc = hub.active_procs.pop(session_id, None)
    task = hub.active_tasks.get(session_id)

    is_running = bool(
        (job and job.get("status") in ("running", "queued"))
        or (proc is not None and proc.returncode is None)
        or (task is not None and not task.done())
    )
    if not is_running:
        return job or {
            "status": "idle",
            "cancelled": False,
            "message": "No active reconstruction running for this session.",
        }

    if job is None:
        job = {"status": "cancelled", "stage": "cancelled", "progress": 0.0, "log": []}
        hub.active_jobs[session_id] = job

    job["cancelled"] = True
    job["status"] = "cancelled"
    job["stage"] = "cancelled"
    job["error"] = "Cancelled by user"
    job["eta_seconds"] = None
    if job.get("started_at") is not None:
        job["elapsed_s"] = round(max(0.0, time.time() - float(job["started_at"])), 1)
    if "Cancelled by user." not in (job.get("log") or []):
        job.setdefault("log", []).append("Cancelled by user.")

    if proc is not None and proc.returncode is None:
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
        try:
            if inspect.iscoroutinefunction(getattr(proc, "wait", None)):
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            else:
                await asyncio.to_thread(proc.wait, 2.0)
        except Exception:
            if hasattr(proc, "kill"):
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    if inspect.iscoroutinefunction(getattr(proc, "wait", None)):
                        await asyncio.wait_for(proc.wait(), timeout=1.0)
                    else:
                        await asyncio.to_thread(proc.wait, 1.0)
                except Exception:
                    pass

    if task is not None and not task.done():
        task.cancel()
    hub.live_hull_manager.evict(session_id)
    await heavy_job_runner.cancel_job(f"recon_{session_id}")

    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        data["reconstruction"] = job
        _save_session(session_id, data)
    await hub.broadcast(session_id, {"type": "reconstruction_update", "job": job})
    return job


def _link_or_copy(src: Path, dst: Path) -> None:
    """Use zero-copy APFS/POSIX hardlink when possible, falling back to shutil.copy2."""
    try:
        if dst.exists():
            dst.unlink()
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _photo_exif_orientation(path: Path) -> int:
    """EXIF orientation (1-8) of a photo as the camera wrote it."""
    try:
        with Image.open(path) as im:
            # pillow-heif turns HEIC photos upright on open and keeps the camera's value here
            value = im.info.get("original_orientation") or im.getexif().get(274) or 1
        return int(value) if 1 <= int(value) <= 8 else 1
    except (OSError, ValueError, TypeError):
        return 1


def _stage_depth_sidecar(src: Path, stage_dir: Path, *, turned_upright: bool) -> bool:
    """Put a photo's LiDAR depth map next to its staged copy. Returns True when there is one.

    The depth map is stored the way the sensor wrote it, and the engine turns it by the photo's EXIF orientation.
    A staged copy that Studio already turned upright has lost that value, so it goes into the depth details instead.
    """
    depth_bin, depth_json = (src.with_name(f"{src.stem}_depth{ext}") for ext in (".bin", ".json"))
    if not (depth_bin.exists() and depth_json.exists()):
        return False
    _link_or_copy(depth_bin, stage_dir / depth_bin.name)
    staged_json = stage_dir / depth_json.name
    if not turned_upright:
        _link_or_copy(depth_json, staged_json)
        return True
    try:
        meta = json.loads(depth_json.read_text(encoding="utf-8"))
    except ValueError:
        return False
    if not isinstance(meta, dict):
        return False
    # A new file, never a write through the hard link to the original
    staged_json.unlink(missing_ok=True)
    staged_json.write_text(json.dumps({**meta, "orientation": _photo_exif_orientation(src)}), encoding="utf-8")
    return True


def _build_reconstruction_recovery_hint(exc_msg: str, detail: str, usable_count: int) -> str:
    msg = (exc_msg or "").strip()
    low = msg.lower()
    if "colmap" in low and ("cuda" in low or "hip" in low or "macos" in low or "not installed" in low):
        return (
            "COLMAP dense PatchMatch stereo requires an NVIDIA CUDA or AMD HIP GPU. "
            "Switch Reconstruction Engine back to Apple Silicon RealityKit GPU in Engine & Metrology Options."
        )
    if "exited with code" in low or "signal" in low or "segfault" in low or "killed" in low or "memory" in low:
        return (
            f"The reconstruction engine terminated unexpectedly ({msg[:220]}). "
            "Check macOS GPU/memory headroom, close heavy GPU apps, or retry with 'Medium' or 'Reduced' detail. "
            "Your previous calibrated STL (if any) was preserved."
        )
    if "stalled" in low or "timeout" in low or "timed out" in low:
        return (
            f"Photogrammetry timed out at '{detail}' detail with {usable_count} photos. "
            "Retry with 'Medium' or 'Reduced' detail, or capture 20+ evenly spaced overlapping angles."
        )
    if any(tok in low for tok in ("feature", "overlap", "mesh", "empty", "match", "point", "align", "model")):
        return (
            f"Not enough matched surface features across {usable_count} photos. "
            "Capture 24–72 overlapping angles across Low (~15°), Mid-Low (~30°), Mid-High (~46°), and High (~62°) rings with soft even lighting, "
            "add matte chalk/scanning spray on glossy plastic, or retry with 'Medium' detail."
        )
    return (
        f"Reconstruction failed ({msg[:220] or 'unknown error'}). "
        f"Retry with 'Medium' or 'Reduced' detail (currently '{detail}' with {usable_count} frames) and inspect the build log."
    )


_RECON_CPU_MODE_LABELS: Dict[str, str] = {
    "eco": "low CPU / efficiency cores",
    "balanced": "balanced / background priority",
    "max": "max speed / all cores",
}


_RECON_DEFAULT_MAX_IMAGE_DIM: Dict[str, int] = {
    "preview": 1600,
    "reduced": 3024,
    "medium": 3024,
    "full": 4032,  # Full 12 MP RealityKit input quality & native HEIC directory mode (HyperMesh downscales internally)
    "raw": 0,      # Full native resolution untouched when explicitly requested
}


def _resolve_recon_max_image_dim(
    detail: str,
    raw: Any = None,
    *,
    host_ram_gb: Optional[float] = None,
    frame_count: Optional[int] = None,
    explicit: bool = True,
) -> int:
    env_raw = os.environ.get("ORBITSCAN_RECON_MAX_IMAGE_DIM")
    is_user_explicit = False
    if raw is not None and str(raw).strip() != "":
        try:
            resolved = max(0, min(16384, int(raw)))
            is_user_explicit = bool(explicit)
        except (TypeError, ValueError):
            resolved = _RECON_DEFAULT_MAX_IMAGE_DIM.get(detail, 4032)
    elif env_raw is not None and str(env_raw).strip() != "":
        try:
            resolved = max(0, min(16384, int(env_raw)))
            is_user_explicit = True
        except (TypeError, ValueError):
            resolved = _RECON_DEFAULT_MAX_IMAGE_DIM.get(detail, 4032)
    else:
        resolved = _RECON_DEFAULT_MAX_IMAGE_DIM.get(detail, 4032)

    # Protect 16 GB RackMac servers from >5.5 GB RSS/footprint spikes on dense scans:
    # - `detail="full"` >=96 frames capped to 3024px (6,522 MB -> 4,960 MB).
    # - `detail="raw"` >=48 frames with bounded default >3600px capped to 3600px (6.67 GiB -> 4.60-5.07 GiB);
    #   leaves `resolved == 0` untouched so Contract W3-E's HTTP 400 unguarded raw gate stays intact.
    if not is_user_explicit and frame_count is not None:
        if detail == "full" and resolved > 3024 and int(frame_count) >= 96:
            ram_gb = float(host_ram_gb) if host_ram_gb is not None else (
                (float(get_host_resources().get("ram_total_mb") or 0.0) / 1024.0) or 16.0
            )
            if ram_gb <= 16.5:
                return 3024
        if detail == "raw" and resolved > 3600 and int(frame_count) >= 48:
            ram_gb = float(host_ram_gb) if host_ram_gb is not None else (
                (float(get_host_resources().get("ram_total_mb") or 0.0) / 1024.0) or 16.0
            )
            if ram_gb <= 16.5:
                return 3600

    return resolved


def _normalize_recon_cpu_mode(raw: Any = None) -> str:
    """Keep `balanced` as the safe default cpu_mode (respecting explicit values & env override)."""
    env_val = os.environ.get("ORBITSCAN_RECON_CPU_MODE")
    if raw is not None and str(raw).strip() != "":
        candidate = str(raw).strip().lower()
    elif env_val is not None and str(env_val).strip() != "":
        candidate = str(env_val).strip().lower()
    else:
        return "balanced"
    if candidate in ("eco", "low", "quiet", "background", "ecores"):
        return "eco"
    if candidate in ("balanced", "normal", "utility", "auto"):
        return "balanced"
    if candidate in ("max", "fast", "full", "high", "unlimited"):
        return "max"
    return "balanced"


def _current_peak_rss_mb() -> float:
    """Return peak resident memory in MB (max of self & child processes)."""
    if resource is None:
        return 0.0
    try:
        rss_self = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        peak = max(int(rss_self), int(rss_child))
        # macOS reports ru_maxrss in bytes; Linux reports KiB
        if sys.platform == "darwin":
            return round(peak / float(1024 * 1024), 2)
        return round(peak / 1024.0, 2)
    except Exception:
        return 0.0


def _wrap_recon_subprocess_cmd(cmd: List[str], cpu_mode: str = "balanced") -> List[str]:
    """Apply OS CPU scheduling politeness so photogrammetry does not starve the Mac server.

    - ``eco``: on macOS runs under ``taskpolicy -b`` (Apple Silicon Efficiency cores only)
      plus ``nice -n 15``, capping total CPU usage and keeping fans quiet.
    - ``balanced`` (default): runs under polite ``nice -n 10`` without the heavy
      ``taskpolicy -c utility`` choke, using full P+E throughput while yielding immediately
      to FastAPI, WebSockets, ESP32 polling, and macOS.
    - ``max``: opt-in unwrapped at full interactive priority.
    """
    mode = _normalize_recon_cpu_mode(cpu_mode)
    if mode == "max":
        return list(cmd)

    prefix: List[str] = []
    nice_bin = shutil.which("nice") or ("/usr/bin/nice" if Path("/usr/bin/nice").exists() else None)
    if mode == "eco":
        if sys.platform == "darwin":
            taskpolicy_bin = shutil.which("taskpolicy") or ("/usr/sbin/taskpolicy" if Path("/usr/sbin/taskpolicy").exists() else None)
            if taskpolicy_bin:
                prefix.extend([taskpolicy_bin, "-b"])
        if nice_bin:
            prefix.extend([nice_bin, "-n", "15"])
    else:
        # balanced: polite nice -n 10 (no heavy taskpolicy -c utility choke)
        if nice_bin:
            prefix.extend([nice_bin, "-n", "10"])
    return prefix + list(cmd)


def _default_hypermesh_voxel_size_mm(detail: str, explicit_voxel_mm: Optional[float] = None) -> float:
    if explicit_voxel_mm is not None:
        return round(max(0.1, min(5.0, float(explicit_voxel_mm))), 3)
    d = str(detail or "full").strip().lower()
    if d in ("preview", "reduced"):
        return 1.0
    if d == "medium":
        return 0.6
    return 0.4


def resolve_effective_recon_engine(
    requested_engine: str,
    *,
    engine_caps: Optional[EngineCapabilities],
    session_data: Dict[str, Any],
    selected_frames: List[Dict[str, Any]],
) -> tuple[str, str]:
    """Resolve `engine` in `('realitykit', 'hypermesh', 'auto', 'colmap')` into an executable engine.

    `engine='auto'` always selects Apple Silicon RealityKit as the default accuracy engine.
    Explicit `engine='hypermesh'` remains selectable when the verified Swift binary advertises
    `hypermesh_metal_supported=True` AND the session has calibrated rig poses / valid `rig_calibration`.
    """
    req = str(requested_engine or "realitykit").strip().lower()
    if req == "colmap":
        return "colmap", ""
    if req == "auto":
        return (
            "realitykit",
            "Auto-selected Apple Silicon RealityKit (default accuracy engine; select HyperMesh explicitly for experimental Metal TSDF).",
        )
    caps = engine_caps or EngineCapabilities(ready=False)
    sess_cal = session_data.get("rig_calibration")
    has_session_rig_cal = bool(isinstance(sess_cal, dict) and sess_cal and sess_cal.get("valid") is not False)
    rig_pose_frames = sum(
        1
        for f in selected_frames
        if isinstance(f.get("rig_pose"), dict) and f["rig_pose"].get("turntable_deg") is not None
    )
    has_global_rig_cal = bool(rig_pose_frames >= 6 and _load_global_rig_calibration())
    has_rig_cal = has_session_rig_cal or has_global_rig_cal
    calibrated_rig_frames = sum(
        1
        for f in selected_frames
        if isinstance(f.get("rig_pose"), dict)
        and f["rig_pose"].get("turntable_deg") is not None
        and bool(((f.get("analysis") or {}).get("pose") or {}).get("pose_valid"))
    )
    has_calibrated_poses = has_rig_cal or calibrated_rig_frames >= 6

    if req == "hypermesh":
        if caps.hypermesh_metal_supported and has_calibrated_poses:
            return "hypermesh", "Using Metal HyperMesh engine with calibrated rig poses."
        missing = []
        if not caps.hypermesh_metal_supported:
            missing.append("hypermesh_metal_supported=False")
        if not has_calibrated_poses:
            missing.append("no calibrated rig poses/rig_calibration")
        return (
            "realitykit",
            f"HyperMesh unavailable ({', '.join(missing)}) — falling back to RealityKit (standard geometry preset).",
        )
    return "realitykit", ""


def _build_and_write_hypermesh_poses_manifest(
    *,
    stage_dir: Path,
    session_data: Dict[str, Any],
    selected_frames: List[Dict[str, Any]],
    staged_names: Dict[str, str],
    voxel_size_mm: float = 0.4,
    lens_profile: Optional[Dict[str, Any]] = None,
) -> Path:
    """Lazy-import `backend.hypermesh_poses.build_hypermesh_poses_manifest` and write `rig_poses.json` inside `stage_dir`."""
    hypermesh_poses = importlib.import_module("backend.hypermesh_poses")

    builder = getattr(hypermesh_poses, "build_hypermesh_poses_manifest", None)
    if builder is None:
        raise ImportError("build_hypermesh_poses_manifest unavailable")

    if stage_dir.is_symlink():
        raise ValueError("Refusing symlink for stage_dir")
    raw_poses_path = stage_dir / "rig_poses.json"
    if raw_poses_path.is_symlink():
        raise ValueError("Refusing symlink for rig_poses.json")
    poses_path = ensure_within_dir(stage_dir, raw_poses_path)

    # Map staged filenames onto shallow-copied frame dicts so `image_path` matches `stage_dir`,
    # and auto-wire non-symlink depth/mask sidecars inside `stage_dir`.
    adapted_frames: List[Dict[str, Any]] = []
    for f in selected_frames:
        f_copy = dict(f)
        staged = staged_names.get(str(f.get("id") or ""))
        if staged:
            f_copy["image_path"] = staged
            f_copy["filename"] = staged
        elif f_copy.get("filename") and not f_copy.get("image_path"):
            f_copy["image_path"] = f_copy["filename"]

        img_rel = f_copy.get("image_path")
        if isinstance(img_rel, str) and img_rel.strip():
            img_stem = Path(img_rel).stem
            if not f_copy.get("depth_bin_path"):
                depth_rel = f"{img_stem}_depth.bin"
                raw_depth = stage_dir / depth_rel
                if not raw_depth.is_symlink():
                    try:
                        resolved_depth = ensure_within_dir(stage_dir, raw_depth)
                        if resolved_depth.is_file() and not resolved_depth.is_symlink():
                            f_copy["depth_bin_path"] = depth_rel
                    except ValueError:
                        pass
            if not f_copy.get("mask_path"):
                for mask_rel, raw_mask in (
                    (f"masks/{img_stem}.png", stage_dir / "masks" / f"{img_stem}.png"),
                    (f"{img_stem}_mask.png", stage_dir / f"{img_stem}_mask.png"),
                ):
                    if raw_mask.parent.is_symlink() or raw_mask.is_symlink():
                        continue
                    try:
                        resolved_mask = ensure_within_dir(stage_dir, raw_mask)
                        if resolved_mask.is_file() and not resolved_mask.is_symlink():
                            f_copy["mask_path"] = mask_rel
                            break
                    except ValueError:
                        continue
        adapted_frames.append(f_copy)

    sig_params = inspect.signature(builder).parameters
    kwargs: Dict[str, Any] = {}
    if "session_data" in sig_params:
        kwargs["session_data"] = session_data
    elif "session" in sig_params:
        kwargs["session"] = session_data
    if "frames" in sig_params:
        kwargs["frames"] = adapted_frames
    elif "selected_frames" in sig_params:
        kwargs["selected_frames"] = adapted_frames
    if "input_dir" in sig_params:
        kwargs["input_dir"] = stage_dir
    if "output_path" in sig_params:
        kwargs["output_path"] = poses_path
    if "staged_names" in sig_params:
        kwargs["staged_names"] = staged_names
    if "stage_dir" in sig_params:
        kwargs["stage_dir"] = stage_dir
    if "rig_calibration" in sig_params:
        sess_rc = session_data.get("rig_calibration")
        valid_sess_rc = sess_rc if (isinstance(sess_rc, dict) and sess_rc.get("valid") is not False) else None
        kwargs["rig_calibration"] = valid_sess_rc or _load_global_rig_calibration()
    if "lens_profile" in sig_params:
        kwargs["lens_profile"] = lens_profile if lens_profile is not None else session_data.get("lens_profile")
    if "voxel_size_mm" in sig_params:
        kwargs["voxel_size_mm"] = float(voxel_size_mm)

    manifest = builder(**kwargs) if kwargs else builder(adapted_frames)

    # Track 2B's builder writes `output_path` atomically itself; only write when caller did not already write it
    if "output_path" in kwargs and not raw_poses_path.is_symlink() and poses_path.is_file():
        return poses_path
    if raw_poses_path.is_symlink():
        raise ValueError("Refusing symlink for rig_poses.json")
    if isinstance(manifest, (dict, list)):
        poses_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    elif isinstance(manifest, (str, bytes)):
        poses_path.write_bytes(manifest.encode("utf-8") if isinstance(manifest, str) else manifest)
    else:
        raise ValueError("build_hypermesh_poses_manifest returned unsupported manifest type")
    return poses_path


def _is_smooth_part_false_reject(frame: Dict[str, Any]) -> bool:
    """Identify sharp smooth-surface frames falsely rejected by legacy global-only or 110.0 edge gates."""
    an = frame.get("analysis") or {}
    if an.get("verdict") != "reject":
        return False
    q = an.get("quality") or {}
    try:
        sharp_g = float(q.get("sharpness_global") or 0.0)
        sharp_c = float(q.get("sharpness_center") or 0.0)
    except (TypeError, ValueError):
        return False
    raw_edge = q.get("sharpness_edge_p95")
    if raw_edge is not None:
        try:
            return sharp_g >= 12.0 and float(raw_edge) >= 55.0
        except (TypeError, ValueError):
            return False
    return sharp_g >= 18.0 and sharp_c >= 25.0


def _build_realitykit_attempt_plan(
    *,
    object_masking: bool,
    vision_mask: bool,
    ordering: str,
    sensitivity: str,
    detect_aruco_mat: bool,
    vision_masking_supported: bool,
    is_rig_turntable: bool,
) -> List[tuple[bool, bool, str, str, str]]:
    """Build ordered RealityKit attempts: (masking, vision_mask, ordering, sensitivity, retry_msg).

    Rig turntable sessions NEVER fall back to unmasked background reconstruction (which meshes
    the rig frame & room instead of the part).
    """
    attempts: List[tuple[bool, bool, str, str, str]] = [
        (object_masking, vision_mask, ordering, sensitivity, "")
    ]
    if object_masking:
        if ordering == "sequential":
            attempts.append((
                True,
                vision_mask,
                "unordered",
                "high",
                "Built-in object masking with sequential ordering could not align cleanly — retrying with unordered masked tracking...",
            ))
        if not vision_mask and vision_masking_supported:
            attempts.append((
                True,
                True,
                "unordered",
                "high",
                "Built-in object masking could not isolate this smooth/reflective part — retrying with Apple Vision ANE foreground masking...",
            ))
        if not is_rig_turntable and not detect_aruco_mat:
            attempts.append((
                False,
                False,
                "unordered",
                "high",
                "Built-in object masking could not track this handheld part cleanly — retrying with unmasked background tracking...",
            ))
    return attempts


async def _run_reconstruction_pipeline(
    session_id: str,
    selected_frames: List[Dict],
    engine: str,
    detail: str,
    sensitivity: str,
    object_masking: bool,
    use_lens_undistort: bool,
    z_crop_mm: float,
    vision_mask: bool = False,
    background_blur_mask: bool = False,
    enhance_low_light: bool = False,
    enhance_shadows: bool = False,
    use_depth_sidecars: Optional[bool] = None,
    cpu_mode: str = "balanced",
    export_usdz: bool = False,
    max_image_dim: int = 2048,
    detect_aruco_mat: bool = True,
    ordering: str = "sequential",
    preloaded_lens_profile: Optional[Dict] = None,
    cad_fast: bool = False,
    max_polys: int = 0,
    engine_capabilities: Optional[EngineCapabilities] = None,
    voxel_size_mm: Optional[float] = None,
    scan_pass: int = 1,
    auto_stitch: bool = False,
    stitch_merge_mode: str = "auto",
    is_nbv_rebuild: bool = False,
) -> None:
    t_pipeline_start = time.monotonic()
    timings = ReconTimings()
    sdir = _session_dir(session_id)
    is_pass2 = scan_pass == 2
    stage_dir = sdir / ("recon_input_pass2" if is_pass2 else "recon_input")
    raw_out = sdir / ("recon_raw_pass2" if is_pass2 else "recon_raw")
    final_out = sdir / "output"
    staged_out = sdir / (f"output_staging_pass2_{uuid.uuid4().hex[:8]}" if is_pass2 else f"output_staging_{uuid.uuid4().hex[:8]}")
    job = hub.active_jobs[session_id]
    if job.get("started_at") is None:
        job["started_at"] = time.time()
    job.setdefault("elapsed_s", 0.0)
    job.setdefault("eta_seconds", None)
    job.setdefault("cancelled", False)
    job["timings"] = timings.to_dict()

    def _update_elapsed() -> None:
        job["elapsed_s"] = round(max(0.0, time.time() - float(job["started_at"])), 1)
        timings.t_total_s = time.monotonic() - t_pipeline_start
        timings.peak_rss_mb = max(timings.peak_rss_mb, _current_peak_rss_mb())
        job["timings"] = timings.to_dict()

    def _set_progress(val: float) -> None:
        job["progress"] = round(max(float(job.get("progress") or 0.0), float(val)), 3)

    async def push_job() -> None:
        _update_elapsed()
        await hub.broadcast(session_id, {"type": "reconstruction_update", "job": job})

    recon_run_id = f"recon_{int(job.get('started_at') or time.time())}"
    await chat_stream.record_session_chat_event(
        session_id,
        {
            "id": f"recon:{recon_run_id}:start",
            "source": "recon",
            "run_id": recon_run_id,
            "sender": "3D Reconstruction",
            "type": "milestone",
            "stage": "reconstructing",
            "status": "running",
            "ok": None,
            "text": f"Starting 3D reconstruction ({engine} · {detail} · {len(selected_frames)} frames)…",
            "tone": "info",
        },
        broadcast=True,
    )

    try:
        # Drain any in-flight capture-time pre-staging & live visual hull tasks before inspecting recon_input/
        await hub.prestage_manager.drain(session_id, timeout=5.0)
        await hub.live_hull_manager.drain(session_id, timeout=3.0)
        t_stage_start = time.monotonic()

        if preloaded_lens_profile is not None or not use_lens_undistort:
            lens_profile = preloaded_lens_profile if use_lens_undistort else None
        else:
            data = await asyncio.to_thread(_load_session, session_id)
            lens_profile = data.get("lens_profile")
        if lens_profile is not None and not is_lens_profile_physically_valid(lens_profile):
            job["log"].append("Ignoring non-physical legacy lens calibration profile; keeping native camera optics.")
            lens_profile = None

        is_rig_turntable_stage = (
            sum(
                1
                for f in selected_frames
                if isinstance(f.get("rig_pose"), dict) and f["rig_pose"].get("turntable_deg") is not None
            )
            >= 6
        )
        strip_apple_makernote = bool(detect_aruco_mat or is_rig_turntable_stage)

        desired_stage_sig: Dict[str, Any] = {
            "max_dim": max(0, int(max_image_dim or 0)),
            "has_lens": bool(lens_profile),
            "enhance_low_light": bool(enhance_low_light),
            "enhance_shadows": bool(enhance_shadows),
        }
        if strip_apple_makernote:
            desired_stage_sig["strip_apple_makernote"] = True

        # H4: Build in an isolated staging output directory so a failed or cancelled rebuild
        # NEVER destroys the previous good calibrated model in `output/`!
        def _reset_dirs() -> None:
            shutil.rmtree(raw_out, ignore_errors=True)
            shutil.rmtree(staged_out, ignore_errors=True)
            stage_dir.mkdir(parents=True, exist_ok=True)
            raw_out.mkdir(parents=True, exist_ok=True)
            staged_out.mkdir(parents=True, exist_ok=True)
            # Invalidate recon_input/ whenever staging parameters changed (e.g. full -> raw)
            sig_path = stage_dir / ".stage_sig.json"
            sig_valid = False
            if sig_path.is_file() and not sig_path.is_symlink():
                try:
                    sig_valid = json.loads(sig_path.read_text(encoding="utf-8")) == desired_stage_sig
                except Exception:
                    sig_valid = False
            keep_stems = {Path(f["filename"]).stem for f in selected_frames if f.get("filename")}
            for existing in list(stage_dir.iterdir()):
                if existing.name == ".stage_sig.json":
                    continue
                if existing.is_symlink():
                    existing.unlink(missing_ok=True)
                    continue
                stem = existing.stem
                base_stem = stem[:-6] if stem.endswith("_depth") else stem
                if (not sig_valid) or (base_stem not in keep_stems):
                    if existing.is_dir():
                        shutil.rmtree(existing, ignore_errors=True)
                    else:
                        existing.unlink(missing_ok=True)
            if sig_path.is_symlink():
                sig_path.unlink(missing_ok=True)
            if not sig_valid:
                tmp_sig = stage_dir / f".stage_sig.{os.getpid()}.{threading.get_ident()}.tmp"
                if not tmp_sig.is_symlink():
                    tmp_sig.write_text(json.dumps(desired_stage_sig, sort_keys=True), encoding="utf-8")
                    os.replace(tmp_sig, sig_path)

        await asyncio.to_thread(_reset_dirs)
        await push_job()
        staged_names: Dict[str, str] = {}
        ram_cap = recommended_prestage_workers()
        stage_workers = 2 if cpu_mode == "eco" else min(ram_cap, os.cpu_count() or 4)
        stage_sem = asyncio.Semaphore(max(1, stage_workers))
        total_stage = max(1, len(selected_frames))
        staged_done = 0
        last_stage_push = time.monotonic()
        stage_log_idx = len(job["log"]) - 1

        async def _stage_one(f: Dict) -> tuple[bool, bool, bool]:
            nonlocal staged_done, last_stage_push
            src = sdir / "frames" / f["filename"]
            if not src.exists():
                staged_done += 1
                return False, False, False
            did_undist = False
            did_enhance = False
            async with stage_sem:
                q_meta = (f.get("analysis") or {}).get("quality") or {}
                known_luma = q_meta.get("mean_luma")
                # Zero-cost pre-filter: skip decoding 48 MP HEICs in Python when frame is already well-lit
                frame_maybe_dim = (known_luma is None) or (float(known_luma) < 92.0)
                if engine in ("realitykit", "hypermesh", "auto"):
                    res = await asyncio.to_thread(
                        stage_frame_for_recon,
                        src,
                        stage_dir,
                        lens_profile=lens_profile,
                        max_dim=max_image_dim,
                        enhance_low_light=enhance_low_light,
                        enhance_shadows=enhance_shadows,
                        strip_apple_makernote=strip_apple_makernote,
                        frame_maybe_dim=frame_maybe_dim,
                    )
                    dst = res["staged_path"]
                    did_undist = bool(lens_profile)
                    did_enhance = bool(res.get("method") == "single_pass_fused" and enhance_low_light and frame_maybe_dim)
                    did_depth = bool(res.get("depth_staged"))
                else:
                    dst = stage_dir / f["filename"]
                    await asyncio.to_thread(_link_or_copy, src, dst)
                    did_depth = await asyncio.to_thread(_stage_depth_sidecar, src, stage_dir, turned_upright=False)
                staged_names[f["id"]] = dst.name
            staged_done += 1
            now = time.monotonic()
            if staged_done == total_stage or (now - last_stage_push) >= 0.35:
                last_stage_push = now
                frac = staged_done / total_stage
                _set_progress(0.02 + 0.09 * frac)
                job["stage_detail"] = f"Staging frames ({staged_done}/{total_stage})…"
                if 0 <= stage_log_idx < len(job["log"]):
                    job["log"][stage_log_idx] = f"Staging frames ({staged_done}/{total_stage})..."
                await push_job()
            return did_undist, did_enhance, did_depth

        stage_results = await asyncio.gather(*(_stage_one(f) for f in selected_frames))
        timings.t_stage_s = time.monotonic() - t_stage_start
        undist_count = sum(1 for u, _, _ in stage_results if u)
        enhance_count = sum(1 for _, e, _ in stage_results if e)
        has_any_depth_sidecar = any(d for _, _, d in stage_results)

        if undist_count > 0:
            job["log"].append(
                f"Applied calibrated lens distortion correction ({lens_profile.get('profile_name')}, RMS {lens_profile.get('rms_reproj_px')} px) to {undist_count} frames."
            )
            await push_job()
        if enhance_count > 0:
            job["log"].append(
                f"Applied geometry-preserving low-light/LAB-CLAHE texture recovery to {enhance_count} dim handheld frames."
            )
            await push_job()

        used_object_masking = False
        hypermesh_succeeded = False
        joint_frame_aruco_poses: Optional[Dict[str, Any]] = None
        precomputed_masks_dir: Optional[Path] = None
        eff_use_depth_sidecars = (not detect_aruco_mat) if use_depth_sidecars is None else bool(use_depth_sidecars)
        session_snapshot = await asyncio.to_thread(_load_session, session_id)
        eff_caps = engine_capabilities or EngineCapabilities(ready=True)
        eff_engine, route_note = resolve_effective_recon_engine(
            engine,
            engine_caps=eff_caps,
            session_data=session_snapshot,
            selected_frames=selected_frames,
        )
        if route_note:
            job["log"].append(route_note)
            await push_job()

        if eff_engine == "hypermesh":
            job["stage"] = "photogrammetry"
            job["stage_detail"] = None
            job["engine_stage"] = "hypermesh"
            job["engine"] = "hypermesh"
            _set_progress(0.14)
            t_hm_start = time.monotonic()
            try:
                verify_swift_engine_binary(SWIFT_ENGINE_BIN, ROOT_DIR, allow_test_scans_dir=SCANS_DIR)
                voxel_mm = _default_hypermesh_voxel_size_mm(detail, voxel_size_mm)
                poses_json_path = await asyncio.to_thread(
                    _build_and_write_hypermesh_poses_manifest,
                    stage_dir=stage_dir,
                    session_data=session_snapshot,
                    selected_frames=selected_frames,
                    staged_names=staged_names,
                    voxel_size_mm=voxel_mm,
                    lens_profile=lens_profile,
                )
                raw_live_mesh_out = raw_out / "hypermesh_live.osmb"
                if raw_out.is_symlink() or raw_live_mesh_out.is_symlink():
                    raise ValueError("Refusing symlink for hypermesh_live.osmb")
                live_mesh_out_path = ensure_within_dir(raw_out, raw_live_mesh_out)
                hm_cmd = [
                    str(SWIFT_ENGINE_BIN),
                    "--engine", "hypermesh",
                    "--input-dir", str(stage_dir),
                    "--output-dir", str(raw_out),
                    "--poses-json", str(poses_json_path),
                    "--voxel-size-mm", f"{voxel_mm:.3f}",
                    "--live-mesh-out", str(live_mesh_out_path),
                    "--vision-mask", "true",
                ]
                launch_hm_cmd = _wrap_recon_subprocess_cmd(hm_cmd, cpu_mode=cpu_mode)
                cpu_label = _RECON_CPU_MODE_LABELS.get(cpu_mode, cpu_mode)
                job["log"].append(
                    f"Launching Metal HyperMesh engine (voxel={voxel_mm:.3f} mm, cpu={cpu_mode} [{cpu_label}])..."
                )
                await push_job()

                hm_proc = await process_launcher.create_async_proc(
                    launch_hm_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=(os.name == "posix"),
                )
                hub.active_procs[session_id] = hm_proc
                if hm_proc.pid is not None:
                    heavy_job_runner.register_process(
                        f"recon_{session_id}",
                        int(hm_proc.pid),
                        cmd_hint=Path(launch_hm_cmd[0]).name if launch_hm_cmd else None,
                    )
                hm_errors: List[str] = []
                hm_completed = False
                try:
                    assert hm_proc.stdout is not None
                    while True:
                        if job.get("cancelled"):
                            raise asyncio.CancelledError()
                        try:
                            line = await asyncio.wait_for(hm_proc.stdout.readline(), timeout=4.0)
                        except asyncio.TimeoutError:
                            _update_elapsed()
                            if job.get("cancelled"):
                                raise asyncio.CancelledError() from None
                            await push_job()
                            continue
                        if not line:
                            break
                        _update_elapsed()
                        text = line.decode("utf-8", errors="replace").strip()
                        if not text:
                            continue
                        try:
                            ev = json.loads(text)
                        except Exception:
                            job["log"].append(text)
                            await push_job()
                            continue
                        etype = ev.get("event")
                        if etype == "progress":
                            frac = max(0.0, min(1.0, float(ev.get("fraction", 0.0))))
                            _set_progress(0.14 + 0.72 * frac)
                            await push_job()
                        elif etype in ("error", "failed"):
                            msg = str(ev.get("message") or "HyperMesh engine failed")
                            hm_errors.append(msg)
                            job["log"].append(f"HyperMesh error: {msg}")
                            await push_job()
                        elif etype in ("started", "artifact_ready", "completed", "notice"):
                            stage_ms = ev.get("stage_timings_ms") or ev.get("timings_ms")
                            if isinstance(stage_ms, dict):
                                for tk, tv in stage_ms.items():
                                    try:
                                        timings.engine_stage_timings_ms[str(tk)] = float(tv)
                                    except (TypeError, ValueError):
                                        pass
                            if etype == "completed" and not hm_errors:
                                hm_completed = True
                                _set_progress(0.86)
                                job["eta_seconds"] = 0.0
                            job["log"].append(json.dumps(ev))
                            await push_job()

                    hm_rc = await hm_proc.wait()
                    if job.get("cancelled"):
                        raise asyncio.CancelledError()
                    if hm_errors:
                        raise RuntimeError("; ".join(hm_errors)[:300])
                    if hm_rc != 0:
                        hm_err = (
                            (await hm_proc.stderr.read()).decode("utf-8", errors="replace").strip()
                            if hm_proc.stderr
                            else ""
                        )
                        raise RuntimeError(f"exited with code {hm_rc}" + (f": {hm_err[:240]}" if hm_err else ""))
                    # Normalize output mesh into raw_out/obj/ if written directly into raw_out/
                    obj_dir = raw_out / "obj"
                    has_mesh = obj_dir.is_dir() and any(
                        p.suffix.lower() in (".obj", ".ply", ".stl") for p in obj_dir.iterdir()
                    )
                    if not has_mesh:
                        root_meshes = [
                            p
                            for p in raw_out.iterdir()
                            if p.is_file() and p.suffix.lower() in (".obj", ".ply", ".stl")
                        ]
                        if root_meshes:
                            obj_dir.mkdir(parents=True, exist_ok=True)
                            for mfile in root_meshes:
                                await asyncio.to_thread(shutil.copy2, mfile, obj_dir / mfile.name)
                            has_mesh = True
                    if not hm_completed and not has_mesh:
                        raise RuntimeError("produced no output mesh")
                    # Post-HyperMesh silhouette coverage sanity gate (never accept collapsed floating specks!)
                    sil_dir = raw_out / "silhouette_samples"
                    if obj_dir.is_dir() and not sil_dir.is_symlink() and sil_dir.is_dir():
                        cand_meshes = sorted(
                            [p for p in obj_dir.iterdir() if p.is_file() and p.suffix.lower() in (".stl", ".obj", ".ply")],
                            key=lambda p: (0 if p.name == "hypermesh_mm.stl" else 1, p.name),
                        )
                        if cand_meshes:
                            hypermesh_poses = importlib.import_module("backend.hypermesh_poses")
                            sil_fn = getattr(hypermesh_poses, "evaluate_hypermesh_silhouette_coverage", None)
                            if callable(sil_fn):
                                sil_res = await asyncio.to_thread(
                                    sil_fn,
                                    cand_meshes[0],
                                    poses_json_path,
                                    sil_dir,
                                    min_median_coverage=0.85,
                                )
                                if isinstance(sil_res, dict):
                                    med_pct = float(sil_res.get("median_coverage") or 0.0) * 100.0
                                    views_chk = int(sil_res.get("views_checked") or 0)
                                    job["log"].append(
                                        f"HyperMesh silhouette coverage check: median {med_pct:.1f}% across {views_chk} views (gate >= 85.0%)."
                                    )
                                    if not sil_res.get("passed", False):
                                        raise RuntimeError(
                                            f"silhouette coverage gate failed (median {med_pct:.1f}% < 85.0% across {views_chk} views)"
                                        )
                    hypermesh_succeeded = True
                    timings.t_recon_s = time.monotonic() - t_hm_start
                finally:
                    hub.active_procs.pop(session_id, None)
            except asyncio.CancelledError:
                raise
            except Exception as hm_exc:
                job["log"].append(
                    f"HyperMesh failed ({hm_exc}) — falling back cleanly to RealityKit (standard geometry preset)..."
                )
                await asyncio.to_thread(shutil.rmtree, raw_out, True)
                raw_out.mkdir(parents=True, exist_ok=True)
                eff_engine = "realitykit"
                job["engine"] = "realitykit"
                rig_pose_cnt = sum(
                    1
                    for f in selected_frames
                    if isinstance(f.get("rig_pose"), dict) and f["rig_pose"].get("turntable_deg") is not None
                )
                if rig_pose_cnt >= 6:
                    object_masking = True
                    if eff_caps.vision_masking:
                        vision_mask = True
                await push_job()

        if hypermesh_succeeded:
            pass
        elif eff_engine == "colmap":
            job["stage"] = "colmap"
            job["stage_detail"] = None
            job["engine_stage"] = "colmap"
            _set_progress(0.15)
            job["log"].append("Running local COLMAP Metrology Pro pipeline (calibrated intrinsics + PatchMatch + Screened Poisson)...")
            await push_job()

            def _track_colmap_proc(p: Any) -> None:
                if p is None:
                    hub.active_procs.pop(session_id, None)
                else:
                    hub.active_procs[session_id] = p

            colmap_res = await asyncio.to_thread(
                run_colmap_metrology_pipeline,
                stage_dir,
                raw_out / "colmap",
                lens_profile=lens_profile,
                cancel_check=lambda: bool(job.get("cancelled")),
                on_proc_change=_track_colmap_proc,
            )
            (raw_out / "obj").mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(shutil.copy2, colmap_res["mesh_path"], raw_out / "obj" / "colmap_mesh.ply")
            _set_progress(0.85)
            job["log"].append(f"COLMAP dense mesh complete: {colmap_res['mesh_path']}")
            await push_job()
        else:
            # Run Apple Silicon PhotogrammetrySession CLI with turntable-safe retry ladder:
            # unordered masked -> Vision ANE mask -> (handheld only) unmasked background tracking.
            job["stage"] = "photogrammetry"
            job["stage_detail"] = None
            job["engine_stage"] = "photogrammetry"
            _set_progress(0.12)
            cpu_label = _RECON_CPU_MODE_LABELS.get(cpu_mode, cpu_mode)
            dim_note = f", max_dim={max_image_dim}px" if max_image_dim > 0 else ", native res"

            eff_caps = engine_capabilities or EngineCapabilities(ready=True)
            rig_pose_frames = sum(
                1
                for f in selected_frames
                if isinstance(f.get("rig_pose"), dict) and f["rig_pose"].get("turntable_deg") is not None
            )
            is_rig_turntable = rig_pose_frames >= 6

            rk_input_dir = stage_dir
            # On ArUco-mat scans without explicit Vision masking or hard cylinder masks, composite
            # soft Gaussian exterior bokeh so RealityKit `--masking false --detail full` suppresses
            # static room clutter while eliminating hard-stencil back-dome breakthrough holes.
            supports_precomp_masks = bool(eff_caps.abi >= 2 or eff_caps.custom_detail_supported)
            cached_joint_res: Optional[Dict[str, Any]] = None
            if detect_aruco_mat and background_blur_mask and not object_masking and not vision_mask:
                preset_cur = session_snapshot.get("mat_preset") or "standard"
                p_scale_cur = float(session_snapshot.get("printer_scale_factor") or 1.0)
                joint_res = await asyncio.to_thread(
                    solve_session_joint_aruco_poses,
                    selected_frames,
                    sdir / "frames",
                    preset_name=preset_cur,
                    printer_scale_factor=p_scale_cur,
                    max_workers=stage_workers,
                )
                cached_joint_res = joint_res
                if joint_res.get("ok"):
                    poses_orig = joint_res["poses_by_filename"]
                    staged_name_by_orig = {
                        str(f["filename"]): staged_names.get(f.get("id", ""), str(f["filename"]))
                        for f in selected_frames
                        if f.get("filename")
                    }
                    joint_frame_aruco_poses = {}
                    for orig_n, st_n in staged_name_by_orig.items():
                        p_obj = poses_orig.get(orig_n)
                        if isinstance(p_obj, dict) and p_obj.get("pose_valid"):
                            joint_frame_aruco_poses[st_n] = p_obj
                    blur_dir = sdir / ("recon_input_blurbg_pass2" if is_pass2 else "recon_input_blurbg")
                    if not blur_dir.is_symlink():
                        blur_res = await asyncio.to_thread(
                            composite_blurred_exterior_frames,
                            poses_orig,
                            staged_name_by_orig,
                            stage_dir,
                            blur_dir,
                            preset_name=preset_cur,
                            printer_scale_factor=p_scale_cur,
                            blur_sigma_px=45.0,
                            feather_px=12.0,
                            max_workers=stage_workers,
                        )
                        if blur_res.get("ok") and not blur_dir.is_symlink():
                            rk_input_dir = blur_dir
                            job["log"].append(
                                f"Composited soft-bokeh exterior background on "
                                f"{blur_res['composited_frames']}/{blur_res['expected_frames']} frames "
                                f"(sharp={blur_res['median_sharp_frac']*100:.1f}%, "
                                f"joint_rms={joint_res['joint_rms_px']:.2f}px, {blur_res['elapsed_s']:.2f}s)."
                            )
                            await push_job()
                        else:
                            object_masking = True
                            if eff_caps.vision_masking and is_rig_turntable:
                                vision_mask = True
                            job["log"].append(
                                "Soft-bokeh exterior compositing coverage insufficient — falling back safely to masked tracking."
                            )
                            await push_job()
                    else:
                        object_masking = True
                        if eff_caps.vision_masking and is_rig_turntable:
                            vision_mask = True
                        job["log"].append(
                            "Refusing symlinked recon_input_blurbg directory — falling back safely to masked tracking."
                        )
                        await push_job()
                else:
                    object_masking = True
                    if eff_caps.vision_masking and is_rig_turntable:
                        vision_mask = True
                    job["log"].append(
                        f"Session-joint ArUco refinement unavailable ({joint_res.get('reason')}) — falling back safely to masked tracking."
                    )
                    await push_job()

            # On ArUco-mat scans without explicit Vision masking, solve session-joint bounded
            # (k1,k2,k3) poses and generate 2-tier 3D platter+part cylinder masks so static room
            # clutter is excluded while 100% of rotating platter anchors stay intact.
            if detect_aruco_mat and object_masking and not vision_mask:
                preset_cur = session_snapshot.get("mat_preset") or "standard"
                p_scale_cur = float(session_snapshot.get("printer_scale_factor") or 1.0)
                if cached_joint_res is not None:
                    joint_res = cached_joint_res
                else:
                    joint_res = await asyncio.to_thread(
                        solve_session_joint_aruco_poses,
                        selected_frames,
                        sdir / "frames",
                        preset_name=preset_cur,
                        printer_scale_factor=p_scale_cur,
                        max_workers=stage_workers,
                    )
                if joint_res.get("ok"):
                    poses_orig = joint_res["poses_by_filename"]
                    staged_name_by_orig = {
                        str(f["filename"]): staged_names.get(f.get("id", ""), str(f["filename"]))
                        for f in selected_frames
                        if f.get("filename")
                    }
                    joint_frame_aruco_poses = {}
                    for orig_n, st_n in staged_name_by_orig.items():
                        p_obj = poses_orig.get(orig_n)
                        if isinstance(p_obj, dict) and p_obj.get("pose_valid"):
                            joint_frame_aruco_poses[st_n] = p_obj
                    if supports_precomp_masks:
                        raw_masks_dir = sdir / ("recon_masks_pass2" if is_pass2 else "recon_masks")
                        if not raw_masks_dir.is_symlink():
                            mask_res = await asyncio.to_thread(
                                generate_platter_cylinder_masks,
                                poses_orig,
                                staged_name_by_orig,
                                raw_masks_dir,
                                preset_name=preset_cur,
                                printer_scale_factor=p_scale_cur,
                            )
                            if mask_res.get("ok") and not raw_masks_dir.is_symlink():
                                precomputed_masks_dir = raw_masks_dir
                                job["log"].append(
                                    f"Generated {mask_res['masks_written']}/{mask_res['expected_frames']} 3D platter+part masks "
                                    f"(fg={mask_res['median_fg_frac']*100:.1f}%, joint_rms={joint_res['joint_rms_px']:.2f}px, "
                                    f"{mask_res['elapsed_s']:.2f}s)."
                                )
                                await push_job()
                            elif eff_caps.vision_masking and is_rig_turntable:
                                vision_mask = True
                                job["log"].append(
                                    "3D platter+part mask coverage insufficient — falling back cleanly to Vision ANE masking."
                                )
                                await push_job()
                elif eff_caps.vision_masking and is_rig_turntable:
                    vision_mask = True
                    job["log"].append(
                        f"Session-joint ArUco refinement unavailable ({joint_res.get('reason')}) — falling back cleanly to Vision ANE masking."
                    )
                    await push_job()

            attempts = _build_realitykit_attempt_plan(
                object_masking=object_masking,
                vision_mask=vision_mask,
                ordering=ordering,
                sensitivity=sensitivity,
                detect_aruco_mat=detect_aruco_mat,
                vision_masking_supported=bool(eff_caps.vision_masking),
                is_rig_turntable=is_rig_turntable,
            )

            t_recon_start = time.monotonic()
            rk_poses_path = raw_out / "rk_poses.json"
            rk_checkpoint_dir = raw_out / "checkpoints"
            job.setdefault("boxed_raw_used", False)
            job.setdefault("bbox_summary", None)
            job.setdefault("boxed_raw_fallback_reason", None)

            wants_boxed_raw = bool(job.get("boxed_raw_requested"))
            rk_bbox_path: Optional[Path] = None
            p1_poses_path: Optional[Path] = None
            rk_bbox_summary: Optional[Dict[str, Any]] = None
            pass1_ran = False
            if wants_boxed_raw and attempts:
                caps_raw = eff_caps.raw if isinstance(eff_caps.raw, dict) else {}
                supports_boxed_raw = bool(
                    (eff_caps.abi >= 2 or eff_caps.custom_detail_supported)
                    and eff_caps.export_poses_supported
                    and caps_raw.get("poses_only_supported") is not False
                    and caps_raw.get("bbox_json_supported") is not False
                )
                if not supports_boxed_raw:
                    job["boxed_raw_fallback_reason"] = "engine_unsupported"
                    job["log"].append(
                        "2-pass boxed `.raw` skipped (engine lacks poses-only/bbox-json support); using unboxed `.raw`."
                    )
                    await push_job()
                else:
                    from backend.recon_engine.boxed_raw import (
                        build_and_write_bbox_json,
                        collect_rig_camera_poses_mm,
                    )

                    ref_aruco_poses: Dict[str, Any] = {}
                    if joint_frame_aruco_poses:
                        ref_aruco_poses = dict(joint_frame_aruco_poses)
                    else:
                        for f in selected_frames:
                            pose_obj = (f.get("analysis") or {}).get("pose")
                            if isinstance(pose_obj, dict) and pose_obj.get("pose_valid"):
                                fname = staged_names.get(f.get("id", ""), f.get("filename", ""))
                                if fname:
                                    ref_aruco_poses[fname] = pose_obj
                    ref_rig_poses: Dict[str, Any] = {}
                    if len(ref_aruco_poses) < 4:
                        rig_cal_p1 = session_snapshot.get("rig_calibration") or _load_global_rig_calibration()
                        ref_rig_poses = collect_rig_camera_poses_mm(selected_frames, staged_names, rig_cal_p1)

                    if len(ref_aruco_poses) < 4 and len(ref_rig_poses) < 4:
                        job["boxed_raw_fallback_reason"] = "no_reference_poses"
                        job["log"].append(
                            "2-pass boxed `.raw` skipped (need >=4 ArUco or calibrated rig poses for OBB); using unboxed `.raw`."
                        )
                        await push_job()
                    else:
                        p1_masking, p1_vision_mask, p1_ordering, p1_sens, _ = attempts[0]
                        p1_use_precomp = bool(
                            p1_masking
                            and not p1_vision_mask
                            and precomputed_masks_dir is not None
                            and not precomputed_masks_dir.is_symlink()
                        )
                        p1_poses_path = raw_out / "pass1_rk_poses.json"
                        p1_pc_path = raw_out / "pass1_point_cloud.json"
                        p1_bbox_target = raw_out / "rk_bbox.json"
                        raw_out.mkdir(parents=True, exist_ok=True)
                        p1_cmd = [
                            str(SWIFT_ENGINE_BIN),
                            "--input-dir", str(rk_input_dir if not p1_masking else stage_dir),
                            "--output-dir", str(raw_out),
                            "--detail", "raw",
                            "--sensitivity", p1_sens,
                            "--ordering", p1_ordering,
                            "--masking", "true" if p1_masking else "false",
                            "--vision-mask", "true" if (p1_vision_mask and p1_masking) else "false",
                            "--poses-only",
                            "--export-poses", str(p1_poses_path),
                            "--point-cloud-out", str(p1_pc_path),
                        ]
                        if p1_use_precomp and precomputed_masks_dir is not None:
                            p1_cmd.extend(["--precomputed-masks-dir", str(precomputed_masks_dir)])
                        if max_image_dim > 0:
                            p1_cmd.extend(["--max-image-dim", str(max_image_dim)])
                        if eff_use_depth_sidecars and has_any_depth_sidecar:
                            p1_cmd.append("--use-depth-sidecars")
                        if eff_caps.checkpoint_supported:
                            rk_checkpoint_dir.mkdir(parents=True, exist_ok=True)
                            p1_cmd.extend(["--checkpoint-dir", str(rk_checkpoint_dir)])

                        job["log"].append(
                            f"Pass 1/2 (boxed `.raw`): solving fast `.poses` + `.pointCloud` to fit platter-aligned OBB{dim_note}..."
                        )
                        await push_job()
                        p1_launch_cmd = _wrap_recon_subprocess_cmd(p1_cmd, cpu_mode=cpu_mode)
                        p1_proc = await process_launcher.create_async_proc(
                            p1_launch_cmd,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            start_new_session=(os.name == "posix"),
                        )
                        hub.active_procs[session_id] = p1_proc
                        if p1_proc.pid is not None:
                            heavy_job_runner.register_process(
                                f"recon_{session_id}",
                                int(p1_proc.pid),
                                cmd_hint=Path(p1_launch_cmd[0]).name if p1_launch_cmd else None,
                            )
                        p1_stall_s = max(10.0, float(os.environ.get("ORBITSCAN_RECON_STALL_TIMEOUT_S", "300")))
                        p1_last_ev = time.monotonic()
                        p1_errors: List[str] = []
                        try:
                            assert p1_proc.stdout is not None
                            while True:
                                if job.get("cancelled"):
                                    raise asyncio.CancelledError()
                                try:
                                    p1_line = await asyncio.wait_for(p1_proc.stdout.readline(), timeout=4.0)
                                except asyncio.TimeoutError:
                                    _update_elapsed()
                                    if job.get("cancelled"):
                                        raise asyncio.CancelledError() from None
                                    if (time.monotonic() - p1_last_ev) >= p1_stall_s:
                                        if p1_proc.returncode is None:
                                            try:
                                                p1_proc.terminate()
                                            except ProcessLookupError:
                                                pass
                                            try:
                                                await asyncio.wait_for(p1_proc.wait(), timeout=2.0)
                                            except asyncio.TimeoutError:
                                                try:
                                                    p1_proc.kill()
                                                except ProcessLookupError:
                                                    pass
                                                await p1_proc.wait()
                                        p1_errors.append("pass1_stalled")
                                        break
                                    await push_job()
                                    continue
                                if not p1_line:
                                    break
                                p1_last_ev = time.monotonic()
                                _update_elapsed()
                                p1_txt = p1_line.decode("utf-8", errors="replace").strip()
                                if not p1_txt:
                                    continue
                                try:
                                    p1_ev = json.loads(p1_txt)
                                except Exception:
                                    continue
                                p1_type = p1_ev.get("event")
                                if p1_type == "progress":
                                    frac = max(0.0, min(1.0, float(p1_ev.get("fraction", 0.0))))
                                    _set_progress(0.12 + 0.12 * frac)
                                    await push_job()
                                elif p1_type in ("error", "failed"):
                                    p1_errors.append(str(p1_ev.get("message") or "pass1_error"))
                            p1_rc = await p1_proc.wait()
                            if job.get("cancelled"):
                                raise asyncio.CancelledError()
                        finally:
                            hub.active_procs.pop(session_id, None)

                        pass1_ran = True
                        if p1_rc == 0 and not p1_errors and p1_poses_path.is_file() and p1_pc_path.is_file():
                            written_bbox, bbox_diag = await asyncio.to_thread(
                                build_and_write_bbox_json,
                                p1_poses_path,
                                p1_bbox_target,
                                point_cloud_path=p1_pc_path,
                                frame_aruco_poses=ref_aruco_poses or None,
                                rig_camera_poses_mm=ref_rig_poses or None,
                                preset_name=session_snapshot.get("mat_preset") or "standard",
                                printer_scale_factor=float(session_snapshot.get("printer_scale_factor") or 1.0),
                                z_floor_clearance_mm=-10.0 if detect_aruco_mat else 0.5,
                            )
                            if written_bbox is not None:
                                rk_bbox_path = written_bbox
                                rk_bbox_summary = bbox_diag.get("summary")
                                job["bbox_summary"] = rk_bbox_summary
                                ext_mm = (rk_bbox_summary or {}).get("mat_bounds_mm", {}).get("extent_mm") or []
                                ext_note = f" ({ext_mm[0]:.1f}×{ext_mm[1]:.1f}×{ext_mm[2]:.1f} mm)" if len(ext_mm) == 3 else ""
                                job["log"].append(
                                    f"Pass 1/2 fitted platter-aligned OBB{ext_note} "
                                    f"(Sim3 RMS={(rk_bbox_summary or {}).get('sim3_rms_mm')} mm, "
                                    f"pts={(rk_bbox_summary or {}).get('part_point_count')}); launching Pass 2/2 boxed `.raw`."
                                )
                                await push_job()
                            else:
                                job["boxed_raw_fallback_reason"] = str(bbox_diag.get("reason") or "obb_failed")
                                job["log"].append(
                                    f"Pass 1/2 OBB could not reach high confidence ({job['boxed_raw_fallback_reason']}) — "
                                    "falling back cleanly to unboxed `.raw`."
                                )
                                await push_job()
                        else:
                            job["boxed_raw_fallback_reason"] = (
                                p1_errors[0][:120] if p1_errors else f"pass1_failed_rc_{p1_rc}"
                            )
                            job["log"].append(
                                f"Pass 1/2 poses/point-cloud failed ({job['boxed_raw_fallback_reason']}) — "
                                "falling back cleanly to unboxed `.raw`."
                            )
                            await push_job()

            effective_attempts: List[tuple[bool, bool, str, str, str, Optional[Path]]] = []
            for idx_a, att in enumerate(attempts):
                if idx_a == 0 and rk_bbox_path is not None:
                    effective_attempts.append((att[0], att[1], att[2], att[3], att[4], rk_bbox_path))
                    effective_attempts.append(
                        (
                            att[0],
                            att[1],
                            att[2],
                            att[3],
                            "Boxed `.raw` Pass 2 failed — retrying unboxed `.raw` cleanly...",
                            None,
                        )
                    )
                else:
                    effective_attempts.append((att[0], att[1], att[2], att[3], att[4], None))

            last_rk_error: Optional[RuntimeError] = None
            for attempt_idx, (cur_masking, cur_vision_mask, cur_ordering, cur_sens, retry_msg, cur_bbox_path) in enumerate(effective_attempts):
                if attempt_idx > 0:
                    if rk_bbox_path is not None and cur_bbox_path is None and job.get("boxed_raw_fallback_reason") is None:
                        job["boxed_raw_fallback_reason"] = "pass2_bbox_failed"
                    job["boxed_raw_used"] = False
                    job["log"].append(retry_msg)
                    await asyncio.to_thread(shutil.rmtree, raw_out, True)
                    raw_out.mkdir(parents=True, exist_ok=True)
                    await push_job()

                use_precomp_this_attempt = bool(
                    cur_masking and not cur_vision_mask and precomputed_masks_dir is not None and not precomputed_masks_dir.is_symlink()
                )
                use_blurbg_this_attempt = bool(
                    not cur_masking and not cur_vision_mask and rk_input_dir != stage_dir and not rk_input_dir.is_symlink()
                )
                boxed_note = ", boxed_obb=on" if cur_bbox_path is not None else ""
                job["log"].append(
                    f"Launching Apple Silicon RealityKit engine (detail={detail}, sensitivity={cur_sens}, "
                    f"ordering={cur_ordering}, masking={'on' if cur_masking else 'off'}"
                    f"{', blur_bg=on' if use_blurbg_this_attempt else (', platter_mask=on' if use_precomp_this_attempt else (', vision_mask=on' if (cur_vision_mask and cur_masking) else ''))}"
                    f"{boxed_note}"
                    f"{f', max_polys={max_polys:,}' if (detail == 'custom' or cad_fast or cur_bbox_path is not None) else ''}"
                    f"{dim_note}, cpu={cpu_mode} [{cpu_label}])..."
                )
                await push_job()

                cmd = [
                    str(SWIFT_ENGINE_BIN),
                    "--input-dir", str(rk_input_dir if not cur_masking else stage_dir),
                    "--output-dir", str(raw_out),
                    "--detail", detail,
                    "--sensitivity", cur_sens,
                    "--ordering", cur_ordering,
                    "--masking", "true" if cur_masking else "false",
                    "--vision-mask", "true" if (cur_vision_mask and cur_masking) else "false",
                ]
                if cur_bbox_path is not None:
                    cmd.extend(["--bbox-json", str(cur_bbox_path)])
                if use_precomp_this_attempt and precomputed_masks_dir is not None:
                    cmd.extend(["--precomputed-masks-dir", str(precomputed_masks_dir)])
                if max_image_dim > 0:
                    cmd.extend(["--max-image-dim", str(max_image_dim)])
                if eff_use_depth_sidecars and has_any_depth_sidecar:
                    cmd.append("--use-depth-sidecars")
                if export_usdz:
                    cmd.append("--export-usdz")
                # ABI v2 / custom-detail fast flags (never sent to ABI v1 binaries or legacy mocks)
                if eff_caps.abi >= 2 or eff_caps.custom_detail_supported:
                    if cad_fast and eff_caps.cad_fast_supported and cur_bbox_path is None:
                        cmd.append("--cad-fast")
                    if max_polys > 0:
                        cmd.extend(["--max-polys", str(max_polys)])
                    if eff_caps.checkpoint_supported:
                        rk_checkpoint_dir.mkdir(parents=True, exist_ok=True)
                        cmd.extend(["--checkpoint-dir", str(rk_checkpoint_dir)])
                    if eff_caps.export_poses_supported:
                        cmd.extend(["--export-poses", str(rk_poses_path)])
                launch_cmd = _wrap_recon_subprocess_cmd(cmd, cpu_mode=cpu_mode)

                proc = await process_launcher.create_async_proc(
                    launch_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=(os.name == "posix"),
                )
                hub.active_procs[session_id] = proc
                if proc.pid is not None:
                    heavy_job_runner.register_process(
                        f"recon_{session_id}",
                        int(proc.pid),
                        cmd_hint=Path(launch_cmd[0]).name if launch_cmd else None,
                    )
                stall_timeout_s = max(10.0, float(os.environ.get("ORBITSCAN_RECON_STALL_TIMEOUT_S", "300")))
                last_event_at = time.monotonic()
                engine_completed = False
                terminated_after_complete = False
                engine_errors: List[str] = []
                non_json_lines: List[str] = []
                invalid_sample_notes: List[str] = []
                artifact_ready_count = 0

                try:
                    assert proc.stdout is not None
                    while True:
                        if job.get("cancelled"):
                            raise asyncio.CancelledError()
                        try:
                            line = await asyncio.wait_for(proc.stdout.readline(), timeout=4.0)
                        except asyncio.TimeoutError:
                            _update_elapsed()
                            if job.get("cancelled"):
                                raise asyncio.CancelledError() from None
                            if engine_completed and not engine_errors:
                                job["log"].append("Engine finished outputs; proceeding to metrology.")
                                await push_job()
                                if proc.returncode is None:
                                    terminated_after_complete = True
                                    try:
                                        proc.terminate()
                                    except ProcessLookupError:
                                        pass
                                    try:
                                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                                    except asyncio.TimeoutError:
                                        try:
                                            proc.kill()
                                        except ProcessLookupError:
                                            pass
                                        await proc.wait()
                                break
                            if (time.monotonic() - last_event_at) >= stall_timeout_s:
                                if proc.returncode is None:
                                    try:
                                        proc.terminate()
                                    except ProcessLookupError:
                                        pass
                                    try:
                                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                                    except asyncio.TimeoutError:
                                        try:
                                            proc.kill()
                                        except ProcessLookupError:
                                            pass
                                        await proc.wait()
                                raise RuntimeError(
                                    "Photogrammetry stalled — retry with 'Reduced/Medium' detail or capture more overlapping angles."
                                ) from None
                            await push_job()
                            continue

                        if not line:
                            break
                        last_event_at = time.monotonic()
                        _update_elapsed()
                        text = line.decode("utf-8", errors="replace").strip()
                        if not text:
                            continue
                        try:
                            ev = json.loads(text)
                        except Exception:
                            non_json_lines.append(text)
                            job["log"].append(text)
                            await push_job()
                            continue

                        etype = ev.get("event")
                        if etype == "invalid_sample":
                            reason = str(ev.get("reason") or "invalid sample")
                            invalid_sample_notes.append(reason)
                            job["log"].append(f"Invalid sample ({ev.get('id', '?')}): {reason}")
                            await push_job()
                            continue
                        if etype == "progress":
                            frac = max(0.0, min(1.0, float(ev.get("fraction", 0.0))))
                            prog_base = 0.24 if pass1_ran else 0.12
                            _set_progress(prog_base + (0.85 - prog_base) * frac)
                            await push_job()
                        elif etype == "progress_info":
                            eta_val = ev.get("eta_seconds")
                            if eta_val is None:
                                eta_val = ev.get("estimatedRemainingSeconds")
                            if eta_val is not None:
                                try:
                                    job["eta_seconds"] = round(max(0.0, float(eta_val)), 1)
                                except (TypeError, ValueError):
                                    pass
                            eng_stage = ev.get("stage") or ev.get("processing_stage") or ev.get("engine_stage")
                            if eng_stage:
                                job["engine_stage"] = str(eng_stage)
                            await push_job()
                        elif etype in ("error", "failed"):
                            msg = str(ev.get("message") or "Photogrammetry engine failed")
                            engine_errors.append(msg)
                            job["log"].append(f"Engine error: {msg}")
                            await push_job()
                        elif etype in ("started", "artifact_ready", "completed", "notice"):
                            if etype == "artifact_ready":
                                artifact_ready_count += 1
                            stage_ms = ev.get("stage_timings_ms") or ev.get("timings_ms")
                            if isinstance(stage_ms, dict):
                                for tk, tv in stage_ms.items():
                                    try:
                                        timings.engine_stage_timings_ms[str(tk)] = float(tv)
                                    except (TypeError, ValueError):
                                        pass
                            if etype == "completed" and not engine_errors:
                                engine_completed = True
                                _set_progress(0.86)
                                job["eta_seconds"] = 0.0
                            job["log"].append(json.dumps(ev))
                            await push_job()

                    rc = await proc.wait()
                    if job.get("cancelled"):
                        raise asyncio.CancelledError()
                    if engine_errors:
                        raise RuntimeError(f"RealityKit engine reported error: {'; '.join(engine_errors)[:400]}")
                    if rc != 0 and not terminated_after_complete:
                        err_txt = (
                            (await proc.stderr.read()).decode("utf-8", errors="replace").strip()
                            if proc.stderr
                            else ""
                        )
                        cause_parts: List[str] = []
                        if err_txt:
                            cause_parts.append(err_txt[:400])
                        if not cause_parts and non_json_lines:
                            cause_parts.append(" | ".join(non_json_lines[-3:])[:320])
                        if invalid_sample_notes:
                            cause_parts.append(
                                f"{len(invalid_sample_notes)} invalid sample(s): {'; '.join(invalid_sample_notes[:3])[:220]}"
                            )
                        if not cause_parts:
                            cause_parts.append(
                                "RealityKit did not report stderr details (check Apple Silicon GPU support, photo sharpness/overlap, or try Balanced/Medium detail)"
                            )
                        raise RuntimeError(f"RealityKit engine exited with code {rc}: {'; '.join(cause_parts)}")
                    has_raw_obj = any((raw_out / "obj").glob("*.obj")) if (raw_out / "obj").is_dir() else False
                    if not engine_completed and artifact_ready_count == 0 and not has_raw_obj:
                        raise RuntimeError("RealityKit engine exited without producing a reconstructed mesh.")
                    if cur_bbox_path is not None and p1_poses_path is not None:
                        from backend.recon_engine.boxed_raw import verify_pass2_boxed_raw_alignment

                        drift_check = await asyncio.to_thread(
                            verify_pass2_boxed_raw_alignment,
                            p1_poses_path,
                            rk_poses_path,
                            rk_bbox_summary,
                            max_drift_mm=15.0,
                        )
                        if not drift_check.get("ok"):
                            drift_reason = str(drift_check.get("reason") or "pass2_frame_drift")
                            job["boxed_raw_fallback_reason"] = drift_reason
                            job["boxed_raw_used"] = False
                            job["log"].append(
                                f"Pass 2/2 boxed `.raw` alignment drift detected ({drift_reason}) — "
                                "retrying cleanly with unboxed `.raw`."
                            )
                            raise RuntimeError(f"Boxed .raw Pass-2 frame drift: {drift_reason}")
                    last_rk_error = None
                    used_object_masking = bool(cur_masking)
                    job["boxed_raw_used"] = bool(cur_bbox_path is not None)
                    if cur_bbox_path is not None:
                        job["bbox_summary"] = rk_bbox_summary
                        job["boxed_raw_fallback_reason"] = None
                    break
                except RuntimeError as rk_exc:
                    last_rk_error = rk_exc
                    if attempt_idx + 1 >= len(effective_attempts):
                        raise
                finally:
                    hub.active_procs.pop(session_id, None)

            if last_rk_error is not None:
                raise last_rk_error
            timings.t_recon_s = time.monotonic() - t_recon_start

        if job.get("cancelled"):
            raise asyncio.CancelledError()

        # Step 2: Ortho Top-Down Mesh ArUco Metrology & CAD STL/OBJ Export!
        t_post_start = time.monotonic()
        job["stage"] = "metrology"
        job["engine_stage"] = "metrology"
        _set_progress(0.88)
        job["log"].append("Running RANSAC plane leveling, Ortho-Mesh ArUco millimeter metrology, and turntable cropping...")
        await push_job()

        data = _load_session(session_id)
        cal_kwargs: Dict[str, Any] = {
            "preset_name": data.get("mat_preset", "standard"),
            "printer_scale_factor": float(data.get("printer_scale_factor", 1.0)),
            "z_crop_mm": z_crop_mm,
            "detect_aruco_mat": detect_aruco_mat,
            "preserve_y_up": (eff_engine == "realitykit" and used_object_masking),
        }
        try:
            cal_sig = inspect.signature(calibrate_and_export_mesh).parameters
        except (TypeError, ValueError):
            cal_sig = {}
        if "already_calibrated_mm" in cal_sig and hypermesh_succeeded:
            cal_kwargs["already_calibrated_mm"] = True
        poses_cand = raw_out / "rk_poses.json"
        if "rk_poses_path" in cal_sig:
            cal_kwargs["rk_poses_path"] = poses_cand if poses_cand.is_file() else None
        if "frame_aruco_poses" in cal_sig:
            if joint_frame_aruco_poses:
                cal_kwargs["frame_aruco_poses"] = joint_frame_aruco_poses
            else:
                frame_aruco_poses: Dict[str, Any] = {}
                for f in selected_frames:
                    pose_obj = (f.get("analysis") or {}).get("pose")
                    if isinstance(pose_obj, dict) and pose_obj.get("pose_valid"):
                        fname = staged_names.get(f.get("id", ""), f.get("filename", ""))
                        if fname:
                            frame_aruco_poses[fname] = pose_obj
                cal_kwargs["frame_aruco_poses"] = frame_aruco_poses
        if (
            eff_engine == "realitykit"
            and poses_cand.is_file()
            and "rig_camera_poses_mm" in cal_sig
        ):
            valid_rig_frames: List[tuple[Dict[str, Any], float, float]] = []
            for f in selected_frames:
                rp = f.get("rig_pose")
                if not isinstance(rp, dict):
                    continue
                tt_raw = rp.get("turntable_deg")
                arm_raw = rp.get("arm_deg")
                if tt_raw is None or arm_raw is None or isinstance(tt_raw, bool) or isinstance(arm_raw, bool):
                    continue
                try:
                    tt_v = float(tt_raw)
                    arm_v = float(arm_raw)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(tt_v) and math.isfinite(arm_v):
                    valid_rig_frames.append((f, tt_v, arm_v))
            rig_cal = data.get("rig_calibration") or _load_global_rig_calibration()
            if (
                len(valid_rig_frames) >= 6
                and isinstance(rig_cal, dict)
                and rig_cal
                and rig_cal.get("valid") is not False
            ):
                try:
                    rk_mod = importlib.import_module("backend.rig_kinematics")
                    predict_fn = getattr(rk_mod, "predict_camera_pose", None)
                except ImportError:
                    predict_fn = None
                if callable(predict_fn):
                    import numpy as _np

                    rig_camera_poses_mm: Dict[str, Dict[str, List[float]]] = {}
                    for f, tt_v, arm_v in valid_rig_frames:
                        fname = staged_names.get(f.get("id", ""), f.get("filename", ""))
                        if not fname:
                            continue
                        try:
                            pred = predict_fn(rig_cal, tt_v, arm_v)
                            c_arr: Any = None
                            if isinstance(pred, dict):
                                if pred.get("camera_center_mm") is not None:
                                    c_arr = _np.asarray(pred["camera_center_mm"], dtype=_np.float64).reshape(3)
                                elif pred.get("T_mat_to_cam") is not None:
                                    t_mat = _np.asarray(pred["T_mat_to_cam"], dtype=_np.float64).reshape(4, 4)
                                    c_arr = -(t_mat[:3, :3].T @ t_mat[:3, 3])
                            elif isinstance(pred, tuple) and len(pred) == 2:
                                r_w2c = _np.asarray(pred[0], dtype=_np.float64).reshape(3, 3)
                                t_w2c = _np.asarray(pred[1], dtype=_np.float64).reshape(3)
                                c_arr = -(r_w2c.T @ t_w2c)
                            if c_arr is not None and bool(_np.all(_np.isfinite(c_arr))):
                                rig_camera_poses_mm[fname] = {"camera_center_mm": c_arr.tolist()}
                        except Exception:
                            continue
                    if len(rig_camera_poses_mm) >= 6:
                        cal_kwargs["rig_camera_poses_mm"] = rig_camera_poses_mm

        report = await asyncio.to_thread(
            calibrate_and_export_mesh,
            raw_out / "obj",
            staged_out,
            **cal_kwargs,
        )
        timings.t_post_s = time.monotonic() - t_post_start
        timings.t_total_s = time.monotonic() - t_pipeline_start
        timings.peak_rss_mb = max(timings.peak_rss_mb, _current_peak_rss_mb())
        job["timings"] = timings.to_dict()

        # Copy USDZ if generated
        raw_usdz = raw_out / "raw_model.usdz"
        if raw_usdz.exists():
            await asyncio.to_thread(shutil.copy2, raw_usdz, staged_out / "preview_model.usdz")
            report["outputs"]["usdz"] = str(final_out / "preview_model.usdz")

        # Auto-attach print-bed fit against current default 3D printer
        if report.get("dimensions_mm"):
            try:
                report["printer_fit"] = check_part_fit(report["dimensions_mm"])
            except ValueError:
                pass

        if is_pass2:
            if final_out.is_symlink() or staged_out.is_symlink():
                raise ValueError("Refusing symlink output directory during Pass 2 commit")

            def _commit_pass2_output() -> None:
                safe_final = ensure_within_dir(SCANS_DIR, final_out)
                safe_final.mkdir(parents=True, exist_ok=True)
                p2_stl_dst = safe_final / _PASS2_STL_NAME
                p2_rep_dst = safe_final / _PASS2_REPORT_NAME
                p2_ortho_src = staged_out / "ortho_metrology_debug.png"
                p2_ortho_dst = safe_final / _PASS2_ORTHO_NAME
                _atomic_copy_regular_file(
                    staged_out / "calibrated_part_mm.stl",
                    p2_stl_dst,
                    root_dir=SCANS_DIR,
                )
                outs = report.get("outputs")
                if isinstance(outs, dict):
                    outs["stl"] = str(p2_stl_dst)
                    outs["obj"] = None
                    outs["ply"] = None
                    outs["with_mat_obj"] = None
                    outs["usdz"] = None
                    if not p2_ortho_src.is_symlink() and p2_ortho_src.is_file():
                        _atomic_copy_regular_file(p2_ortho_src, p2_ortho_dst, root_dir=SCANS_DIR)
                        outs["ortho_debug_png"] = str(p2_ortho_dst)
                    else:
                        outs["ortho_debug_png"] = None
                _atomic_write_json_safe(p2_rep_dst, report, root_dir=SCANS_DIR)

            await asyncio.to_thread(_commit_pass2_output)
            await asyncio.to_thread(shutil.rmtree, staged_out, True)

            async with hub.session_lock(session_id):
                data = _load_session(session_id)
                fp = data.get("flip_pass") if isinstance(data.get("flip_pass"), dict) else {}
                fp.update(
                    {
                        "status": "stitching" if auto_stitch else "ready_to_stitch",
                        "pass2_stl": _PASS2_STL_NAME,
                        "pass2_metrology": report,
                        "error": None,
                    }
                )
                data["flip_pass"] = fp
                _sync_flip_pass_counts(data)
                data["reconstruction"] = job
                _save_session(session_id, data)

            if auto_stitch:
                job["stage"] = "stitching"
                job["engine_stage"] = "stitching"
                _set_progress(0.93)
                job["log"].append(
                    f"Pass 2 complete ({report['dimensions_mm']['x']} × {report['dimensions_mm']['y']} × "
                    f"{report['dimensions_mm']['z']} mm) — stitching Side 1 + Side 2 into 360° mesh..."
                )
                await push_job()
                try:
                    st_report = await _execute_same_project_stitch_unlocked(
                        session_id,
                        merge_mode=stitch_merge_mode,
                        flip_pass_b=True,
                        allow_scale=None,
                    )
                    job["dual_pass_stitch"] = st_report
                    job["status"] = "completed"
                    job["stage"] = "done"
                    job["engine_stage"] = "done"
                    job["eta_seconds"] = 0.0
                    _update_elapsed()
                    _set_progress(1.0)
                    job["log"].append(
                        f"360° stitch complete! ICP RMS ±{st_report.get('icp_rms_mm')} mm ({st_report.get('merge_method')})."
                    )
                except Exception as st_exc:
                    st_err = str(st_exc)[:400]
                    async with hub.session_lock(session_id):
                        data = _load_session(session_id)
                        fp = data.get("flip_pass") if isinstance(data.get("flip_pass"), dict) else {}
                        fp["status"] = "failed"
                        fp["error"] = st_err
                        data["flip_pass"] = fp
                        _save_session(session_id, data)
                    job["status"] = "completed"
                    job["stage"] = "done"
                    job["engine_stage"] = "done"
                    job["eta_seconds"] = 0.0
                    _update_elapsed()
                    _set_progress(1.0)
                    job["log"].append(
                        f"Pass 2 model saved ({_PASS2_STL_NAME}), but auto-stitch failed: {st_err}. Retry stitching from the Side 2 bar."
                    )
            else:
                job["status"] = "completed"
                job["stage"] = "done"
                job["engine_stage"] = "done"
                job["eta_seconds"] = 0.0
                _update_elapsed()
                _set_progress(1.0)
                job["log"].append(
                    f"Pass 2 flipped model ready ({report['dimensions_mm']['x']} × {report['dimensions_mm']['y']} × "
                    f"{report['dimensions_mm']['z']} mm). Ready to stitch!"
                )

            async with hub.session_lock(session_id):
                data = _load_session(session_id)
                data["reconstruction"] = job
                _save_session(session_id, data)
            await hub.broadcast(session_id, {"type": "session_updated", "session": data})
            await hub.broadcast(
                session_id,
                {
                    "type": "reconstruction_complete",
                    "job": job,
                    "metrology": data.get("metrology"),
                    "pass2_metrology": report,
                    "dual_pass_stitch": job.get("dual_pass_stitch"),
                },
            )
            return

        # Atomically promote staged_out -> final_out ONLY now that reconstruction & metrology succeeded (H4)
        def _commit_staged_output() -> None:
            old_backup = sdir / f"output_prev_{uuid.uuid4().hex[:8]}"
            if final_out.exists():
                final_out.rename(old_backup)
            try:
                staged_out.rename(final_out)
            except Exception:
                if old_backup.exists() and not final_out.exists():
                    old_backup.rename(final_out)
                raise
            shutil.rmtree(old_backup, ignore_errors=True)
            outs = report.get("outputs")
            if isinstance(outs, dict):
                for k, v in list(outs.items()):
                    if isinstance(v, str) and v:
                        outs[k] = str(final_out / Path(v).name)
            try:
                (final_out / "metrology_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            except OSError:
                pass

        await asyncio.to_thread(_commit_staged_output)

        async with hub.session_lock(session_id):
            data = _load_session(session_id)
            for stale_key in ("cad_cleanup", "dual_pass_stitch", "cad_rebuild"):
                data.pop(stale_key, None)
            data.pop("flip_pass", None)
            data["active_scan_pass"] = 1
            data["metrology"] = report
            job["status"] = "completed"
            job["stage"] = "done"
            job["engine_stage"] = "done"
            job["eta_seconds"] = 0.0
            _update_elapsed()
            _set_progress(1.0)
            job["log"].append(
                f"Done! Calibrated={report['calibrated']} | Part size: "
                f"{report['dimensions_mm']['x']} × {report['dimensions_mm']['y']} × {report['dimensions_mm']['z']} mm"
                + (f" | ArUco RMS error: ±{report['rms_error_mm']} mm" if report.get("rms_error_mm") is not None else "")
            )
            data["reconstruction"] = job
            _save_session(session_id, data)
        await mesh_edit_sessions.scan_changed(session_id)
        await hub.broadcast(session_id, {"type": "reconstruction_complete", "job": job, "metrology": report})
        dims_r = report.get("dimensions_mm") or {}
        dim_label = (
            f"{dims_r['x']} × {dims_r['y']} × {dims_r['z']} mm"
            if all(dims_r.get(k) is not None for k in ("x", "y", "z"))
            else "STL ready"
        )
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"recon:{recon_run_id}:done",
                "source": "recon",
                "run_id": recon_run_id,
                "sender": "3D Reconstruction",
                "type": "milestone",
                "stage": "completed",
                "status": "ok",
                "ok": True,
                "text": f"3D mesh ready ({dim_label}).",
                "tone": "ok",
            },
            broadcast=True,
        )

        # Zero-Touch Autopilot: quiet intermediate ping when NBV / AI CAD / Pipeline will send the final ping!
        auto_pl = _normalize_auto_pipeline(data.get("auto_pipeline"))
        will_continue_autopilot = bool(
            auto_pl["enabled"]
            and not auto_pl["dry_run"]
            and (
                auto_pl["ai_nbv_infill"]
                or auto_pl["auto_cad"]
                or auto_pl["pipeline_id"]
                or auto_pl["extension_id"]
            )
        )
        suppress_intermediate_ping = bool(
            auto_pl["enabled"] and auto_pl["quiet_until_final"] and will_continue_autopilot
        )

        # Notify via macOS Notification Center, ntfy, and webhooks even if the browser is closed
        if not suppress_intermediate_ping:
            try:
                part_name = str(data.get("name") or session_id)
                dims = report.get("dimensions_mm") or {}
                dim_str = (
                    f"{dims['x']} × {dims['y']} × {dims['z']} mm"
                    if all(dims.get(k) is not None for k in ("x", "y", "z"))
                    else "STL ready"
                )
                cal_txt = "Calibrated" if report.get("calibrated") else "Uncalibrated — 1-click rescale ready"
                await notifier.notify_event(
                    "recon_complete",
                    session_id,
                    f"OrbitScan: {part_name} STL ready",
                    f"{dim_str} ({cal_txt}). Open OrbitScan Studio to inspect or export.",
                    dedupe_key=f"{session_id}:recon_complete:{int(job.get('started_at') or 0)}",
                )
            except Exception:
                pass

        # Optional single-pass AI Active Vision NBV mesh infill before cleanup & CAD
        nbv_summary: Optional[Dict[str, Any]] = None
        if auto_pl["enabled"] and auto_pl["ai_nbv_infill"] and not auto_pl["dry_run"] and not is_nbv_rebuild:
            skip_reason: Optional[str] = None
            if not active_vision_routes.is_ai_rig_control_enabled():
                skip_reason = "ai_rig_control_disabled"
            elif data.get("active_vision_armed") is not True:
                skip_reason = "session_not_armed"
            elif not hub.rig.connected:
                skip_reason = "rig_offline"
            elif not hub.rig.arm_homed:
                skip_reason = "arm_not_homed"
            elif not hub.connected_devices(session_id):
                skip_reason = "phone_offline"
            elif getattr(hub.rig, "_stop_requested", False):
                skip_reason = "stop_requested"

            if skip_reason is not None:
                nbv_summary = {"ran": False, "captured_count": 0, "skipped_reason": skip_reason}
            else:
                await _update_autopilot_stage(
                    session_id,
                    "nbv_infill",
                    "AI Active Vision inspecting mesh & capturing fill views…",
                )
                try:
                    nbv_res = await active_vision_routes.execute_active_vision_nbv(
                        session_id,
                        {
                            "max_views": auto_pl["nbv_max_views"],
                            "min_views_threshold": auto_pl["nbv_min_views_threshold"],
                            "prefer_closeup_zoom": 1.0,
                        },
                    )
                    captured = int(nbv_res.get("captured_count") or 0)
                    nbv_summary = {
                        "ran": True,
                        "captured_count": captured,
                        "aborted": bool(nbv_res.get("aborted", False)),
                        "abort_reason": nbv_res.get("abort_reason"),
                    }
                    if captured > 0:
                        await _update_autopilot_stage(
                            session_id,
                            "nbv_rebuilding",
                            f"Captured {captured} AI fill view(s) — rebuilding higher-accuracy mesh…",
                            nbv_summary=nbv_summary,
                        )
                        nbv_rebuild_payload: Dict[str, Any] = {
                            "engine": engine,
                            "detail": "full" if (detail == "raw" and max_image_dim == 0) else detail,
                            "sensitivity": sensitivity,
                            "cpu_mode": cpu_mode,
                            "z_crop_mm": z_crop_mm,
                        }
                        if max_polys > 0 and (detail == "custom" or cad_fast):
                            nbv_rebuild_payload["max_polys"] = max_polys
                        if cad_fast:
                            nbv_rebuild_payload["cad_fast"] = True
                        if max_image_dim > 0:
                            nbv_rebuild_payload["max_image_dim"] = max_image_dim
                        await _launch_reconstruction_job(
                            session_id,
                            nbv_rebuild_payload,
                            is_nbv_rebuild=True,
                        )
                        return
                except Exception as nbv_exc:
                    nbv_summary = {
                        "ran": False,
                        "captured_count": 0,
                        "error": str(nbv_exc)[:220],
                    }

        already_triggered_pipelines: set[str] = set()
        paused_on_mesh_gate = False
        if auto_pl["enabled"]:
            if auto_pl["pipeline_id"] and not auto_pl["dry_run"]:
                already_triggered_pipelines.add(str(auto_pl["pipeline_id"]))
            ap_dispatch = await _dispatch_autopilot(
                session_id,
                nbv_summary=nbv_summary,
                exclude_pipeline_ids=already_triggered_pipelines,
            )
            paused_on_mesh_gate = ap_dispatch.get("stage") == "awaiting_checkpoint"

        # Fire any saved multi-step pipelines eligible for trigger="on_scan_complete"
        if not paused_on_mesh_gate and not auto_pl.get("skip_auto_pipelines"):
            try:
                saved_pls = await pipelines.list_pipelines()
                has_on_scan = any(
                    pipelines.should_pipeline_run_for_event(
                        pl,
                        "on_scan_complete",
                        auto_pipeline=auto_pl,
                        caller_exclude_ids=already_triggered_pipelines,
                    )
                    for pl in saved_pls
                )
                if has_on_scan:
                    fresh_data = _load_session(session_id)
                    if is_checkpoint_blocking(fresh_data, "mesh_approval"):
                        await _pause_at_checkpoint(
                            session_id,
                            "mesh_approval",
                            reason=CHECKPOINT_SPEC_BY_ID["mesh_approval"]["default_block_reason"],
                            pending_action={
                                "kind": "on_scan_complete_pipelines",
                                "exclude_ids": sorted(already_triggered_pipelines),
                                "label": "Run scan-complete pipelines",
                            },
                            set_autopilot_waiting=bool(auto_pl["enabled"]),
                            notify=True,
                        )
                    else:
                        await pipelines.trigger_pipelines_for_event(
                            "on_scan_complete",
                            session_id,
                            wait=False,
                            exclude_ids=already_triggered_pipelines,
                        )
            except Exception:
                pass

    except asyncio.CancelledError:
        proc_left = hub.active_procs.pop(session_id, None)
        if proc_left is not None and proc_left.returncode is None:
            try:
                proc_left.terminate()
            except ProcessLookupError:
                pass
        job["cancelled"] = True
        job["status"] = "cancelled"
        job["stage"] = "cancelled"
        job["error"] = job.get("error") or "Cancelled by user"
        job["eta_seconds"] = None
        _update_elapsed()
        if "Cancelled by user." not in (job.get("log") or []):
            job["log"].append("Cancelled by user.")
        try:
            async with hub.session_lock(session_id):
                data = _load_session(session_id)
                if is_pass2 and isinstance(data.get("flip_pass"), dict):
                    p2_frames = _frames_for_pass(data.get("frames") or [], 2)
                    data["flip_pass"]["status"] = "capturing" if p2_frames else "ready_to_capture"
                    data["flip_pass"]["error"] = None
                    _sync_flip_pass_counts(data)
                data["reconstruction"] = job
                _save_session(session_id, data)
            if is_pass2:
                await hub.broadcast(session_id, {"type": "session_updated", "session": data})
        except Exception:
            pass
        await push_job()

    except Exception as exc:
        if job.get("cancelled"):
            job["status"] = "cancelled"
            job["stage"] = "cancelled"
            job["error"] = job.get("error") or "Cancelled by user"
        else:
            job["status"] = "failed"
            job["stage"] = "error"
            job["error"] = str(exc)
            job["eta_seconds"] = None
            job["recovery_hint"] = _build_reconstruction_recovery_hint(
                str(exc),
                detail,
                len(selected_frames),
            )
            job["log"].append(f"FAILED: {exc}")
        _update_elapsed()
        part_name = session_id
        try:
            async with hub.session_lock(session_id):
                data = _load_session(session_id)
                part_name = str(data.get("name") or session_id)
                if is_pass2 and isinstance(data.get("flip_pass"), dict):
                    if job.get("cancelled"):
                        p2_frames = _frames_for_pass(data.get("frames") or [], 2)
                        data["flip_pass"]["status"] = "capturing" if p2_frames else "ready_to_capture"
                        data["flip_pass"]["error"] = None
                    else:
                        data["flip_pass"]["status"] = "failed"
                        data["flip_pass"]["error"] = str(exc)[:400]
                    _sync_flip_pass_counts(data)
                data["reconstruction"] = job
                _save_session(session_id, data)
            if is_pass2:
                await hub.broadcast(session_id, {"type": "session_updated", "session": data})
        except Exception:
            pass
        await push_job()
        if not job.get("cancelled"):
            await chat_stream.record_session_chat_event(
                session_id,
                {
                    "id": f"recon:{recon_run_id}:fail",
                    "source": "recon",
                    "run_id": recon_run_id,
                    "sender": "3D Reconstruction",
                    "type": "milestone",
                    "stage": "error",
                    "status": "error",
                    "ok": False,
                    "text": f"3D reconstruction failed: {str(exc)[:240]}",
                    "tone": "error",
                },
                broadcast=True,
            )
            try:
                err_snip = str(exc)[:180] or "3D reconstruction failed — check OrbitScan Studio for details."
                await notifier.notify_event(
                    "recon_failed",
                    session_id,
                    f"OrbitScan Build Failed: {part_name}",
                    err_snip,
                    dedupe_key=f"{session_id}:recon_failed:{int(job.get('started_at') or 0)}",
                )
            except Exception:
                pass
    finally:
        hub.live_hull_manager.evict(session_id)
        if staged_out.exists():
            await asyncio.to_thread(shutil.rmtree, staged_out, True)


async def _pause_at_checkpoint(
    session_id: str,
    gate: str,
    *,
    reason: str,
    pending_action: Optional[Dict[str, Any]] = None,
    required_gates: Optional[Sequence[str]] = None,
    set_autopilot_waiting: bool = False,
    cad_job_id: Optional[str] = None,
    notify: bool = True,
) -> Dict[str, Any]:
    """Pause workflow at ``gate``, persist runtime state, broadcast WS, and optionally notify."""
    now_iso = datetime.now().isoformat(timespec="seconds")
    part_name = session_id
    sig = ""
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        part_name = str(data.get("name") or session_id)
        record_waiting_approval(
            data,
            gate,
            reason=reason,
            pending_action=pending_action,
            required_gates=required_gates,
        )
        if set_autopilot_waiting:
            ap_state: Dict[str, Any] = {
                "stage": "awaiting_checkpoint",
                "checkpoint": gate,
                "message": reason,
                "updated_at": now_iso,
            }
            if cad_job_id:
                ap_state["cad_job_id"] = str(cad_job_id)
            data["autopilot_state"] = ap_state
        sig = compute_artifact_signature(data, gate)
        spec_cp = CHECKPOINT_SPEC_BY_ID[gate]
        cp_gate_id = f"checkpoint:{gate}:{sig}"
        cp_gate_ev = chat_stream.append_project_chat_event(
            data,
            {
                "id": f"gate:{cp_gate_id}",
                "source": "checkpoint",
                "run_id": sig,
                "sender": "Workflow Checkpoint",
                "type": "gate",
                "stage": gate,
                "status": "pending",
                "text": reason,
                "tone": "warn",
                "gate": {
                    "gate_id": cp_gate_id,
                    "gate_kind": "workflow_checkpoint",
                    "status": "pending",
                    "blocking": True,
                    "title": f"{spec_cp['step_label']} · Approval Required",
                    "detail": reason,
                    "inspect_target": {
                        "stage": spec_cp["inspect_stage"],
                        "layer": spec_cp["inspect_layer"],
                    },
                    "actions": [
                        {"id": "approve", "label": f"Approve {spec_cp['short_label']}", "cls": "emerald"},
                        {"id": "reset", "label": "Reset", "cls": "ghost"},
                    ],
                    "meta": {"checkpoint": gate, "artifact_sig": sig},
                },
            },
        )
        cp_seq = int(data.get("project_chat_seq") or 0)
        _save_session(session_id, data)
        summary = evaluate_checkpoint_states(data)
        wf_state = dict(data.get("workflow_checkpoints") or {})
        out_ap_state = data.get("autopilot_state")

    await chat_stream.broadcast_project_chat_event(session_id, cp_gate_ev, cp_seq)
    await hub.broadcast(
        session_id,
        {
            "type": "checkpoint_updated",
            "session_id": session_id,
            "checkpoint": gate,
            "workflow_checkpoints": wf_state,
            "checkpoint_summary": summary,
            "autopilot_state": out_ap_state,
        },
    )
    if set_autopilot_waiting and isinstance(out_ap_state, dict):
        await hub.broadcast(session_id, {"type": "autopilot_update", "autopilot_state": out_ap_state})
    if notify:
        try:
            spec = CHECKPOINT_SPEC_BY_ID[gate]
            await notifier.notify_event(
                "need_help",
                session_id,
                f"OrbitScan Approval Needed: {part_name}",
                f"{spec['step_label']}: {reason}",
                dedupe_key=f"checkpoint:{session_id}:{gate}:{sig}",
            )
        except Exception:
            pass
    return summary


async def _maybe_auto_start_reconstruction(
    session_id: str,
    state: Dict[str, Any],
    recon_payload: Dict[str, Any],
    *,
    preloaded_data: Optional[Dict[str, Any]] = None,
    running_message: Optional[str] = None,
    push_fn: Optional[Callable[[], Awaitable[Any]]] = None,
) -> Dict[str, Any]:
    """Launch automatic reconstruction unless the ``scan_approval`` checkpoint blocks it."""
    data = preloaded_data if preloaded_data is not None else await asyncio.to_thread(_load_session, session_id)
    if is_checkpoint_blocking(data, "scan_approval"):
        state["message"] = "Scan complete — awaiting human approval before 3D reconstruction."
        if push_fn is not None:
            await push_fn()
        await _pause_at_checkpoint(
            session_id,
            "scan_approval",
            reason="Scan capture complete. Review the photos and approve to start 3D mesh reconstruction.",
            pending_action={
                "kind": "reconstruct",
                "payload": dict(recon_payload),
                "label": "3D Mesh Reconstruction",
            },
            set_autopilot_waiting=bool(_normalize_auto_pipeline(data.get("auto_pipeline")).get("enabled")),
            notify=True,
        )
        return {"status": "waiting_approval", "checkpoint": "scan_approval"}
    if running_message:
        state["message"] = running_message
        if push_fn is not None:
            await push_fn()
    if start_reconstruction is _DEFAULT_START_RECONSTRUCTION:
        return await _launch_reconstruction_job(session_id, recon_payload, preloaded_data=data)
    return await start_reconstruction(session_id, recon_payload)


async def _resume_checkpoint_actions(
    session_id: str,
    gate: str,
    actions: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Execute deferred workflow actions after a checkpoint gate turns green."""
    results: List[Dict[str, Any]] = []
    for action in actions:
        kind = str(action.get("kind") or "").strip()
        try:
            if kind == "reconstruct":
                recon_payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}
                if start_reconstruction is _DEFAULT_START_RECONSTRUCTION:
                    res = await _launch_reconstruction_job(session_id, recon_payload)
                else:
                    res = await start_reconstruction(session_id, recon_payload)
                results.append({"kind": kind, "ok": True, "status": res.get("status", "queued")})
            elif kind == "autopilot_post_mesh":
                post = await _dispatch_autopilot_post_mesh(
                    session_id,
                    prefer_cleaned=bool(action.get("prefer_cleaned", False)),
                    nbv_summary=action.get("nbv_summary") if isinstance(action.get("nbv_summary"), dict) else None,
                )
                results.append({"kind": kind, "ok": True, "stage": post.get("stage")})
                exclude_ids = set(action.get("exclude_pipeline_ids") or ())
                try:
                    await pipelines.trigger_pipelines_for_event(
                        "on_scan_complete",
                        session_id,
                        wait=False,
                        exclude_ids=exclude_ids,
                    )
                except Exception:
                    pass
            elif kind == "on_scan_complete_pipelines":
                fresh_sdata = _load_session(session_id)
                if _normalize_auto_pipeline(fresh_sdata.get("auto_pipeline")).get("skip_auto_pipelines"):
                    results.append({"kind": kind, "ok": True, "skipped": True, "count": 0})
                else:
                    exclude_ids = set(action.get("exclude_ids") or ())
                    runs = await pipelines.trigger_pipelines_for_event(
                        "on_scan_complete",
                        session_id,
                        wait=False,
                        exclude_ids=exclude_ids,
                    )
                    results.append({"kind": kind, "ok": True, "count": len(runs)})
            elif kind == "cad_run":
                from backend.cad_agent import start_cad_agent_job_internal

                cad_resp = await start_cad_agent_job_internal(
                    dict(action.get("payload") or {}),
                    triggered_by_autopilot=bool(action.get("triggered_by_autopilot", False)),
                )
                results.append({"kind": kind, "ok": True, "job_id": cad_resp.get("job_id")})
            elif kind == "cad_post_finalize":
                from backend import cad_agent, printer_bridge

                job_id = str(action.get("job_id") or "")
                fresh_sdata = _load_session(session_id)
                if _normalize_auto_pipeline(fresh_sdata.get("auto_pipeline")).get("skip_auto_pipelines"):
                    triggered: List[Dict[str, Any]] = []
                    dispatch_res = None
                    paused_next = False
                else:
                    triggered = await pipelines.trigger_pipelines_for_event("on_cad_complete", session_id, wait=False)
                    sdir = _session_dir(session_id)
                    out_dir = sdir / "output"
                    job = cad_agent._get_or_load_job(job_id) if job_id else None
                    dispatch_res = None
                    if isinstance(job, dict):
                        dispatch_res = await printer_bridge.maybe_auto_dispatch_to_printer(
                            scan_id=session_id,
                            job=job,
                            sdir=sdir,
                            out_dir=out_dir,
                        )
                    paused_next = isinstance(dispatch_res, dict) and dispatch_res.get("status") == "waiting_approval"
                if not paused_next:
                    async with hub.session_lock(session_id):
                        d = _load_session(session_id)
                        ap_st = d.get("autopilot_state")
                        if (
                            isinstance(ap_st, dict)
                            and ap_st.get("stage") in ("awaiting_checkpoint", "resuming_checkpoint")
                            and ap_st.get("checkpoint") == "cad_approval"
                        ):
                            d["autopilot_state"] = {
                                "stage": "ready_for_inspection",
                                "message": (
                                    "CAD approved — automatic extensions & pipelines skipped by pre-flight override."
                                    if _normalize_auto_pipeline(d.get("auto_pipeline")).get("skip_auto_pipelines")
                                    else "CAD approved — downstream extensions and steps triggered."
                                ),
                                "cad_job_id": job_id or ap_st.get("cad_job_id"),
                                "updated_at": datetime.now().isoformat(timespec="seconds"),
                            }
                            _save_session(session_id, d)
                            await hub.broadcast(session_id, {"type": "autopilot_update", "autopilot_state": d["autopilot_state"]})
                results.append({
                    "kind": kind,
                    "ok": True,
                    "skipped": bool(_normalize_auto_pipeline(fresh_sdata.get("auto_pipeline")).get("skip_auto_pipelines")),
                    "triggered_pipelines": len(triggered),
                    "printer_dispatch_status": dispatch_res.get("status") if isinstance(dispatch_res, dict) else None,
                })
            elif kind == "extension_run":
                ext_id = str(action.get("extension_id") or "")
                ext_res = await extensions.dispatch_extension_run(ext_id, dict(action.get("payload") or {}))
                results.append({"kind": kind, "ok": bool(ext_res.get("ok", True)), "job_id": ext_res.get("job_id")})
            elif kind == "pipeline_run":
                pl_id = str(action.get("pipeline_id") or "")
                run_res = await pipelines.execute_pipeline_by_id(
                    pl_id,
                    session_id=session_id,
                    fields_by_step=action.get("fields_by_step"),
                    wait=False,
                    trigger_event=action.get("trigger_event"),
                )
                results.append({"kind": kind, "ok": True, "run_id": run_res.get("run_id")})
            elif kind == "printer_dispatch":
                from backend import cad_agent, printer_bridge

                sdir = _session_dir(session_id)
                data = _load_session(session_id)
                if action.get("auto_triggered"):
                    job_id = str(action.get("job_id") or "")
                    job = cad_agent._get_or_load_job(job_id) if job_id else None
                    if job is None:
                        cad_ref = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else {}
                        job = {
                            "id": str(cad_ref.get("job_id") or ""),
                            "status": "completed" if cad_ref.get("promoted") else "failed",
                            "promoted": bool(cad_ref.get("promoted")),
                            "review_passed": bool(cad_ref.get("review_passed", True)),
                            "verified_export": bool(cad_ref.get("promoted")),
                        }
                    res = await printer_bridge.maybe_auto_dispatch_to_printer(
                        scan_id=session_id,
                        job=job,
                        sdir=sdir,
                        out_dir=sdir / "output",
                    )
                else:
                    ver = str(action.get("version") or "best")
                    prereq_gates = ("print_approval",) if ver == "scan" else ("cad_approval", "print_approval")
                    unapproved = get_unapproved_gates(data, prereq_gates)
                    if unapproved:
                        first_gate = unapproved[0]
                        if len(unapproved) > 1:
                            gate_labels = " & ".join(CHECKPOINT_SPEC_BY_ID[g]["short_label"] for g in unapproved)
                            reason = f"Human approval for {gate_labels} is required before sending or starting a print."
                        else:
                            reason = CHECKPOINT_SPEC_BY_ID[first_gate]["default_block_reason"]
                        await _pause_at_checkpoint(
                            session_id,
                            first_gate,
                            reason=reason,
                            pending_action=dict(action),
                            required_gates=unapproved,
                            notify=False,
                        )
                        raise CheckpointRequiredError(
                            build_checkpoint_blocked_payload(
                                _load_session(session_id),
                                first_gate,
                                reason=reason,
                                unapproved_gates=unapproved,
                            )
                        )
                    cad_ref = data.get("cad_rebuild") if isinstance(data.get("cad_rebuild"), dict) else None
                    latest_job = cad_agent._JOBS.get(str(cad_ref["job_id"])) if (cad_ref and cad_ref.get("job_id")) else None
                    res = await printer_bridge.dispatch_session_to_printer(
                        session_id,
                        sdir,
                        data,
                        conn_id=action.get("conn_id"),
                        job=latest_job,
                        start_print=bool(action.get("start_print", False)),
                        auto_triggered=False,
                        confirm_bed_clear=bool(action.get("confirm_bed_clear", False)),
                        version=ver,
                        filament_slot=action.get("filament_slot"),
                    )
                if isinstance(res, dict):
                    await hub.broadcast(session_id, {"type": "printer_dispatch_updated", "dispatch": res})
                results.append({"kind": kind, "ok": bool((res or {}).get("ok", False)), "status": (res or {}).get("status")})
            else:
                results.append({"kind": kind, "ok": False, "error": f"Unknown pending action kind '{kind}'"})
        except CheckpointRequiredError as exc:
            results.append({"kind": kind, "ok": False, "checkpoint_required": True, "checkpoint": exc.payload.get("checkpoint"), "error": str(exc)})
        except HTTPException as exc:
            results.append({"kind": kind, "ok": False, "error": str(exc.detail)})
        except Exception as exc:
            results.append({"kind": kind, "ok": False, "error": str(exc)})
    return results


@app.get("/api/sessions/{session_id}/checkpoints")
async def get_session_checkpoints(session_id: str) -> Dict[str, Any]:
    data = _load_session(session_id)
    auto_pl = _normalize_auto_pipeline(data.get("auto_pipeline"))
    return {
        "session_id": session_id,
        "checkpoints": auto_pl["checkpoints"],
        "workflow_checkpoints": data.get("workflow_checkpoints") or {},
        "checkpoint_summary": evaluate_checkpoint_states(data),
    }


@app.post("/api/sessions/{session_id}/checkpoints/{gate}/approve")
async def approve_session_checkpoint(
    session_id: str,
    gate: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    if gate not in CHECKPOINT_SPEC_BY_ID:
        raise HTTPException(status_code=400, detail=f"Unknown checkpoint gate '{gate}'")
    body = payload if isinstance(payload, dict) else {}
    note = str(body.get("note") or "")
    should_resume = body.get("resume", True) is not False

    gates_to_approve: List[str] = [gate]
    if "also_approve" in body and body["also_approve"] is not None:
        raw_also = body["also_approve"]
        if not isinstance(raw_also, list):
            raise HTTPException(status_code=400, detail="also_approve must be a list of checkpoint gate ids")
        for extra_gate in raw_also:
            if not isinstance(extra_gate, str) or extra_gate not in CHECKPOINT_SPEC_BY_ID:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Invalid checkpoint gate in also_approve: {extra_gate!r}; "
                        f"allowed: {', '.join(CHECKPOINT_IDS)}"
                    ),
                )
            if extra_gate not in gates_to_approve:
                gates_to_approve.append(extra_gate)

    already_approved = False
    pending_actions: List[Dict[str, Any]] = []
    resolved_chat_events: List[Dict[str, Any]] = []
    latest_chat_seq = 0
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        all_eval = evaluate_checkpoint_states(data)
        if all(
            all_eval[g]["green"]
            and all_eval[g]["status"] == "approved"
            and all_eval[g]["pending_action_count"] == 0
            for g in gates_to_approve
        ):
            already_approved = True
            summary = all_eval
            wf_state = dict(data.get("workflow_checkpoints") or {})
            out_ap_state = data.get("autopilot_state")
        else:
            collected_actions: List[Dict[str, Any]] = []
            for g in gates_to_approve:
                g_eval = all_eval[g]
                if (
                    g_eval["green"]
                    and g_eval["status"] == "approved"
                    and g_eval["pending_action_count"] == 0
                ):
                    continue
                _, drained = mark_checkpoint_approved(data, g, note=note)
                collected_actions.extend(drained)
                g_sig = compute_artifact_signature(data, g)
                res_ev, already_res = chat_stream.resolve_project_gate(
                    data,
                    f"checkpoint:{g}:{g_sig}",
                    action_id="approve",
                    resolved_label=f"Approved {CHECKPOINT_SPEC_BY_ID[g]['short_label']}",
                )
                if res_ev is not None and not already_res:
                    resolved_chat_events.append(res_ev)
            latest_chat_seq = int(data.get("project_chat_seq") or 0)
            pending_actions = dedupe_pending_actions(collected_actions)
            ap_st = data.get("autopilot_state")
            if (
                isinstance(ap_st, dict)
                and ap_st.get("stage") == "awaiting_checkpoint"
                and ap_st.get("checkpoint") in gates_to_approve
            ):
                approved_labels = " & ".join(
                    CHECKPOINT_SPEC_BY_ID[g]["short_label"] for g in gates_to_approve
                )
                data["autopilot_state"] = {
                    "stage": "resuming_checkpoint" if pending_actions else "ready_for_inspection",
                    "checkpoint": gate,
                    "message": f"{approved_labels} approved — continuing…",
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                }
            _save_session(session_id, data)
            summary = evaluate_checkpoint_states(data)
            wf_state = dict(data.get("workflow_checkpoints") or {})
            out_ap_state = data.get("autopilot_state")

    if already_approved:
        return {
            "ok": True,
            "checkpoint": gate,
            "approved_gates": gates_to_approve,
            "already_approved": True,
            "checkpoint_summary": summary,
            "resumed": [],
        }

    for res_ev in resolved_chat_events:
        try:
            await chat_stream.broadcast_project_chat_event(session_id, res_ev, latest_chat_seq)
        except Exception:
            pass
    try:
        await chat_routes.broadcast_session_activity(session_id)
    except Exception:
        pass

    await hub.broadcast(
        session_id,
        {
            "type": "checkpoint_updated",
            "session_id": session_id,
            "checkpoint": gate,
            "approved_gates": gates_to_approve,
            "workflow_checkpoints": wf_state,
            "checkpoint_summary": summary,
            "autopilot_state": out_ap_state,
        },
    )
    resumed: List[Dict[str, Any]] = []
    if should_resume and pending_actions:
        resumed = await _resume_checkpoint_actions(session_id, gate, pending_actions)
    fresh = _load_session(session_id)
    fresh_summary = evaluate_checkpoint_states(fresh)
    await hub.broadcast(
        session_id,
        {
            "type": "checkpoint_updated",
            "session_id": session_id,
            "checkpoint": gate,
            "approved_gates": gates_to_approve,
            "workflow_checkpoints": fresh.get("workflow_checkpoints") or {},
            "checkpoint_summary": fresh_summary,
            "autopilot_state": fresh.get("autopilot_state"),
        },
    )
    return {
        "ok": True,
        "checkpoint": gate,
        "approved_gates": gates_to_approve,
        "already_approved": False,
        "checkpoint_summary": fresh_summary,
        "resumed": resumed,
    }


@app.post("/api/sessions/{session_id}/checkpoints/{gate}/reset")
async def reset_session_checkpoint(session_id: str, gate: str) -> Dict[str, Any]:
    if gate not in CHECKPOINT_SPEC_BY_ID:
        raise HTTPException(status_code=400, detail=f"Unknown checkpoint gate '{gate}'")
    async with hub.session_lock(session_id):
        data = _load_session(session_id)
        reset_checkpoint(data, gate)
        _save_session(session_id, data)
        summary = evaluate_checkpoint_states(data)
        wf_state = dict(data.get("workflow_checkpoints") or {})
        out_ap_state = data.get("autopilot_state")
    await hub.broadcast(
        session_id,
        {
            "type": "checkpoint_updated",
            "session_id": session_id,
            "checkpoint": gate,
            "workflow_checkpoints": wf_state,
            "checkpoint_summary": summary,
            "autopilot_state": out_ap_state,
        },
    )
    try:
        await chat_routes.broadcast_session_activity(session_id)
    except Exception:
        pass
    return {"ok": True, "checkpoint": gate, "checkpoint_summary": summary}


async def _dispatch_autopilot(
    session_id: str,
    *,
    nbv_summary: Optional[Dict[str, Any]] = None,
    exclude_pipeline_ids: Optional[Set[str]] = None,
) -> Dict:
    """Zero-Touch Autopilot: Clean Mesh -> Mesh Checkpoint -> AI Mesh->CAD -> Extension Handoff -> Ping."""
    sdir = _session_dir(session_id)
    data = _load_session(session_id)
    auto_pl = _normalize_auto_pipeline(data.get("auto_pipeline"))

    # 1. Clean best scan STL automatically when enabled
    out_dir = sdir / "output"
    stitched_stl = out_dir / "stitched_full_360_mm.stl"
    base_stl = out_dir / "calibrated_part_mm.stl"
    src_input_name = "calibrated_part_mm.stl"
    if (
        not out_dir.is_symlink()
        and not stitched_stl.is_symlink()
        and stitched_stl.is_file()
        and (not base_stl.is_file() or stitched_stl.stat().st_mtime_ns >= base_stl.stat().st_mtime_ns)
    ):
        src_input_name = "stitched_full_360_mm.stl"
    in_stl = out_dir / src_input_name
    cad_report = None
    if auto_pl["clean_mesh"] and not out_dir.is_symlink() and not in_stl.is_symlink() and in_stl.is_file():
        await _update_autopilot_stage(session_id, "cleaning", "Cleaning 3D mesh for CAD & printing…")
        try:
            cad_report = await _clean_up_model(
                session_id,
                input_name=src_input_name,
                taubin_iterations=6,
                snap_planes=True,
                rebore_metric_holes=False,
            )
        except Exception as exc:
            cad_report = {"error": str(exc)}

    data = _load_session(session_id)
    prefer_cleaned = bool(cad_report and not cad_report.get("error"))
    if is_checkpoint_blocking(data, "mesh_approval"):
        reason = "3D mesh is ready. Review and approve the mesh before AI Mesh → CAD or extensions run."
        await _pause_at_checkpoint(
            session_id,
            "mesh_approval",
            reason=reason,
            pending_action={
                "kind": "autopilot_post_mesh",
                "prefer_cleaned": prefer_cleaned,
                "nbv_summary": nbv_summary,
                "exclude_pipeline_ids": sorted(exclude_pipeline_ids or ()),
                "label": "Autopilot post-mesh (AI CAD / Extensions)",
            },
            set_autopilot_waiting=True,
            notify=True,
        )
        return {
            "dispatched_at": datetime.now().isoformat(timespec="seconds"),
            "stage": "awaiting_checkpoint",
            "checkpoint": "mesh_approval",
            "message": reason,
            "cad_cleanup_ok": prefer_cleaned,
            "handoff": _compute_pipeline_handoff(session_id, data),
            "extension": {"ok": False, "status": "waiting_approval", "checkpoint": "mesh_approval"},
        }

    return await _dispatch_autopilot_post_mesh(
        session_id,
        prefer_cleaned=prefer_cleaned,
        nbv_summary=nbv_summary,
    )


async def _dispatch_autopilot_post_mesh(
    session_id: str,
    *,
    prefer_cleaned: bool = False,
    nbv_summary: Optional[Dict[str, Any]] = None,
) -> Dict:
    """Post-mesh Autopilot steps: Optional AI Mesh->CAD -> Optional Extension Handoff -> Ping."""
    data = _load_session(session_id)
    auto_pl = _normalize_auto_pipeline(data.get("auto_pipeline"))
    handoff = _compute_pipeline_handoff(session_id, data)

    # 2. Optional automatic AI Mesh -> CAD handoff
    cad_agent_result: Optional[Dict[str, Any]] = None
    if auto_pl["auto_cad"] and not auto_pl["dry_run"]:
        await _update_autopilot_stage(session_id, "cad_running", "Starting AI Mesh → CAD conversion…")
        try:
            from backend.cad_agent import start_cad_agent_job_internal

            dispatch_cad_context = (
                auto_pl["cad_context"]
                if isinstance(auto_pl.get("cad_context"), dict)
                else {
                    "rebuild_goal": auto_pl["cad_goal"],
                    "feature_flags": [],
                    "critical_measurements": [],
                    "part_function": "",
                }
            )
            cad_payload: Dict[str, Any] = {
                "scan_id": session_id,
                "part_name": data.get("name") or session_id,
                "material": auto_pl["material"],
                "notes": auto_pl["notes"],
                "require_review": auto_pl["cad_require_review"],
                "include_scan_photos": auto_pl["cad_include_scan_photos"],
                "scan_photo_count": auto_pl["cad_scan_photo_count"],
                "cad_context": dispatch_cad_context,
                "prefer_cleaned": bool(prefer_cleaned),
            }
            if auto_pl.get("cad_ai_provider"):
                cad_payload["ai_provider"] = auto_pl["cad_ai_provider"]
            if auto_pl.get("cad_model"):
                cad_payload["model"] = auto_pl["cad_model"]
            cad_resp = await start_cad_agent_job_internal(
                cad_payload,
                triggered_by_autopilot=True,
            )
            cad_agent_result = {
                "ok": True,
                "job_id": cad_resp.get("job_id"),
                "status": (cad_resp.get("job") or {}).get("status", "running"),
            }
        except HTTPException as exc:
            cad_agent_result = {"ok": False, "error": str(exc.detail)}
        except Exception as exc:
            cad_agent_result = {"ok": False, "error": str(exc)}

    # 3. If a multi-step pipeline_id or single extension_id is configured, dispatch cleanly
    pipeline_id = auto_pl.get("pipeline_id") or ""
    ext_id = auto_pl.get("extension_id") or ""
    pipe_run: Optional[Dict[str, Any]] = None
    ext_result: Dict[str, Any]
    po_cfg = pipelines.effective_pipeline_overrides(auto_pl)
    if auto_pl.get("skip_auto_pipelines") or po_cfg["mode"] == "none":
        ext_result = {
            "ok": True,
            "skipped": True,
            "skip_auto_pipelines": True,
            "status": "skipped_by_preflight",
            "message": "Automatic extensions & pipelines skipped by pre-flight override.",
        }
    elif (
        pipeline_id
        and po_cfg["mode"] == "custom"
        and pipeline_id in po_cfg["exclude_ids"]
    ):
        ext_result = {
            "ok": True,
            "skipped": True,
            "pipeline_id": pipeline_id,
            "status": "skipped_by_preflight",
            "message": f"Pipeline '{pipeline_id}' excluded by pre-flight override.",
        }
    elif pipeline_id and not auto_pl.get("dry_run"):
        try:
            pipe_run = await pipelines.execute_pipeline_by_id(
                pipeline_id,
                session_id=session_id,
                wait=True,
                trigger_event="on_scan_complete",
            )
        except HTTPException as exc:
            pipe_run = {
                "run_id": f"err_{uuid.uuid4().hex[:8]}",
                "pipeline_id": pipeline_id,
                "status": "failed",
                "error": str(exc.detail),
                "step_results": [],
            }
        except Exception as exc:
            pipe_run = {
                "run_id": f"err_{uuid.uuid4().hex[:8]}",
                "pipeline_id": pipeline_id,
                "status": "failed",
                "error": str(exc),
                "step_results": [],
            }
        step_results = pipe_run.get("step_results") or []
        ext_result = dict(step_results[-1]) if step_results else {
            "ok": pipe_run.get("status") == "completed",
            "status": pipe_run.get("status"),
            "error": pipe_run.get("error"),
        }
    elif ext_id and not auto_pl.get("dry_run"):
        fields = dict(auto_pl.get("fields") or {})
        fields.setdefault("part", data.get("name") or session_id)
        if auto_pl.get("material"):
            fields.setdefault("material", auto_pl["material"])
        if auto_pl.get("notes"):
            fields.setdefault("notes", auto_pl["notes"])
        try:
            ext_result = await extensions.api_run_extension(
                ext_id,
                {"session_id": session_id, "fields": fields, "include_photos": True},
            )
        except HTTPException as exc:
            ext_result = {"ok": False, "extension_id": ext_id, "error": str(exc.detail)}
        except Exception as exc:
            ext_result = {"ok": False, "extension_id": ext_id, "error": str(exc)}
    else:
        ext_result = {
            "ok": True,
            "dry_run": bool(auto_pl.get("dry_run")),
            "extension_id": ext_id or None,
            "pipeline_id": pipeline_id or None,
            "status": "ready_for_export",
            "handoff": handoff,
            "message": "CAD cleanup complete; calibrated STL and reference photos ready for export or extension handoff.",
        }

    if cad_agent_result is not None and cad_agent_result.get("ok"):
        final_stage = "cad_running"
        final_msg = "Mesh cleaned & passed to AI Mesh → CAD. You will be pinged when ready for inspection."
    elif cad_agent_result is not None and not cad_agent_result.get("ok"):
        final_stage = "needs_attention"
        final_msg = f"Mesh ready, but AI Mesh → CAD could not start: {cad_agent_result.get('error')}"
    else:
        final_stage = "ready_for_inspection"
        final_msg = "Cleaned 3D mesh ready for inspection."

    summary: Dict[str, Any] = {
        "dispatched_at": datetime.now().isoformat(timespec="seconds"),
        "stage": final_stage,
        "message": final_msg,
        "cad_cleanup_ok": bool(prefer_cleaned),
        "handoff": handoff,
        "extension": ext_result,
    }
    if nbv_summary is not None:
        summary["nbv_infill"] = nbv_summary
    if cad_agent_result is not None:
        summary["cad_agent"] = cad_agent_result
        summary["cad_job_id"] = cad_agent_result.get("job_id")
    if pipe_run is not None:
        summary["pipeline"] = pipe_run

    ap_state: Dict[str, Any] = {
        "stage": final_stage,
        "message": final_msg,
        "cad_job_id": (cad_agent_result or {}).get("job_id"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    async with hub.session_lock(session_id):
        d = _load_session(session_id)
        d["autopilot_result"] = summary
        d["autopilot_state"] = ap_state
        _save_session(session_id, d)

    await hub.broadcast(session_id, {"type": "autopilot_dispatched", "result": summary, "autopilot_state": ap_state})
    track_url = f"{hub.protocol}://{_mdns_hostname()}:{hub.port}/#extensions"
    if cad_agent_result is not None and cad_agent_result.get("ok"):
        # Quiet until CAD finishes — `cad_agent/runners.py` sends the final `cad_ready` / `cad_failed` / `need_help` ping.
        return summary
    if cad_agent_result is not None and not cad_agent_result.get("ok"):
        await notifier.notify_event(
            "need_help",
            session_id,
            f"OrbitScan Autopilot Needs Help: {data.get('name') or session_id}",
            final_msg,
            url=track_url,
            dedupe_key=f"autopilot:{session_id}:cad_start_err:{int(time.time()) // 60}",
        )
        return summary
    if pipe_run is not None:
        run_id = str(pipe_run.get("run_id") or pipeline_id)
        await notifier.notify_event(
            "handoff" if pipe_run.get("status") == "completed" else "extension_error",
            run_id,
            f"OrbitScan Autopilot Pipeline: {data.get('name')}",
            f"3D scan cleaned & pipeline '{pipe_run.get('pipeline_name') or pipeline_id}' finished ({pipe_run.get('status')}).",
            url=track_url,
            dedupe_key=f"autopilot:{session_id}:{run_id}",
        )
    elif ext_result.get("ok") and ext_result.get("job_id"):
        job_id = str(ext_result["job_id"])
        status = str(ext_result.get("status") or "queued")
        await notifier.notify_event(
            "queue_started" if status == "queued" else "handoff",
            job_id,
            f"OrbitScan Autopilot: {data.get('name')}",
            f"3D scan cleaned & sent to extension '{ext_id}' ({status}).",
            url=track_url,
            dedupe_key=f"autopilot:{session_id}:{job_id}",
        )
    elif auto_pl["quiet_until_final"] and auto_pl["enabled"] and not auto_pl["dry_run"]:
        await notifier.notify_event(
            "handoff",
            session_id,
            f"OrbitScan Ready for Inspection: {data.get('name') or session_id}",
            final_msg,
            url=track_url,
            dedupe_key=f"autopilot:{session_id}:ready:{summary['dispatched_at']}",
        )
    return summary


@app.post("/api/sessions/{session_id}/dispatch-autopilot")
async def trigger_session_autopilot(session_id: str) -> Dict:
    """Manually trigger CAD Cleanup + optional Extension handoff for a completed scan."""
    _load_session(session_id)
    return await _dispatch_autopilot(session_id)


@app.websocket("/ws/{session_id}")
async def websocket_endpoint(
    ws: WebSocket,
    session_id: str,
    role: str = Query("studio"),
    device_name: str = Query("Mac Studio"),
    instance_id: Optional[str] = Query(None),
) -> None:
    ws_host = ws.headers.get("host", "")
    ws_client = (ws.client.host if ws.client else "") or ""
    if ws_host and not _is_trusted_host(ws_host, ws_client):
        await ws.close(code=1008)
        return
    if not _is_allowed_ws_origin(ws):
        await ws.close(code=1008)
        return
    hub.record_remote_client(ws_client, f"/ws/{session_id}", ws_host)

    api_token = get_api_token()
    auth_device_id: Optional[str] = None
    if not api_token and _is_cgnat_peer(ws_client):
        await ws.close(code=1008)
        return
    if api_token:
        hdr_tok = ws.headers.get("x-orbitscan-token")
        auth = ws.headers.get("authorization", "")
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else None
        provided = (hdr_tok or bearer or "").strip()
        cookie_val = ws.cookies.get(SESSION_COOKIE_NAME)
        if provided:
            if verify_token_match(provided, api_token):
                authed = True
            else:
                auth_device_id = _lookup_device_token(provided)
                authed = auth_device_id is not None
        elif cookie_val:
            if verify_session_cookie_value(cookie_val, api_token):
                authed = True
            else:
                auth_device_id = _verify_device_session_cookie(cookie_val, api_token)
                authed = auth_device_id is not None
        else:
            authed = False
        if not authed:
            await ws.close(code=1008)
            return

    clean_instance_id: Optional[str] = None
    if instance_id is not None and instance_id != "":
        clean_instance_id = _sanitize_instance_id(instance_id)
        if clean_instance_id is None:
            await ws.close(code=1008)
            return

    total_ws = sum(len(conns) for conns in hub.clients.values())
    if total_ws >= MAX_WS_CONNECTIONS:
        await ws.close(code=1013)
        return

    is_cal_channel = session_id == RIG_CALIBRATION_WS_ID
    if not is_cal_channel:
        try:
            _session_dir(session_id)
        except HTTPException:
            await ws.close(code=1008)
            return
    await ws.accept()
    client_id = uuid.uuid4().hex[:8]
    # Single-phone architecture: only "studio" and "single" roles exist (normalize legacy roles cleanly).
    # Paired-device tokens (non-master) are strictly confined to the "single" camera role.
    norm_role = "studio" if (role == "studio" and auth_device_id is None) else "single"
    safe_device_name = _sanitize_paired_device_name(device_name) if device_name else "Mac Studio"
    meta: Dict[str, Any] = {
        "client_id": client_id,
        "role": norm_role,
        "device_name": safe_device_name,
        "client_ip": ws_client or "unknown",
        "instance_id": clean_instance_id,
        "auth_device_id": auth_device_id,
        "send_lock": asyncio.Lock(),
        "rtt_ms": None,
        "clock_offset_ms": None,
        "resolution": None,
        "ready": norm_role == "studio",
    }

    evicted_sids: List[str] = []
    if clean_instance_id and norm_role == "single":
        evicted_sids = await hub.evict_duplicate_instance(clean_instance_id, ws)

    hub.clients.setdefault(session_id, {})[ws] = meta
    if auth_device_id is not None and not _is_device_paired(auth_device_id):
        hub.clients.get(session_id, {}).pop(ws, None)
        try:
            await ws.close(code=1008, reason="device_revoked")
        except Exception:
            pass
        return
    _append_connection_log(
        "WS_CONNECT",
        role=norm_role,
        session=session_id,
        ip=meta["client_ip"],
    )

    for old_sid in evicted_sids:
        if old_sid != session_id:
            await hub.broadcast_devices(old_sid)
            await hub.sync_live_view(old_sid)

    await hub.broadcast_devices(session_id)
    await hub.sync_live_view(session_id)
    if is_cal_channel:
        if hub.calibration_state.get("active"):
            await hub._send_text_locked(
                ws,
                meta,
                json.dumps({"type": "rig_calibration_update", "calibration_run": dict(hub.calibration_state)}),
            )
    else:
        if norm_role == "studio" and hub.vibration_state.get("active"):
            await hub._send_text_locked(
                ws,
                meta,
                json.dumps({"type": "rig_vibration_update", "vibration_run": dict(hub.vibration_state)}),
            )
        open_id = _open_project_id()
        if open_id and open_id != session_id:
            # A phone or page coming back after another project was opened
            await hub._send_text_locked(
                ws,
                meta,
                json.dumps({
                    "type": "project_opened",
                    "session_id": open_id,
                    "session_name": _load_session(open_id)["name"],
                }),
            )
        elif norm_role == "single" and session_id in hub.pending_zoom_reset_sessions:
            hub.pending_zoom_reset_sessions.discard(session_id)
            try:
                has_frames = bool(_load_session(session_id).get("frames"))
            except HTTPException:
                has_frames = False
            if not has_frames:
                await hub._send_text_locked(
                    ws,
                    meta,
                    json.dumps({"type": "set_zoom", "zoom": 1.0}),
                )

    last_live_frame_at = 0.0
    close_code: Optional[int] = None
    close_reason: str = ""
    try:
        while True:
            packet = await ws.receive()
            if packet["type"] == "websocket.disconnect":
                close_code = packet.get("code")
                close_reason = str(packet.get("reason") or "")
                break
            frame = packet.get("bytes")
            if frame is not None:
                # Binary packets are live-view JPEGs: relayed to open Studio pages, never written to disk
                now = time.monotonic()
                if (
                    meta["role"] == "single"
                    and len(frame) <= MAX_LIVE_FRAME_BYTES
                    and frame[:3] == b"\xff\xd8\xff"
                    and now - last_live_frame_at >= MIN_LIVE_FRAME_INTERVAL_S
                    and hub.live_view_active(session_id)
                ):
                    last_live_frame_at = now
                    hub.relay_live_frame(session_id, frame)
                continue
            raw = packet.get("text") or ""
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue
            mtype = msg.get("type")

            if mtype == "clock_ping":
                await hub._send_text_locked(
                    ws,
                    meta,
                    json.dumps({
                        "type": "clock_pong",
                        "t0": msg.get("t0"),
                        "server_time_ms": _now_ms(),
                    }),
                )
                # Keep paired phones up to date on where to find Studio, e.g. after USB-C is plugged in
                if "addresses_sent" not in meta:
                    continue
                if hub.active_autoscan_session() is None:
                    hub.refresh_network_soon(max_age_s=30.0)
                addresses = hub.studio_addresses()
                if meta["addresses_sent"] != addresses:
                    meta["addresses_sent"] = addresses
                    await hub._send_text_locked(
                        ws,
                        meta,
                        json.dumps({"type": "studio_addresses", "addresses": addresses}),
                    )
            elif mtype == "hello" and meta["role"] == "single":
                # Native app handshake. Browsers and older clients never send it, so they see no new messages.
                hello_iid = _sanitize_instance_id(msg.get("instance_id"))
                if hello_iid:
                    meta["instance_id"] = hello_iid
                    hello_evicted = await hub.evict_duplicate_instance(hello_iid, ws)
                    for old_sid in hello_evicted:
                        if old_sid != session_id:
                            await hub.broadcast_devices(old_sid)
                            await hub.sync_live_view(old_sid)
                meta["supports_live_view"] = bool(msg.get("supports_live_view", False))
                meta["supports_continuous_sweep"] = bool(msg.get("supports_continuous_sweep", False))
                _update_camera_status(meta, msg)
                meta["addresses_sent"] = hub.studio_addresses()
                if is_cal_channel:
                    hello_payload: Dict[str, Any] = {
                        "type": "studio_hello",
                        "session_name": "AutoRig Calibration",
                        "frame_count": 0,
                        "addresses": meta["addresses_sent"],
                        "calibration_mode": True,
                    }
                else:
                    try:
                        session_data = _load_session(session_id)
                    except HTTPException:
                        session_data = {}
                    hello_payload = {
                        "type": "studio_hello",
                        "session_name": session_data.get("name"),
                        "frame_count": len(session_data.get("frames", [])),
                        "addresses": meta["addresses_sent"],
                    }
                await hub._send_text_locked(ws, meta, json.dumps(hello_payload))
                await hub.broadcast_devices(session_id)
                await hub.sync_live_view(session_id)
            elif mtype == "set_live_view":
                if bool(msg.get("enabled", False)):
                    hub.live_view_sessions.add(session_id)
                else:
                    hub.live_view_sessions.discard(session_id)
                await hub.broadcast_devices(session_id)
                await hub.sync_live_view(session_id)
            elif mtype == "imu_batch" and meta.get("role") == "single":
                clean_samples = rig_vibration.sanitize_imu_samples(msg.get("samples"), max_samples=120)
                if clean_samples:
                    buf_key = f"{session_id}:{id(ws)}"
                    buf = hub.imu_buffers.get(buf_key)
                    if buf is None:
                        buf = deque(maxlen=1500)
                        hub.imu_buffers[buf_key] = buf
                    buf.extend(clean_samples)
                    hub.imu_last_rx_mono[buf_key] = time.monotonic()
                    meta["imu_available"] = True
                    src = _sanitize_short_token(msg.get("source"))
                    if src is not None:
                        meta["imu_source"] = src.lower()
                    rec_target = hub.imu_recording_target
                    if rec_target is not None and len(rec_target) < hub.imu_recording_max_samples:
                        room = hub.imu_recording_max_samples - len(rec_target)
                        rec_target.extend(clean_samples[:room])
            elif mtype == "shutter_captured" and meta.get("role") == "single":
                pid = str(msg.get("pair_id") or "").strip()[:64]
                if pid:
                    shutter_ev = hub.shutter_waiters.get((session_id, pid))
                    if shutter_ev is not None:
                        shutter_ev.set()
                    if hub.calibration_active_run_id:
                        cal_sh_ev = hub.calibration_shutter_waiters.get((hub.calibration_active_run_id, pid))
                        if cal_sh_ev is not None:
                            cal_sh_ev.set()
            elif mtype == "device_status":
                raw_dev_name = msg.get("device_name")
                if isinstance(raw_dev_name, str) and raw_dev_name.strip():
                    meta["device_name"] = _sanitize_paired_device_name(raw_dev_name)
                meta["rtt_ms"] = msg.get("rtt_ms")
                meta["clock_offset_ms"] = msg.get("clock_offset_ms")
                meta["resolution"] = msg.get("resolution")
                meta["ready"] = bool(msg.get("ready", True))
                pending = msg.get("pending_uploads")
                meta["pending_uploads"] = max(0, min(9999, pending)) if isinstance(pending, int) else 0
                _update_camera_status(meta, msg)
                await hub.broadcast_devices(session_id)
            elif mtype == "phone_status" and meta.get("role") == "single":
                raw_dev_name = msg.get("device_name")
                if isinstance(raw_dev_name, str) and raw_dev_name.strip():
                    meta["device_name"] = _sanitize_paired_device_name(raw_dev_name)
                if "resolution" in msg:
                    meta["resolution"] = msg.get("resolution")
                if "ready" in msg:
                    meta["ready"] = bool(msg.get("ready"))
                pending = msg.get("pending_uploads")
                if isinstance(pending, int) and not isinstance(pending, bool):
                    meta["pending_uploads"] = max(0, min(9999, pending))
                _update_camera_status(meta, msg)
                await hub.broadcast_devices(session_id)
            elif mtype == "set_capture_profile" and meta.get("role") == "studio":
                profile = str(msg.get("profile") or "").strip().lower()
                if profile in _CAPTURE_PROFILES:
                    await hub.broadcast(
                        session_id,
                        {
                            "type": "set_capture_profile",
                            "profile": profile,
                            "lock_ae_wb": bool(msg.get("lock_ae_wb", profile == "photometric_4led")),
                        },
                        roles={"single"},
                    )
            elif mtype == "trigger_capture":
                # Low-latency 1-phone shutter trigger
                try:
                    async with hub.session_lock(session_id):
                        data = _load_session(session_id)
                        lead_ms = max(40, min(2000, int(msg.get("lead_ms", 90))))
                        data["pair_counter"] = int(data.get("pair_counter", 0)) + 1
                        pair_id = f"shot_{data['pair_counter']:03d}"
                        _save_session(session_id, data)
                except HTTPException:
                    continue

                fire_at = _now_ms() + lead_ms
                await hub.broadcast(
                    session_id,
                    {
                        "type": "fire_shutter",
                        "pair_id": pair_id,
                        "capture_mode": "single",
                        "fire_at_server_ms": fire_at,
                        "server_now_ms": _now_ms(),
                    },
                    roles={"single", "studio"},
                )
            elif mtype == "set_torch" and meta.get("role") == "studio":
                await hub.broadcast(
                    session_id,
                    {"type": "set_torch", "enabled": bool(msg.get("enabled", False))},
                    roles={"single"},
                )
            elif mtype == "set_zoom" and meta.get("role") == "studio":
                zoom = _parse_zoom(msg.get("zoom"), 0.5, 10.0)
                if zoom is not None:
                    hub.pending_zoom_reset_sessions.discard(session_id)
                    await hub.broadcast(session_id, {"type": "set_zoom", "zoom": zoom}, roles={"single"})
            elif mtype == "set_focus" and meta.get("role") == "studio":
                focus_cmd = _parse_set_focus_command(msg)
                if focus_cmd is not None:
                    await hub.broadcast(session_id, focus_cmd, roles={"single"})
            elif mtype == "focus_complete" and meta.get("role") == "single":
                _update_camera_status(meta, {**msg, "focus_busy": False})
                await hub.broadcast_devices(session_id)
                focus_ev = hub.focus_waiters.get(session_id)
                if focus_ev is not None:
                    focus_ev.set()
            elif mtype == "set_exposure_bias" and meta.get("role") == "studio":
                ev_bias = _parse_exposure_bias(msg.get("ev_bias"), low=-2.0, high=2.0, strict_bounds=True)
                if ev_bias is not None:
                    await hub.broadcast(
                        session_id,
                        {"type": "set_exposure_bias", "ev_bias": ev_bias},
                        roles={"single"},
                    )
    except WebSocketDisconnect as exc:
        close_code = exc.code
        close_reason = str(getattr(exc, "reason", None) or "")
    except Exception as exc:
        close_code = 1011
        close_reason = type(exc).__name__
    finally:
        popped = hub.clients.get(session_id, {}).pop(ws, None)
        if popped is not None:
            hub.record_phone_disconnect(session_id, popped)
            if not any(
                isinstance(m, dict) and m.get("role") == "single"
                for m in hub.clients.get(session_id, {}).values()
            ):
                focus_ev = hub.focus_waiters.get(session_id)
                if focus_ev is not None:
                    focus_ev.set()
        live_task = meta.get("live_task")
        if live_task is not None:
            live_task.cancel()
        if not meta.get("disconnect_logged"):
            meta["disconnect_logged"] = True
            _append_connection_log(
                "WS_DISCONNECT",
                role=meta.get("role", "unknown"),
                session=session_id,
                ip=meta.get("client_ip", "unknown"),
                code=meta.get("evicted_code", close_code if close_code is not None else 1000),
                reason=meta.get("evicted_reason") or close_reason or "closed",
            )
        if popped is not None:
            await hub.broadcast_devices(session_id)
            await hub.sync_live_view(session_id)


def run_server() -> None:
    import uvicorn

    load_repo_dotenv()
    host = os.environ.get("ORBITSCAN_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port = int(os.environ.get("ORBITSCAN_PORT", "8443"))
    # Notice within ~40 s when a phone drops off without saying goodbye (cable pulled, out of Wi-Fi range),
    # while riding out transient 15-20 s Wi-Fi stalls and heavy mesh work without zombie disconnects
    ws_keepalive: Dict[str, Any] = {"ws_ping_interval": 10.0, "ws_ping_timeout": 30.0}
    no_tls = os.environ.get("ORBITSCAN_NO_TLS", "0") == "1"
    hub.refresh_network_state(force=True)
    lan_ip = hub.lan_ip
    hub.port = port
    try:
        SCANS_DIR.mkdir(parents=True, exist_ok=True)
        with (SCANS_DIR / "_connection.log").open("a", encoding="utf-8") as fh:
            fh.write(
                f"{datetime.now().isoformat(timespec='seconds')} SERVER_START "
                f"proto={'http' if no_tls else 'https'} lan_ip={lan_ip} usb_ip={hub.usb_ip} port={port}\n"
            )
    except OSError:
        pass

    if no_tls:
        hub.protocol = "http"
        print(f"\n  OrbitScan Studio running at http://{lan_ip}:{port} (TLS disabled)\n")
        uvicorn.run(app, host=host, port=port, log_level="info", timeout_graceful_shutdown=2, **ws_keepalive)
    else:
        cert_path, key_path, lan_ip = ensure_tls_certificate(
            CERTS_DIR,
            lan_ip=lan_ip,
            extra_ips=hub.all_local_ips,
        )
        hub.lan_ip = lan_ip
        hub.protocol = "https"
        print("\n" + "=" * 72)
        print(f"  OrbitScan Studio v{APP_VERSION} — Single-iPhone Motorized 3D Scanning Hub")
        print(f"  Mac Studio UI : https://localhost:{port}  (or https://{lan_ip}:{port})")
        if hub.usb_ip:
            print(f"  USB-C Direct  : https://{hub.usb_ip}:{port}/phone")
        print("  iPhone Scanner: Scan the QR code on Studio UI (or open /phone)")
        print("  Note: On first visit, accept the local self-signed TLS certificate.")
        print("=" * 72 + "\n")
        uvicorn_kwargs: Dict[str, Any] = {
            "host": host,
            "port": port,
            "ssl_certfile": str(cert_path),
            "ssl_keyfile": str(key_path),
            "log_level": "info",
            "timeout_graceful_shutdown": 2,
            **ws_keepalive,
        }
        if "ssl_context_factory" in inspect.signature(uvicorn.Config.__init__).parameters:
            def _get_ips() -> tuple[str, List[str]]:
                hub.refresh_network_state()
                return hub.lan_ip, list(hub.all_local_ips)

            def _ssl_context_factory(_cfg: Any, default_factory: Any) -> Any:
                return build_reloading_ssl_context(
                    CERTS_DIR,
                    _get_ips,
                    base_context_factory=default_factory,
                )

            uvicorn_kwargs["ssl_context_factory"] = _ssl_context_factory

        uvicorn.run(app, **uvicorn_kwargs)


if __name__ == "__main__":
    run_server()
