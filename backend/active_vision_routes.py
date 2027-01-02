# SPDX-License-Identifier: AGPL-3.0-or-later
"""Active-Vision Backend Routes & Optics Safety for OrbitScan Studio (Track AV-2).

Provides fail-closed HTTP endpoints for AI-driven Next-Best-View (NBV) planning,
targeted close-up CAD inspection (`purpose="cad_inspect"`), and sequential NBV
mesh capture (`purpose="mesh_nbv"`):

- `GET  /api/sessions/{session_id}/active-vision/status`
- `POST /api/sessions/{session_id}/active-vision/arm`
- `POST /api/sessions/{session_id}/active-vision/plan-nbv`
- `POST /api/sessions/{session_id}/active-vision/capture`
- `POST /api/sessions/{session_id}/active-vision/execute-nbv`

Safety invariants (all fail-closed):
1. `ORBITSCAN_ALLOW_AI_RIG_CONTROL` environment variable MUST equal `"1"`
   (`HTTP 403` otherwise) for arming and any hardware motion / capture.
2. Per-session explicit arming flag `active_vision_armed: bool` in `session.json`
   MUST be `True` (`HTTP 403` otherwise) for `/capture` and `/execute-nbv`.
3. Rig must be connected (`HTTP 400`), `arm_homed == True` (`HTTP 409`), and no
   Auto-Scan, calibration run, or other active-vision capture may be active
   (`HTTP 409`).
4. `arm_deg` is strictly validated and clamped within `[15.0, 65.0]°`.
5. `hub.rig._stop_requested` emergency stop is checked before every move and
   every shutter trigger, and during settle/upload waits.
6. Per-session shot budget (`active_vision_shots_used`) enforces hard caps of
   `12` for `cad_inspect` and `24` for `mesh_nbv` (`HTTP 429` on exceed).
7. Every capture / execute-nbv flow runs inside `try / finally:` that ALWAYS
   resets phone `torch=false`, `zoom=1.0`, `focus_position="auto"`,
   `ev_bias=0.0`, and rig `led_mask=0` (best-effort with warning logs).
8. `purpose="cad_inspect"` writes ONLY under `scans/{sid}/cad_job/active_closeups/`
   via `_ingest_frame` upload interception (with pre-resolve symlink checks +
   `ensure_within_dir`) and NEVER mutates `session["frames"]`.
   `purpose="mesh_nbv"` ingests cleanly into `scans/{sid}/frames/` with
   `rig_pose` and `active_vision_nbv=True`.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timezone
import importlib
import inspect
import json
import logging
import math
import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
import uuid

import numpy as np
from fastapi import APIRouter, Body, HTTPException

from backend import notifier
from backend.cad_adapters import ai_rig_control_source as _cad_ai_rig_control_source
from backend.part_models import pick_part_model
from backend.process_launcher import run_cmd as _run_cmd
from backend.rig_controller import RigNotHomedError
from backend.security import ensure_within_dir, read_upload_limited

logger = logging.getLogger(__name__)

router = APIRouter()

ENV_ALLOW_AI_RIG_CONTROL = "ORBITSCAN_ALLOW_AI_RIG_CONTROL"

ARM_DEG_MIN = 15.0
ARM_DEG_MAX = 65.0
TURNTABLE_DEG_ABS_MAX = 3600.0

DEFAULT_MAX_SHOTS = 12
MAX_SHOTS_CAD_INSPECT = 12
MAX_SHOTS_MESH_NBV = 24
MAX_SHOTS_USER_CAP = 100

ZOOM_MIN = 0.5
ZOOM_MAX = 8.0
EV_BIAS_MIN = -2.0
EV_BIAS_MAX = 2.0
FOCUS_MIN = 0.0
FOCUS_MAX = 1.0
LED_MASK_MIN = 0
LED_MASK_MAX = 15
ALLOWED_ONE_HOT_LED_MASKS = frozenset({0, 1, 2, 4, 8})
SETTLE_MS_MIN = 0
SETTLE_MS_MAX = 3000
DEFAULT_SETTLE_MS = 400
UPLOAD_TIMEOUT_MIN_S = 0.05
UPLOAD_TIMEOUT_MAX_S = 60.0
DEFAULT_UPLOAD_TIMEOUT_S = 15.0

VALID_PURPOSES = frozenset({"cad_inspect", "mesh_nbv"})
ALLOWED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff"})

_CTX: Dict[str, Any] = {}
_ACTIVE_VISION_BUSY_SESSION: Optional[str] = None
_ACTIVE_VISION_ACTIVITY: Optional[Dict[str, Any]] = None


def get_busy_session() -> Optional[str]:
    """Return the session_id currently holding the Active Vision hardware lock, or None."""
    return _ACTIVE_VISION_BUSY_SESSION


def get_active_vision_activity() -> Optional[Dict[str, Any]]:
    """Return a shallow copy of the current live Active Vision activity, or None."""
    if not isinstance(_ACTIVE_VISION_ACTIVITY, dict):
        return None
    return dict(_ACTIVE_VISION_ACTIVITY)


def _format_optics_summary(optics: Dict[str, Any]) -> str:
    """Format a concise plain-English summary of camera/LED settings."""
    parts: List[str] = []
    zoom = optics.get("zoom_factor")
    if zoom is not None:
        try:
            zv = float(zoom)
            if math.isfinite(zv):
                parts.append(f"{zv:.1f}× zoom")
        except (TypeError, ValueError):
            pass
    if optics.get("torch") is True:
        parts.append("Torch ON")
    led_mask = optics.get("led_mask")
    if isinstance(led_mask, int) and not isinstance(led_mask, bool) and led_mask > 0:
        quad = {1: "Q1", 2: "Q2", 4: "Q3", 8: "Q4"}.get(led_mask, f"mask {led_mask}")
        parts.append(f"LED {quad}")
    fp = optics.get("focus_position")
    if isinstance(fp, (int, float)) and not isinstance(fp, bool) and math.isfinite(float(fp)):
        parts.append(f"Focus {float(fp):.2f}")
    ev = optics.get("ev_bias")
    if isinstance(ev, (int, float)) and not isinstance(ev, bool) and math.isfinite(float(ev)) and abs(float(ev)) >= 0.05:
        parts.append(f"EV {float(ev):+.1f}")
    return " · ".join(parts) if parts else "1.0× default optics"


async def _emit_active_vision_activity(session_id: str, activity: Dict[str, Any]) -> None:
    """Update live in-memory activity state and best-effort broadcast `active_vision_update`."""
    global _ACTIVE_VISION_ACTIVITY
    payload = dict(activity)
    payload.setdefault("session_id", session_id)
    payload["updated_at"] = round(time.time(), 3)
    _ACTIVE_VISION_ACTIVITY = payload if payload.get("active") else None

    ctx_hub = _CTX.get("get_hub")
    if not callable(ctx_hub):
        return
    try:
        hub = ctx_hub()
    except Exception:
        return
    clients = getattr(hub, "clients", None)
    targets = set(clients.keys()) if isinstance(clients, dict) else set()
    targets.add(session_id)
    msg = {
        "type": "active_vision_update",
        "session_id": session_id,
        "activity": dict(payload),
    }
    for sid in targets:
        try:
            await hub.broadcast(sid, msg)
        except Exception as exc:
            logger.debug("Active-vision WS broadcast skipped for session=%s: %s", sid, exc)


def bind(
    *,
    get_hub: Callable[[], Any],
    get_scans_dir: Callable[[], Path],
    session_dir: Callable[[str], Path],
    load_session: Callable[[str], Dict[str, Any]],
    save_session: Callable[[str, Dict[str, Any]], None],
    now_ms: Callable[[], float],
    load_global_rig_calibration: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
) -> None:
    """Bind server runtime callbacks so this router stays decoupled from `server.py`."""
    _CTX.update(
        {
            "get_hub": get_hub,
            "get_scans_dir": get_scans_dir,
            "session_dir": session_dir,
            "load_session": load_session,
            "save_session": save_session,
            "now_ms": now_ms,
            "load_global_rig_calibration": load_global_rig_calibration,
        }
    )


def _require_ctx(key: str) -> Any:
    val = _CTX.get(key)
    if val is None:
        raise RuntimeError(f"active_vision_routes not bound: missing '{key}'")
    return val


# ---------------------------------------------------------------------------
# Fail-closed validation & security helpers
# ---------------------------------------------------------------------------


def ai_rig_control_source() -> str:
    """Return effective AI rig control consent source ('env_enabled'|'env_disabled'|'ui_consent'|'default_off')."""
    get_scans_dir = _CTX.get("get_scans_dir")
    scans_dir = Path(get_scans_dir()) if callable(get_scans_dir) else None
    return _cad_ai_rig_control_source(scans_dir=scans_dir)


def is_ai_rig_control_enabled() -> bool:
    """Return True when ORBITSCAN_ALLOW_AI_RIG_CONTROL == '1' or UI consent is saved (and env is not locked off)."""
    return ai_rig_control_source() in ("env_enabled", "ui_consent")


def _require_ai_rig_control_env() -> None:
    if not is_ai_rig_control_enabled():
        raise HTTPException(
            status_code=403,
            detail=(
                "Active-vision rig control is disabled by default. "
                "Enable AI Rig Control in OrbitScan Settings "
                f"or set {ENV_ALLOW_AI_RIG_CONTROL}=1 to enable."
            ),
        )


def _parse_strict_bool(raw: Any, name: str) -> bool:
    if not isinstance(raw, bool):
        raise HTTPException(status_code=400, detail=f"{name} must be a boolean")
    return raw


def _parse_strict_int(
    raw: Any,
    name: str,
    *,
    low: Optional[int] = None,
    high: Optional[int] = None,
) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise HTTPException(status_code=400, detail=f"{name} must be an integer")
    if low is not None and raw < low:
        raise HTTPException(status_code=400, detail=f"{name} must be >= {low}")
    if high is not None and raw > high:
        raise HTTPException(status_code=400, detail=f"{name} must be <= {high}")
    return raw


def _parse_strict_float(
    raw: Any,
    name: str,
    *,
    low: Optional[float] = None,
    high: Optional[float] = None,
) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise HTTPException(status_code=400, detail=f"{name} must be a finite number")
    try:
        val = float(raw)
    except OverflowError as exc:
        raise HTTPException(status_code=400, detail=f"{name} must be a finite number") from exc
    if not math.isfinite(val):
        raise HTTPException(status_code=400, detail=f"{name} must be a finite number")
    if low is not None and val < low:
        raise HTTPException(status_code=400, detail=f"{name} must be >= {low}")
    if high is not None and val > high:
        raise HTTPException(status_code=400, detail=f"{name} must be <= {high}")
    return val


def _parse_arm_deg(raw: Any, name: str = "arm_deg") -> float:
    val = _parse_strict_float(raw, name, low=ARM_DEG_MIN, high=ARM_DEG_MAX)
    return round(val, 2)


def _shortest_turntable_target_deg(current_deg: float, target_deg: float) -> float:
    """Unwrap `target_deg` to the nearest equivalent angle within +-180 deg of `current_deg`."""
    cur = float(current_deg)
    tgt = float(target_deg)
    if abs(tgt - cur) <= 180.0:
        return round(tgt, 3)
    delta = ((tgt - cur + 180.0) % 360.0) - 180.0
    if abs(delta + 180.0) < 1e-9:
        delta = 180.0
    return round(cur + delta, 3)


def _clamp_arm_deg(val: float) -> float:
    return round(max(ARM_DEG_MIN, min(ARM_DEG_MAX, float(val))), 2)


def _parse_turntable_deg(raw: Any, name: str = "turntable_deg") -> float:
    val = _parse_strict_float(raw, name, low=-TURNTABLE_DEG_ABS_MAX, high=TURNTABLE_DEG_ABS_MAX)
    return round(val % 360.0, 2)


def _parse_one_hot_led_mask(raw: Any, name: str = "led_mask") -> int:
    """Validate AI-driven LED mask strictly to one-hot {0, 1, 2, 4, 8} (popcount <= 1) for 5V rail safety."""
    val = _parse_strict_int(raw, name, low=LED_MASK_MIN, high=LED_MASK_MAX)
    if val not in ALLOWED_ONE_HOT_LED_MASKS or val.bit_count() > 1:
        raise HTTPException(
            status_code=400,
            detail=f"{name} must be one-hot (0, 1, 2, 4, or 8; at most 1 LED quadrant active for 5V rail safety)",
        )
    return val


def _resolve_rig_calibration(session_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return session rig calibration when present and valid, else global SCANS_DIR/_rig_calibration.json."""
    sess_cal = session_data.get("rig_calibration")
    if isinstance(sess_cal, dict) and sess_cal.get("valid") is not False:
        return sess_cal
    loader = _CTX.get("load_global_rig_calibration")
    if callable(loader):
        try:
            loaded = loader()
            if isinstance(loaded, dict) and loaded.get("valid") is not False:
                return loaded
        except Exception:
            pass
    get_scans_dir = _CTX.get("get_scans_dir")
    if callable(get_scans_dir):
        try:
            scans_dir = Path(get_scans_dir())
            if scans_dir.is_symlink():
                return None
            raw_path = scans_dir / "_rig_calibration.json"
            if raw_path.is_symlink():
                return None
            safe_path = ensure_within_dir(scans_dir, raw_path)
            if safe_path.is_file() and not safe_path.is_symlink() and safe_path.stat().st_size <= 256 * 1024:
                parsed = json.loads(safe_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and parsed.get("valid") is not False:
                    return parsed
        except (OSError, ValueError, TypeError):
            return None
    return None


def _parse_purpose(raw: Any) -> str:
    if raw is None:
        return "cad_inspect"
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="purpose must be 'cad_inspect' or 'mesh_nbv'")
    norm = raw.strip().lower()
    if norm not in VALID_PURPOSES:
        raise HTTPException(status_code=400, detail="purpose must be 'cad_inspect' or 'mesh_nbv'")
    return norm


def _parse_focus_settings(
    raw_mode: Any,
    raw_position: Any,
) -> Tuple[str, Union[str, float]]:
    """Validate focus_mode ('auto'|'manual') and focus_position (0.0..1.0 or 'auto')."""
    mode: Optional[str] = None
    if raw_mode is not None:
        if not isinstance(raw_mode, str):
            raise HTTPException(status_code=400, detail="focus_mode must be 'auto' or 'manual'")
        mode = raw_mode.strip().lower()
        if mode not in ("auto", "manual"):
            raise HTTPException(status_code=400, detail="focus_mode must be 'auto' or 'manual'")

    if raw_position is None:
        if mode == "manual":
            raise HTTPException(
                status_code=400,
                detail="focus_position (0.0..1.0) is required when focus_mode='manual'",
            )
        return ("auto", "auto")

    if isinstance(raw_position, str):
        if raw_position.strip().lower() == "auto":
            if mode == "manual":
                raise HTTPException(
                    status_code=400,
                    detail="focus_position must be a float in [0.0, 1.0] when focus_mode='manual'",
                )
            return ("auto", "auto")
        raise HTTPException(
            status_code=400,
            detail="focus_position must be a finite float in [0.0, 1.0] or 'auto'",
        )

    pos = _parse_strict_float(raw_position, "focus_position", low=FOCUS_MIN, high=FOCUS_MAX)
    pos_rounded = round(pos, 4)
    if mode == "auto":
        return ("auto", "auto")
    return ("manual", pos_rounded)


def _parse_vec3(raw: Any, name: str) -> List[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise HTTPException(status_code=400, detail=f"{name} must be a 3-element numeric vector")
    return [_parse_strict_float(v, f"{name}[{i}]") for i, v in enumerate(raw)]


def _parse_mat4x4(raw: Any, name: str = "canonical_to_mat_4x4") -> List[List[float]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise HTTPException(status_code=400, detail=f"{name} must be a 4x4 numeric matrix")
    rows: List[List[float]] = []
    for r_idx, row in enumerate(raw):
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            raise HTTPException(status_code=400, detail=f"{name}[{r_idx}] must have 4 finite numbers")
        rows.append([_parse_strict_float(v, f"{name}[{r_idx}][{c_idx}]") for c_idx, v in enumerate(row)])
    return rows


def _reject_symlink_chain(path: Path, anchor: Path, label: str) -> Path:
    """Reject symlinks on `path` or any component up to `anchor`, then verify `ensure_within_dir`."""
    cand = Path(path)
    anc = Path(anchor)
    if anc.is_symlink():
        raise HTTPException(status_code=400, detail=f"Refusing symlink anchor for {label}")
    if cand.is_symlink():
        raise HTTPException(status_code=400, detail=f"Refusing symlink for {label}")

    anc_res = anc.resolve()
    cur = cand
    for _ in range(64):
        if cur.is_symlink():
            raise HTTPException(status_code=400, detail=f"Refusing symlink in path for {label}")
        if cur == anc or cur.parent == cur:
            break
        try:
            if cur.exists() and cur.resolve() == anc_res:
                break
        except OSError:
            pass
        cur = cur.parent

    try:
        return ensure_within_dir(anc, cand)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Path escapes allowed directory for {label}") from exc


def _resolve_active_closeups_dir(sdir: Path, *, create: bool = False) -> Path:
    """Validate and optionally create `scans/{sid}/cad_job/active_closeups/` with strict symlink hygiene."""
    scans_dir = Path(_require_ctx("get_scans_dir")())
    _reject_symlink_chain(sdir, scans_dir, "session directory")
    cad_job_dir = sdir / "cad_job"
    closeups_dir = cad_job_dir / "active_closeups"
    _reject_symlink_chain(cad_job_dir, sdir, "cad_job directory")
    resolved = _reject_symlink_chain(closeups_dir, sdir, "active_closeups directory")
    if create:
        cad_job_dir.mkdir(parents=True, exist_ok=True)
        closeups_dir.mkdir(parents=True, exist_ok=True)
        resolved = _reject_symlink_chain(closeups_dir, sdir, "active_closeups directory")
    return resolved


def _resolve_session_scan_mesh(session_id: str) -> Tuple[Path, str]:
    """Resolve the best scan mesh via `pick_part_model` with strict symlink rejection."""
    scans_dir = Path(_require_ctx("get_scans_dir")())
    sdir = Path(_require_ctx("session_dir")(session_id))
    _reject_symlink_chain(sdir, scans_dir, "session directory")
    out_dir = sdir / "output"
    _reject_symlink_chain(out_dir, sdir, "session output directory")
    model = pick_part_model(out_dir, include_cad=False)
    if model is None:
        model = pick_part_model(out_dir, include_cad=True)
    if model is None:
        raise HTTPException(
            status_code=404,
            detail="No reconstructed scan mesh found for this session.",
        )
    safe_mesh = _reject_symlink_chain(model.path, out_dir, "scan mesh")
    if not safe_mesh.is_file():
        raise HTTPException(status_code=404, detail="Scan mesh file not found.")
    return safe_mesh, model.source


def _read_stored_max_shots(session_data: Dict[str, Any]) -> int:
    """Read stored per-session AI shot allowance, preserving explicit 0 cleanly."""
    raw_max = session_data.get("active_vision_max_shots")
    if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max >= 0:
        return min(MAX_SHOTS_USER_CAP, raw_max)
    return DEFAULT_MAX_SHOTS


def _effective_shot_limit(session_data: Dict[str, Any], purpose: str) -> int:
    """Return the effective shot cap for `purpose`, honoring explicit user overrides in 0..MAX_SHOTS_USER_CAP."""
    hard_max = MAX_SHOTS_MESH_NBV if purpose == "mesh_nbv" else MAX_SHOTS_CAD_INSPECT
    raw_max = session_data.get("active_vision_max_shots")
    explicit = bool(session_data.get("active_vision_max_shots_explicit", False))
    if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max >= 0:
        if explicit:
            return min(MAX_SHOTS_USER_CAP, raw_max)
        if raw_max != DEFAULT_MAX_SHOTS:
            return min(raw_max, hard_max)
    return hard_max


def _nonneg_int_or_none(raw: Any) -> Optional[int]:
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
        return raw
    return None


def _read_shot_counters(session_data: Dict[str, Any]) -> Tuple[int, int, int]:
    """Return `(cad_shots_used, nbv_shots_used, total_shots_used)`.

    Maintains separate `cad_inspect` and `mesh_nbv` budgets while staying 100%
    backward-compatible with legacy sessions (and tests) that only set
    `active_vision_shots_used`.
    """
    raw_cad = _nonneg_int_or_none(session_data.get("active_vision_cad_shots_used"))
    raw_nbv = _nonneg_int_or_none(session_data.get("active_vision_nbv_shots_used"))
    raw_legacy = _nonneg_int_or_none(session_data.get("active_vision_shots_used"))
    legacy = raw_legacy if raw_legacy is not None else 0

    if raw_cad is None and raw_nbv is None:
        return legacy, legacy, legacy

    cad = raw_cad if raw_cad is not None else 0
    nbv = raw_nbv if raw_nbv is not None else 0
    split_total = cad + nbv
    if legacy > split_total:
        delta = legacy - split_total
        return cad + delta, nbv + delta, legacy
    return cad, nbv, max(split_total, legacy)


def _shot_counter_fields(session_data: Dict[str, Any]) -> Dict[str, int]:
    """Build split shot counter summary fields for Active Vision HTTP responses."""
    cad_used, nbv_used, total_used = _read_shot_counters(session_data)
    cad_limit = _effective_shot_limit(session_data, "cad_inspect")
    nbv_limit = _effective_shot_limit(session_data, "mesh_nbv")
    return {
        "cad_shots_used": cad_used,
        "nbv_shots_used": nbv_used,
        "total_shots_used": total_used,
        "cad_shots_remaining": max(0, cad_limit - cad_used),
        "nbv_shots_remaining": max(0, nbv_limit - nbv_used),
    }


def _increment_shot_counter(session_data: Dict[str, Any], purpose: str) -> Tuple[int, Dict[str, int]]:
    """Increment the split shot counter for `purpose` and legacy total counter in `session_data`."""
    raw_cad = _nonneg_int_or_none(session_data.get("active_vision_cad_shots_used"))
    raw_nbv = _nonneg_int_or_none(session_data.get("active_vision_nbv_shots_used"))
    cad_before, nbv_before, _ = _read_shot_counters(session_data)
    if purpose == "cad_inspect":
        new_cad = cad_before + 1
        new_nbv = raw_nbv if raw_nbv is not None else 0
        purpose_used = new_cad
    else:
        new_nbv = nbv_before + 1
        new_cad = raw_cad if raw_cad is not None else 0
        purpose_used = new_nbv
    new_total = new_cad + new_nbv
    session_data["active_vision_cad_shots_used"] = new_cad
    session_data["active_vision_nbv_shots_used"] = new_nbv
    session_data["active_vision_shots_used"] = new_total
    return purpose_used, _shot_counter_fields(session_data)


def _atomic_write_text_safe(target: Path, anchor: Path, text: str, label: str) -> Path:
    """Atomically write UTF-8 text via temp file + `os.replace` with pre-resolve symlink checks."""
    safe_target = _reject_symlink_chain(target, anchor, label)
    tmp_path = _reject_symlink_chain(
        safe_target.parent / f".{safe_target.name}.{uuid.uuid4().hex[:6]}.tmp",
        anchor,
        f"{label} temp",
    )
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, safe_target)
        return safe_target
    finally:
        if tmp_path.exists() and not tmp_path.is_symlink():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _convert_heif_to_sibling_jpg(src_path: Path, closeups_dir: Path, stem: str) -> Optional[Path]:
    """Best-effort convert a `.heic`/`.heif` close-up into an atomic sibling `<stem>.jpg`."""
    safe_src = _reject_symlink_chain(src_path, closeups_dir, "closeup heif source")
    jpg_target = _reject_symlink_chain(closeups_dir / f"{stem}.jpg", closeups_dir, "closeup sibling jpg")

    # 1. Prefer pillow_heif + Pillow (upright EXIF transpose)
    tmp_pil = _reject_symlink_chain(
        closeups_dir / f".{stem}.{uuid.uuid4().hex[:6]}.pil.jpg",
        closeups_dir,
        "closeup pil temp jpg",
    )
    try:
        import pillow_heif
        from PIL import Image, ImageOps

        pillow_heif.register_heif_opener()
        with Image.open(safe_src) as im:
            rgb = ImageOps.exif_transpose(im).convert("RGB")
            rgb.save(tmp_pil, format="JPEG", quality=92)
        if tmp_pil.is_file() and not tmp_pil.is_symlink() and tmp_pil.stat().st_size > 0:
            os.replace(tmp_pil, jpg_target)
            return jpg_target
    except Exception as exc:
        logger.debug("pillow_heif HEIF->JPEG conversion skipped for %s: %s", safe_src.name, exc)
    finally:
        if tmp_pil.exists() and not tmp_pil.is_symlink():
            try:
                tmp_pil.unlink()
            except OSError:
                pass

    # 2. Fallback to macOS /usr/bin/sips (list-form subprocess, shell=False, timeout=15)
    sips_bin = Path("/usr/bin/sips")
    if sips_bin.is_file() and not sips_bin.is_symlink():
        tmp_sips = _reject_symlink_chain(
            closeups_dir / f".{stem}.{uuid.uuid4().hex[:6]}.sips.jpg",
            closeups_dir,
            "closeup sips temp jpg",
        )
        try:
            proc = _run_cmd(
                [str(sips_bin), "-s", "format", "jpeg", str(safe_src), "--out", str(tmp_sips)],
                shell=False,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                start_new_session=True,
            )
            if proc.returncode == 0 and tmp_sips.is_file() and not tmp_sips.is_symlink() and tmp_sips.stat().st_size > 0:
                os.replace(tmp_sips, jpg_target)
                return jpg_target
        except Exception as exc:
            logger.debug("sips HEIF->JPEG conversion failed for %s: %s", safe_src.name, exc)
        finally:
            if tmp_sips.exists() and not tmp_sips.is_symlink():
                try:
                    tmp_sips.unlink()
                except OSError:
                    pass

    return None


def _solve_closeup_camera_pose(
    rig_cal: Optional[Dict[str, Any]],
    *,
    turntable_deg: float,
    arm_deg: float,
    zoom_factor: float,
    image_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Solve exact camera pose (`K`, `R`, `t`, `T_world_to_cam`, `zoom_factor`) from rig calibration when available."""
    if not isinstance(rig_cal, dict) or not rig_cal:
        return None
    try:
        av_mod = importlib.import_module("backend.active_vision")
    except Exception:
        return None

    is_valid_fn = getattr(av_mod, "_is_valid_rig_calibration", None)
    if callable(is_valid_fn) and not is_valid_fn(rig_cal):
        return None

    predict_fn = getattr(av_mod, "predict_camera_pose", None)
    if not callable(predict_fn):
        try:
            rk_mod = importlib.import_module("backend.rig_kinematics")
            predict_fn = getattr(rk_mod, "predict_camera_pose", None)
        except Exception:
            predict_fn = None
    if not callable(predict_fn):
        return None

    try:
        pred = predict_fn(rig_cal, float(turntable_deg), float(arm_deg))
        if not isinstance(pred, dict):
            return None
        T_raw = pred.get("T_mat_to_cam")
        if T_raw is not None:
            T_mat = np.asarray(T_raw, dtype=np.float64).reshape(4, 4)
        else:
            cam_c = np.asarray(pred["camera_center_mm"], dtype=np.float64).reshape(3)
            look_at_fn = getattr(av_mod, "_look_at_mat_to_cam", None)
            if not callable(look_at_fn):
                return None
            T_mat = np.asarray(look_at_fn(cam_c), dtype=np.float64).reshape(4, 4)

        if T_mat.shape != (4, 4) or not np.all(np.isfinite(T_mat)):
            return None

        # Determine target image dimensions (prefer actual captured image size, else rig calibration size)
        img_w: Optional[int] = None
        img_h: Optional[int] = None
        if image_path is not None and not image_path.is_symlink() and image_path.is_file():
            try:
                from PIL import Image, ImageOps

                with Image.open(image_path) as im:
                    im_up = ImageOps.exif_transpose(im)
                    img_w, img_h = int(im_up.width), int(im_up.height)
            except Exception:
                img_w = img_h = None

        if not img_w or not img_h:
            si = rig_cal.get("solved_intrinsics")
            sz = si.get("image_size") if isinstance(si, dict) else None
            if isinstance(sz, (list, tuple)) and len(sz) == 2 and int(sz[0]) > 0 and int(sz[1]) > 0:
                img_w, img_h = int(sz[0]), int(sz[1])
            else:
                img_w, img_h = 4032, 3024

        resolve_k_fn = getattr(av_mod, "_resolve_projection_intrinsics", None)
        if callable(resolve_k_fn):
            K_eff, dist_vec = resolve_k_fn(
                K=None,
                dist_coeffs=None,
                rig_calibration=rig_cal,
                img_w=img_w,
                img_h=img_h,
                exif_info={},
                zoom_factor=float(zoom_factor),
            )
            K_mat = np.asarray(K_eff, dtype=np.float64).reshape(3, 3)
            dist_list = np.asarray(dist_vec, dtype=np.float64).reshape(-1).tolist()
        else:
            est_fn = getattr(av_mod, "_estimate_base_intrinsics_1x", None)
            if not callable(est_fn):
                return None
            f_1x, _, _ = est_fn(rig_cal, None)
            f_eff = float(f_1x) * float(zoom_factor)
            K_mat = np.array(
                [[f_eff, 0.0, img_w * 0.5], [0.0, f_eff, img_h * 0.5], [0.0, 0.0, 1.0]],
                dtype=np.float64,
            )
            dist_list = [0.0, 0.0, 0.0, 0.0, 0.0]

        if K_mat.shape != (3, 3) or not np.all(np.isfinite(K_mat)):
            return None

        R_mat = T_mat[:3, :3]
        t_vec = T_mat[:3, 3]
        return {
            "K": K_mat.tolist(),
            "R": R_mat.tolist(),
            "t": t_vec.tolist(),
            "T_world_to_cam": T_mat.tolist(),
            "T_mat_to_cam": T_mat.tolist(),
            "dist_coeffs": dist_list,
            "image_size": [int(img_w), int(img_h)],
            "zoom_factor": round(float(zoom_factor), 4),
            "turntable_deg": round(float(turntable_deg), 3),
            "arm_deg": round(float(arm_deg), 3),
        }
    except Exception as exc:
        logger.debug("Active-vision camera_pose solve skipped: %s", exc)
        return None


def _validate_image_ext(filename: Optional[str]) -> str:
    raw = str(filename or "").strip()
    ext = Path(raw).suffix.lower() if raw else ""
    if not ext:
        return ".jpg"
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported image extension '{ext}'.",
        )
    return ext


# ---------------------------------------------------------------------------
# Track AV-1 lazy-import adapter (`backend.active_vision`)
# ---------------------------------------------------------------------------


def _import_active_vision_fn(fn_name: str) -> Callable[..., Any]:
    """Lazy-import `backend.active_vision.<fn_name>`; raise HTTP 503 if Track AV-1 is unavailable."""
    try:
        mod = importlib.import_module("backend.active_vision")
    except (ImportError, ModuleNotFoundError) as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Active-vision geometry module (backend.active_vision) is not available: {exc}",
        ) from exc
    fn = getattr(mod, fn_name, None)
    if not callable(fn):
        raise HTTPException(
            status_code=503,
            detail=f"Active-vision function '{fn_name}' is not available in backend.active_vision.",
        )
    return fn


def _call_with_compatible_kwargs(fn: Callable[..., Any], candidate_kwargs: Dict[str, Any]) -> Any:
    """Call `fn` passing only keyword arguments accepted by its signature (or all if **kwargs present)."""
    sig = inspect.signature(fn)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_var_kw:
        return fn(**candidate_kwargs)
    filtered = {k: v for k, v in candidate_kwargs.items() if k in params}
    return fn(**filtered)


def _to_plain_dict(obj: Any) -> Any:
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        return obj.to_dict()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    return obj


def _clamp_planned_view_arm(view: Any) -> Any:
    plain = _to_plain_dict(view)
    if isinstance(plain, dict) and "arm_deg" in plain:
        raw_arm = plain["arm_deg"]
        if not isinstance(raw_arm, bool) and isinstance(raw_arm, (int, float)) and math.isfinite(float(raw_arm)):
            plain = dict(plain)
            plain["arm_deg"] = _clamp_arm_deg(float(raw_arm))
    return plain


def _normalize_plan_result(raw_plan: Any) -> Dict[str, Any]:
    plain = _to_plain_dict(raw_plan)
    if isinstance(plain, list):
        views = [_clamp_planned_view_arm(v) for v in plain]
        return {"views": views, "view_count": len(views)}
    if isinstance(plain, dict):
        out = dict(plain)
        raw_views = out.get("views")
        if raw_views is None and isinstance(out.get("planned_views"), list):
            raw_views = out["planned_views"]
        if isinstance(raw_views, list):
            views = [_clamp_planned_view_arm(v) for v in raw_views]
            out["views"] = views
            out.setdefault("view_count", len(views))
        else:
            out["views"] = []
            out.setdefault("view_count", 0)
        return out
    raise HTTPException(status_code=500, detail="plan_nbv_mesh_views returned an invalid result type.")


def _invoke_plan_nbv(
    *,
    mesh_path: Path,
    session_dir: Path,
    session_data: Dict[str, Any],
    max_views: int,
    min_views_threshold: int,
    prefer_closeup_zoom: float,
    enable_torch_below_deg: float,
) -> Dict[str, Any]:
    fn = _import_active_vision_fn("plan_nbv_mesh_views")
    frames = session_data.get("frames") or []
    rig_cal = _resolve_rig_calibration(session_data)
    candidate_kwargs: Dict[str, Any] = {
        "mesh_path": str(mesh_path),
        "stl_path": str(mesh_path),
        "session_dir": str(session_dir),
        "session_data": session_data,
        "session_frames": frames,
        "frames": frames,
        "existing_frames": frames,
        "rig_calibration": rig_cal,
        "max_views": max_views,
        "min_views_threshold": min_views_threshold,
        "prefer_closeup_zoom": prefer_closeup_zoom,
        "enable_torch_below_deg": enable_torch_below_deg,
        "arm_bounds_deg": (ARM_DEG_MIN, ARM_DEG_MAX),
        "arm_min_deg": ARM_DEG_MIN,
        "arm_max_deg": ARM_DEG_MAX,
    }
    raw_plan = _call_with_compatible_kwargs(fn, candidate_kwargs)
    return _normalize_plan_result(raw_plan)


def _invoke_solve_aim_pose(
    *,
    target_xyz_mm: List[float],
    normal_xyz: Optional[List[float]],
    feature_span_mm: Optional[float],
    canonical_to_mat_4x4: Optional[List[List[float]]],
    session_data: Dict[str, Any],
    rig_profile: str,
) -> Dict[str, Any]:
    fn = _import_active_vision_fn("solve_aim_pose_for_feature")
    frames = session_data.get("frames") or []
    rig_cal = _resolve_rig_calibration(session_data)
    candidate_kwargs: Dict[str, Any] = {
        "target_xyz_mm": target_xyz_mm,
        "normal_xyz": normal_xyz,
        "feature_span_mm": feature_span_mm,
        "canonical_to_mat_4x4": canonical_to_mat_4x4,
        "session_frames": frames,
        "session_data": session_data,
        "rig_calibration": rig_cal,
        "rig_profile": rig_profile,
        "arm_bounds_deg": (ARM_DEG_MIN, ARM_DEG_MAX),
        "arm_min_deg": ARM_DEG_MIN,
        "arm_max_deg": ARM_DEG_MAX,
    }
    raw = _to_plain_dict(_call_with_compatible_kwargs(fn, candidate_kwargs))
    if not isinstance(raw, dict):
        raise HTTPException(
            status_code=500,
            detail="solve_aim_pose_for_feature returned an invalid pose result.",
        )
    if "turntable_deg" not in raw or "arm_deg" not in raw:
        raise HTTPException(
            status_code=500,
            detail="solve_aim_pose_for_feature result is missing turntable_deg or arm_deg.",
        )
    # Validate finiteness and clamp arm_deg strictly inside [15.0, 65.0]
    tt = _parse_turntable_deg(raw["turntable_deg"], "solved.turntable_deg")
    arm_raw = _parse_strict_float(raw["arm_deg"], "solved.arm_deg")
    arm_clamped = _clamp_arm_deg(arm_raw)
    out = dict(raw)
    out["turntable_deg"] = tt
    out["arm_deg"] = arm_clamped
    return out


# ---------------------------------------------------------------------------
# Optics & lighting control + ALWAYS-reset hygiene
# ---------------------------------------------------------------------------


async def _apply_optics_and_lighting(
    session_id: str,
    *,
    zoom_factor: float,
    torch: bool,
    focus_position: Union[str, float],
    ev_bias: float,
    led_mask: int,
) -> None:
    hub = _require_ctx("get_hub")()
    await hub.broadcast(session_id, {"type": "set_zoom", "zoom": round(zoom_factor, 2)}, roles={"single"})
    await hub.broadcast(session_id, {"type": "set_torch", "enabled": bool(torch)}, roles={"single"})
    await hub.broadcast(session_id, {"type": "set_focus", "focus_position": focus_position}, roles={"single"})
    await hub.broadcast(session_id, {"type": "set_exposure_bias", "ev_bias": round(ev_bias, 3)}, roles={"single"})
    if led_mask > 0 or int(getattr(hub.rig, "led_mask", 0) or 0) != led_mask:
        await hub.rig.set_leds(mask=led_mask)


async def _reset_optics_and_lighting(session_id: str) -> None:
    """ALWAYS reset phone torch/zoom/focus/EV and rig LEDs in `finally:`; best-effort, never raises."""
    hub = _require_ctx("get_hub")()
    ws_resets = (
        {"type": "set_torch", "enabled": False},
        {"type": "set_zoom", "zoom": 1.0},
        {"type": "set_focus", "focus_position": "auto"},
        {"type": "set_exposure_bias", "ev_bias": 0.0},
    )
    for msg in ws_resets:
        try:
            await hub.broadcast(session_id, msg, roles={"single"})
        except Exception as exc:
            logger.warning(
                "Active-vision optics reset failed for session=%s cmd=%s: %s",
                session_id,
                msg["type"],
                exc,
            )
    try:
        if getattr(hub.rig, "connected", False):
            await hub.rig.set_leds(mask=0)
        else:
            logger.warning(
                "Active-vision LED reset skipped for session=%s: rig disconnected",
                session_id,
            )
    except Exception as exc:
        logger.warning(
            "Active-vision LED reset failed for session=%s: %s",
            session_id,
            exc,
        )


def _check_hardware_interlocks(hub: Any) -> None:
    """Verify rig connectivity, homing, idle locks, and emergency stop state."""
    if not getattr(hub.rig, "connected", False):
        raise HTTPException(status_code=400, detail="ESP32 rig is not connected.")
    if getattr(hub.rig, "arm_homed", False) is not True:
        raise HTTPException(
            status_code=409,
            detail="Rig elevation arm is not homed. Home the rig before active-vision capture.",
        )
    active_scan = hub.active_autoscan_session()
    if active_scan is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Auto-Scan is currently active for session '{active_scan}'.",
        )
    cal_state = getattr(hub, "calibration_state", None)
    if isinstance(cal_state, dict) and cal_state.get("active"):
        raise HTTPException(
            status_code=409,
            detail="Rig calibration is currently active.",
        )
    if getattr(hub.rig, "_stop_requested", False):
        raise HTTPException(
            status_code=409,
            detail="Rig emergency stop is active; clear emergency stop before capturing.",
        )
    if _ACTIVE_VISION_BUSY_SESSION is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Another active-vision capture is already in progress for session '{_ACTIVE_VISION_BUSY_SESSION}'.",
        )


async def _sleep_with_estop(hub: Any, duration_s: float) -> None:
    """Sleep `duration_s` in small slices so an emergency stop aborts promptly."""
    if duration_s <= 0.0:
        if getattr(hub.rig, "_stop_requested", False):
            raise HTTPException(status_code=409, detail="Rig emergency stop requested.")
        return
    deadline = time.monotonic() + duration_s
    while True:
        if getattr(hub.rig, "_stop_requested", False):
            raise HTTPException(status_code=409, detail="Rig emergency stop requested.")
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            break
        await asyncio.sleep(min(0.05, rem))


async def _wait_for_upload_with_estop(
    hub: Any,
    event: asyncio.Event,
    timeout_s: float,
    pair_id: str,
) -> None:
    """Wait for upload completion while checking emergency stop every 50ms."""
    deadline = time.monotonic() + timeout_s
    while not event.is_set():
        if getattr(hub.rig, "_stop_requested", False):
            raise HTTPException(status_code=409, detail="Rig emergency stop requested while waiting for upload.")
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            raise HTTPException(
                status_code=504,
                detail=f"Timed out waiting for phone upload for pair_id={pair_id}.",
            )
        try:
            await asyncio.wait_for(event.wait(), timeout=min(0.05, rem))
        except asyncio.TimeoutError:
            continue


# ---------------------------------------------------------------------------
# Upload interception for `purpose="cad_inspect"`
# ---------------------------------------------------------------------------


async def handle_cad_inspect_upload(
    *,
    session_id: str,
    pair_id: str,
    file: Any,
    depth_file: Any = None,
    depth_meta: Optional[str] = None,
    device_name: str = "iPhone",
    capture_skew_ms: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """Intercept a `cad_inspect` upload and save ONLY under `scans/{sid}/cad_job/active_closeups/`.

    Returns the saved closeup record if `(session_id, pair_id)` matched an active
    `cad_inspect` waiter; returns `None` otherwise so normal `_ingest_frame` runs.
    """
    hub = _require_ctx("get_hub")()
    waiters = getattr(hub, "active_vision_inspect_waiters", None)
    if not pair_id or not isinstance(waiters, dict):
        return None
    waiter = waiters.get((session_id, pair_id))
    if waiter is None:
        return None

    sdir = Path(_require_ctx("session_dir")(session_id))
    closeups_dir = _resolve_active_closeups_dir(sdir, create=True)
    ext = _validate_image_ext(getattr(file, "filename", None))
    stem = f"{pair_id}_{uuid.uuid4().hex[:6]}"
    filename = f"{stem}{ext}"
    target_path = _reject_symlink_chain(closeups_dir / filename, closeups_dir, "closeup image")

    raw_bytes = await read_upload_limited(file)
    tmp_path = _reject_symlink_chain(
        closeups_dir / f".{filename}.{uuid.uuid4().hex[:6]}.tmp",
        closeups_dir,
        "closeup temp image",
    )
    await asyncio.to_thread(tmp_path.write_bytes, raw_bytes)
    await asyncio.to_thread(os.replace, tmp_path, target_path)
    del raw_bytes

    jpg_filename: Optional[str] = None
    jpg_saved_path: Optional[str] = None
    readable_image_path: Path = target_path
    if ext in (".jpg", ".jpeg"):
        jpg_filename = filename
        jpg_saved_path = f"cad_job/active_closeups/{filename}"
    elif ext in (".heic", ".heif"):
        converted_jpg = await asyncio.to_thread(_convert_heif_to_sibling_jpg, target_path, closeups_dir, stem)
        if converted_jpg is not None:
            jpg_filename = converted_jpg.name
            jpg_saved_path = f"cad_job/active_closeups/{converted_jpg.name}"
            readable_image_path = converted_jpg

    has_native_depth = False
    if depth_file is not None and depth_meta:
        depth_bytes = await read_upload_limited(depth_file)
        depth_bin = _reject_symlink_chain(closeups_dir / f"{stem}_depth.bin", closeups_dir, "closeup depth bin")
        depth_json = _reject_symlink_chain(closeups_dir / f"{stem}_depth.json", closeups_dir, "closeup depth json")
        await asyncio.to_thread(depth_bin.write_bytes, depth_bytes)
        await asyncio.to_thread(_atomic_write_text_safe, depth_json, closeups_dir, depth_meta, "closeup depth json")
        has_native_depth = True

    pose_dict = dict(waiter.get("pose") or {})
    optics_dict = dict(waiter.get("optics") or {})
    rig_cal = waiter.get("rig_calibration")
    if rig_cal is None:
        try:
            sess_data = _require_ctx("load_session")(session_id)
            rig_cal = _resolve_rig_calibration(sess_data)
        except Exception:
            rig_cal = None

    camera_pose: Optional[Dict[str, Any]] = None
    if rig_cal is not None and "turntable_deg" in pose_dict and "arm_deg" in pose_dict:
        camera_pose = await asyncio.to_thread(
            _solve_closeup_camera_pose,
            rig_cal,
            turntable_deg=float(pose_dict["turntable_deg"]),
            arm_deg=float(pose_dict["arm_deg"]),
            zoom_factor=float(optics_dict.get("zoom_factor") or 1.0),
            image_path=readable_image_path,
        )

    meta_filename = f"{stem}_meta.json"
    record: Dict[str, Any] = {
        "id": f"av_{uuid.uuid4().hex[:8]}",
        "purpose": "cad_inspect",
        "filename": filename,
        "saved_path": f"cad_job/active_closeups/{filename}",
        "jpg_filename": jpg_filename,
        "jpg_saved_path": jpg_saved_path,
        "meta_path": f"cad_job/active_closeups/{meta_filename}",
        "pair_id": pair_id,
        "device_name": device_name,
        "capture_skew_ms": round(float(capture_skew_ms), 2),
        "has_native_depth": has_native_depth,
        "pose": pose_dict,
        "optics": optics_dict,
        "camera_pose": camera_pose,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
    }

    meta_path = closeups_dir / meta_filename
    await asyncio.to_thread(
        _atomic_write_text_safe,
        meta_path,
        closeups_dir,
        json.dumps(record, indent=2),
        "closeup metadata",
    )

    waiter["received"].append(record)
    waiter["event"].set()
    return record


# ---------------------------------------------------------------------------
# Core single-shot capture executor
# ---------------------------------------------------------------------------


def _parse_single_capture_spec(
    payload: Dict[str, Any],
    *,
    session_data: Dict[str, Any],
    rig_profile: str,
    default_purpose: str = "cad_inspect",
    default_settle_ms: int = DEFAULT_SETTLE_MS,
    default_timeout_s: float = DEFAULT_UPLOAD_TIMEOUT_S,
) -> Dict[str, Any]:
    """Strictly parse and validate pose + optics + purpose for a single active-vision shot."""
    purpose = _parse_purpose(payload.get("purpose", default_purpose))
    has_explicit_pose = ("turntable_deg" in payload) or ("arm_deg" in payload)
    has_target_xyz = payload.get("target_xyz_mm") is not None

    solved_meta: Optional[Dict[str, Any]] = None
    if has_target_xyz and not has_explicit_pose:
        target_xyz = _parse_vec3(payload.get("target_xyz_mm"), "target_xyz_mm")
        normal_xyz = (
            _parse_vec3(payload.get("normal_xyz"), "normal_xyz")
            if payload.get("normal_xyz") is not None
            else None
        )
        feature_span_mm = (
            _parse_strict_float(payload.get("feature_span_mm"), "feature_span_mm", low=0.1, high=2000.0)
            if payload.get("feature_span_mm") is not None
            else None
        )
        canonical_to_mat = (
            _parse_mat4x4(payload.get("canonical_to_mat_4x4"))
            if payload.get("canonical_to_mat_4x4") is not None
            else None
        )
        solved_meta = _invoke_solve_aim_pose(
            target_xyz_mm=target_xyz,
            normal_xyz=normal_xyz,
            feature_span_mm=feature_span_mm,
            canonical_to_mat_4x4=canonical_to_mat,
            session_data=session_data,
            rig_profile=rig_profile,
        )
        turntable_deg = solved_meta["turntable_deg"]
        arm_deg = solved_meta["arm_deg"]
    elif has_explicit_pose:
        if "turntable_deg" not in payload or "arm_deg" not in payload:
            raise HTTPException(
                status_code=400,
                detail="Both turntable_deg and arm_deg are required for explicit pose capture.",
            )
        turntable_deg = _parse_turntable_deg(payload.get("turntable_deg"))
        arm_deg = _parse_arm_deg(payload.get("arm_deg"))
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide either explicit {turntable_deg, arm_deg} or feature aim {target_xyz_mm}.",
        )

    raw_zoom = payload.get("zoom_factor")
    if raw_zoom is None and solved_meta is not None:
        raw_zoom = solved_meta.get("zoom_factor", solved_meta.get("recommended_zoom"))
    zoom_factor = (
        round(_parse_strict_float(raw_zoom, "zoom_factor", low=ZOOM_MIN, high=ZOOM_MAX), 2)
        if raw_zoom is not None
        else 1.0
    )

    raw_torch = payload.get("torch")
    if raw_torch is None and solved_meta is not None:
        if isinstance(solved_meta.get("torch"), bool):
            raw_torch = solved_meta["torch"]
        elif isinstance(solved_meta.get("torch_recommended"), bool):
            raw_torch = solved_meta["torch_recommended"]
    torch = _parse_strict_bool(raw_torch, "torch") if raw_torch is not None else False

    raw_led = payload.get("led_mask")
    led_mask = _parse_one_hot_led_mask(raw_led, "led_mask") if raw_led is not None else 0

    focus_mode, focus_position = _parse_focus_settings(
        payload.get("focus_mode"),
        payload.get("focus_position"),
    )

    raw_ev = payload.get("ev_bias")
    ev_bias = (
        round(_parse_strict_float(raw_ev, "ev_bias", low=EV_BIAS_MIN, high=EV_BIAS_MAX), 3)
        if raw_ev is not None
        else 0.0
    )

    raw_settle = payload.get("settle_ms")
    settle_ms = (
        _parse_strict_int(raw_settle, "settle_ms", low=SETTLE_MS_MIN, high=SETTLE_MS_MAX)
        if raw_settle is not None
        else default_settle_ms
    )

    raw_timeout = payload.get("upload_timeout_s")
    upload_timeout_s = (
        _parse_strict_float(
            raw_timeout,
            "upload_timeout_s",
            low=UPLOAD_TIMEOUT_MIN_S,
            high=UPLOAD_TIMEOUT_MAX_S,
        )
        if raw_timeout is not None
        else default_timeout_s
    )

    return {
        "purpose": purpose,
        "turntable_deg": turntable_deg,
        "arm_deg": arm_deg,
        "zoom_factor": zoom_factor,
        "torch": torch,
        "led_mask": led_mask,
        "focus_mode": focus_mode,
        "focus_position": focus_position,
        "ev_bias": ev_bias,
        "settle_ms": settle_ms,
        "upload_timeout_s": upload_timeout_s,
    }


async def _run_single_capture(
    session_id: str,
    spec: Dict[str, Any],
    *,
    shot_limit: int,
    reset_on_exit: bool = True,
    step_index: int = 1,
    total_steps: int = 1,
    started_at: Optional[float] = None,
    shots_used_before: int = 0,
) -> Dict[str, Any]:
    """Move rig, apply optics/lighting, capture & save single shot; ALWAYS resets optics when `reset_on_exit`."""
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    session_dir = _require_ctx("session_dir")
    now_ms = _require_ctx("now_ms")

    purpose = spec["purpose"]
    target_tt = spec["turntable_deg"]
    target_arm = _clamp_arm_deg(spec["arm_deg"])
    zoom_factor = spec["zoom_factor"]
    torch = spec["torch"]
    led_mask = spec["led_mask"]
    focus_mode = spec["focus_mode"]
    focus_position = spec["focus_position"]
    ev_bias = spec["ev_bias"]
    settle_ms = spec["settle_ms"]
    upload_timeout_s = spec["upload_timeout_s"]

    sdir = Path(session_dir(session_id))
    if purpose == "cad_inspect":
        _resolve_active_closeups_dir(sdir, create=True)

    optics_payload = {
        "zoom_factor": zoom_factor,
        "torch": torch,
        "led_mask": led_mask,
        "focus_mode": focus_mode,
        "focus_position": focus_position,
        "ev_bias": ev_bias,
    }
    optics_summary = _format_optics_summary(optics_payload)
    target_pose = {"turntable_deg": round(float(target_tt), 2), "arm_deg": round(float(target_arm), 2)}
    t_start = started_at if started_at is not None else round(time.time(), 3)
    base_activity: Dict[str, Any] = {
        "active": True,
        "session_id": session_id,
        "purpose": purpose,
        "step_index": step_index,
        "total_steps": total_steps,
        "target_pose": target_pose,
        "actual_pose": None,
        "optics": optics_payload,
        "shots_used": shots_used_before,
        "shot_limit": shot_limit,
        "started_at": t_start,
    }

    try:
        # 1. Re-check emergency stop before moving hardware
        if getattr(hub.rig, "_stop_requested", False):
            raise HTTPException(status_code=409, detail="Rig emergency stop requested.")

        # 2. Move rig to target pose (arm_deg clamped strictly inside [15, 65]; shortest +-180 deg turntable wrap)
        cur_tt = float(getattr(hub.rig, "turntable_deg", 0.0))
        cmd_tt = _shortest_turntable_target_deg(cur_tt, target_tt)
        display_tt = float(target_tt) % 360.0
        await _emit_active_vision_activity(
            session_id,
            {
                **base_activity,
                "phase": "moving_rig",
                "message": f"Moving rig → Turntable {display_tt:.1f}°, Arm {target_arm:.1f}°",
            },
        )
        try:
            await hub.rig.move(turntable_deg=cmd_tt, arm_deg=target_arm)
        except RigNotHomedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TimeoutError:
            try:
                stop_fn = getattr(hub, "emergency_stop_rig", None)
                if callable(stop_fn):
                    await stop_fn(attempts=3, session_id=session_id)
                elif getattr(hub.rig, "connected", False):
                    await hub.rig.stop()
            except Exception as stop_exc:
                logger.warning("Active-vision timeout emergency stop failed for session=%s: %s", session_id, stop_exc)
            raise

        actual_pose = {
            "turntable_deg": round(float(hub.rig.turntable_deg), 2),
            "arm_deg": round(float(hub.rig.arm_deg), 2),
        }
        base_activity["actual_pose"] = actual_pose
        try:
            rig_st = hub.rig.status_dict()
            clients = getattr(hub, "clients", None)
            rig_targets = set(clients.keys()) if isinstance(clients, dict) else set()
            rig_targets.add(session_id)
            for sid in rig_targets:
                await hub.broadcast(sid, {"type": "rig_updated", "rig": rig_st})
        except Exception:
            pass

        if getattr(hub.rig, "_stop_requested", False):
            raise HTTPException(status_code=409, detail="Rig emergency stop requested after rig move.")

        # 3. Apply optics & lighting
        await _emit_active_vision_activity(
            session_id,
            {
                **base_activity,
                "phase": "configuring_optics",
                "message": f"Adjusting optics ({optics_summary})…",
            },
        )
        await _apply_optics_and_lighting(
            session_id,
            zoom_factor=zoom_factor,
            torch=torch,
            focus_position=focus_position,
            ev_bias=ev_bias,
            led_mask=led_mask,
        )

        # 4. Wait settle time (with emergency-stop checks)
        if settle_ms > 0:
            await _emit_active_vision_activity(
                session_id,
                {
                    **base_activity,
                    "phase": "settling",
                    "message": f"Settling rig ({settle_ms} ms)…",
                },
            )
        await _sleep_with_estop(hub, settle_ms / 1000.0)

        if getattr(hub.rig, "_stop_requested", False):
            raise HTTPException(status_code=409, detail="Rig emergency stop requested before capture.")

        # 5. Prepare waiter & trigger single shutter capture
        pair_id = f"av_{'cad' if purpose == 'cad_inspect' else 'nbv'}_{uuid.uuid4().hex[:8]}"
        upload_ev = asyncio.Event()
        received: List[Dict[str, Any]] = []
        await _emit_active_vision_activity(
            session_id,
            {
                **base_activity,
                "phase": "capturing",
                "message": f"Capturing {'CAD close-up' if purpose == 'cad_inspect' else 'NBV mesh infill'} photo ({step_index}/{total_steps})…",
            },
        )

        if purpose == "cad_inspect":
            try:
                cur_sess = load_session(session_id)
                cur_rig_cal = _resolve_rig_calibration(cur_sess)
            except Exception:
                cur_rig_cal = None
            hub.active_vision_inspect_waiters[(session_id, pair_id)] = {
                "event": upload_ev,
                "received": received,
                "pose": actual_pose,
                "optics": optics_payload,
                "rig_calibration": cur_rig_cal,
            }
        else:
            hub.upload_waiters[(session_id, pair_id)] = (upload_ev, received)
            if len(hub.shot_rig_poses) >= 256:
                oldest_key = next(iter(hub.shot_rig_poses))
                hub.shot_rig_poses.pop(oldest_key, None)
            hub.shot_rig_poses[(session_id, pair_id)] = {
                "turntable_deg": actual_pose["turntable_deg"],
                "arm_deg": actual_pose["arm_deg"],
                "from_autoscan": False,
                "active_vision_nbv": True,
                "led_mask": led_mask,
            }

        try:
            fire_now = now_ms()
            await hub.broadcast(
                session_id,
                {
                    "type": "fire_shutter",
                    "pair_id": pair_id,
                    "capture_mode": "single",
                    "purpose": purpose,
                    "fire_at_server_ms": fire_now + 25.0,
                    "server_now_ms": fire_now,
                },
                roles={"single", "studio"},
            )
            await _wait_for_upload_with_estop(hub, upload_ev, upload_timeout_s, pair_id)
        finally:
            if purpose == "cad_inspect":
                hub.active_vision_inspect_waiters.pop((session_id, pair_id), None)
            else:
                hub.upload_waiters.pop((session_id, pair_id), None)
                hub.shutter_waiters.pop((session_id, pair_id), None)
                hub.shot_rig_poses.pop((session_id, pair_id), None)

        if not received:
            raise HTTPException(
                status_code=500,
                detail=f"Upload event completed without a saved record for pair_id={pair_id}.",
            )
        record = received[0]
        filename = str(record.get("filename") or "")
        saved_path = (
            str(record.get("saved_path"))
            if purpose == "cad_inspect"
            else f"frames/{filename}"
        )

        # 6. Increment per-session split shot budget counter under session_lock
        preview_rel = str(record.get("jpg_saved_path") or saved_path)
        thumb_url: Optional[str] = None
        try:
            from backend import chat_stream

            thumb_url = chat_stream.build_session_file_thumbnail_url(session_id, preview_rel)
        except Exception:
            thumb_url = None
        shot_ev_saved: Optional[Dict[str, Any]] = None
        shot_latest_seq = 0
        async with hub.session_lock(session_id):
            latest = load_session(session_id)
            shots_used, split_counts = _increment_shot_counter(latest, purpose)
            try:
                from backend import chat_stream

                shot_ev_saved = chat_stream.append_project_chat_event(
                    latest,
                    {
                        "id": f"av_shot:{pair_id}",
                        "source": "active_vision",
                        "run_id": pair_id,
                        "sender": "Active Vision",
                        "type": "mcp_call",
                        "stage": purpose,
                        "status": "ok",
                        "ok": True,
                        "server": "OrbitScan MCP",
                        "tool": "capture_active_vision_shot",
                        "args_summary": f"arm {actual_pose['arm_deg']:.1f}° · pan {actual_pose['turntable_deg']:.1f}° · {optics_summary}",
                        "args_detail": {"pose": actual_pose, "optics": optics_payload, "purpose": purpose},
                        "result_summary": f"Captured {filename} ({shots_used}/{shot_limit})",
                        "result_detail": {"filename": filename, "saved_path": saved_path, "shots_used": shots_used, "shot_limit": shot_limit},
                        "thumbnail_url": thumb_url,
                    },
                )
                shot_latest_seq = int(latest.get("project_chat_seq") or 0)
            except Exception:
                pass
            save_session(session_id, latest)

        if shot_ev_saved:
            try:
                from backend import chat_stream

                await chat_stream.broadcast_project_chat_event(session_id, shot_ev_saved, shot_latest_seq)
            except Exception:
                pass

        await _emit_active_vision_activity(
            session_id,
            {
                **base_activity,
                "phase": "shot_saved",
                "shots_used": shots_used,
                "last_filename": filename,
                "message": f"Captured shot {step_index}/{total_steps} ({filename})",
            },
        )

        result: Dict[str, Any] = {
            "ok": True,
            "purpose": purpose,
            "saved_path": saved_path,
            "filename": filename,
            "pair_id": pair_id,
            "pose": actual_pose,
            "optics": optics_payload,
            "shots_used": shots_used,
            "shots_remaining": max(0, shot_limit - shots_used),
            **split_counts,
        }
        if purpose == "cad_inspect":
            result["jpg_filename"] = record.get("jpg_filename")
            result["jpg_saved_path"] = record.get("jpg_saved_path")
            result["meta_path"] = record.get("meta_path")
            result["camera_pose"] = record.get("camera_pose")
        if isinstance(record.get("stationary_check"), dict):
            result["stationary_check"] = record["stationary_check"]
        return result
    finally:
        if reset_on_exit:
            await _reset_optics_and_lighting(session_id)


# ---------------------------------------------------------------------------
# FastAPI Routes
# ---------------------------------------------------------------------------


@router.get("/api/sessions/{session_id}/active-vision/status")
async def get_active_vision_status(session_id: str) -> Dict[str, Any]:
    """Return active-vision environment, session arming, shot budget, rig, and phone capabilities."""
    hub = _require_ctx("get_hub")()
    data = _require_ctx("load_session")(session_id)
    devices = hub.connected_devices(session_id)
    phone = devices[0] if devices else None

    phone_caps: Dict[str, Any] = {
        "torch_available": bool(phone.get("torch_available", False)) if phone else False,
        "zoom_stops": list(phone.get("zoom_stops") or []) if phone else [],
        "focus_supported": bool(phone.get("focus_supported", False)) if phone else False,
        "exposure_bias_supported": bool(phone.get("exposure_bias_supported", False)) if phone else False,
        "resolution": phone.get("resolution") if phone else None,
        "zoom_factor": phone.get("zoom_factor") if phone else None,
        "torch_enabled": bool(phone.get("torch_enabled", False)) if phone else False,
    }
    if phone and "focus_position" in phone:
        phone_caps["focus_position"] = phone["focus_position"]
    if phone and "exposure_bias" in phone:
        phone_caps["exposure_bias"] = phone["exposure_bias"]

    cal_active = bool(isinstance(getattr(hub, "calibration_state", None), dict) and hub.calibration_state.get("active"))
    busy = bool(
        getattr(hub.rig, "busy", False)
        or hub.active_autoscan_session() is not None
        or cal_active
        or _ACTIVE_VISION_BUSY_SESSION is not None
    )

    control_source = ai_rig_control_source()
    control_enabled = control_source in ("env_enabled", "ui_consent")
    split_counts = _shot_counter_fields(data)
    shots_used = split_counts["total_shots_used"]
    max_shots = _read_stored_max_shots(data)
    return {
        "ok": True,
        "session_id": session_id,
        "env_enabled": control_enabled,
        "control_enabled": control_enabled,
        "control_source": control_source,
        "session_armed": bool(data.get("active_vision_armed", False)),
        "shots_used": shots_used,
        "max_shots": max_shots,
        "shots_remaining": max(0, max_shots - shots_used),
        **split_counts,
        "max_shots_cad_inspect": MAX_SHOTS_CAD_INSPECT,
        "max_shots_mesh_nbv": MAX_SHOTS_MESH_NBV,
        "max_shots_user_cap": MAX_SHOTS_USER_CAP,
        "rig_connected": bool(getattr(hub.rig, "connected", False)),
        "arm_homed": bool(getattr(hub.rig, "arm_homed", False)),
        "arm_deg": round(float(getattr(hub.rig, "arm_deg", 0.0)), 2),
        "turntable_deg": round(float(getattr(hub.rig, "turntable_deg", 0.0)), 2),
        "busy": busy,
        "busy_session": _ACTIVE_VISION_BUSY_SESSION,
        "activity": get_active_vision_activity(),
        "stop_requested": bool(getattr(hub.rig, "_stop_requested", False)),
        "phone_connected": phone is not None,
        "phone_capabilities": phone_caps,
        "part_flip_request": data.get("part_flip_request"),
    }


@router.post("/api/sessions/{session_id}/active-vision/arm")
async def arm_active_vision(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Explicitly arm or disarm per-session active-vision rig control (fail-closed)."""
    _require_ai_rig_control_env()
    body = payload if isinstance(payload, dict) else {}

    if "armed" not in body:
        raise HTTPException(status_code=400, detail="armed (boolean) is required")
    armed = _parse_strict_bool(body.get("armed"), "armed")

    raw_confirm = body.get("confirm_hardware", False)
    confirm_hardware = _parse_strict_bool(raw_confirm, "confirm_hardware")
    if armed and not confirm_hardware:
        raise HTTPException(
            status_code=400,
            detail="confirm_hardware must be true to arm active-vision hardware control.",
        )

    raw_reset = body.get("reset_counter", False)
    reset_counter = _parse_strict_bool(raw_reset, "reset_counter")

    raw_max_shots = body.get("max_shots")
    max_shots_explicit = raw_max_shots is not None
    clamped_max: Optional[int] = None
    if max_shots_explicit:
        parsed_max = _parse_strict_int(raw_max_shots, "max_shots")
        if parsed_max < 0:
            raise HTTPException(status_code=400, detail="max_shots must be >= 0.")
        clamped_max = min(MAX_SHOTS_USER_CAP, parsed_max)

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        data["active_vision_armed"] = armed
        if clamped_max is not None:
            data["active_vision_max_shots"] = clamped_max
            data["active_vision_max_shots_explicit"] = True
        else:
            existing_max = data.get("active_vision_max_shots")
            if isinstance(existing_max, int) and not isinstance(existing_max, bool) and existing_max >= 0:
                clamped_max = min(MAX_SHOTS_USER_CAP, existing_max)
            else:
                clamped_max = DEFAULT_MAX_SHOTS
                data["active_vision_max_shots"] = clamped_max
                data["active_vision_max_shots_explicit"] = False
        if reset_counter:
            data["active_vision_shots_used"] = 0
            data["active_vision_cad_shots_used"] = 0
            data["active_vision_nbv_shots_used"] = 0
        else:
            data["active_vision_shots_used"] = int(data.get("active_vision_shots_used") or 0)
        save_session(session_id, data)
        split_counts = _shot_counter_fields(data)
        shots_used = split_counts["total_shots_used"]

    try:
        clients = getattr(hub, "clients", None)
        targets = set(clients.keys()) if isinstance(clients, dict) else set()
        targets.add(session_id)
        for sid in targets:
            await hub.broadcast(
                sid,
                {
                    "type": "active_vision_status_changed",
                    "session_id": session_id,
                    "armed": armed,
                    "shots_used": shots_used,
                    "max_shots": clamped_max,
                    "shots_remaining": max(0, clamped_max - shots_used),
                    **split_counts,
                },
            )
    except Exception:
        pass

    return {
        "ok": True,
        "session_id": session_id,
        "armed": armed,
        "active_vision_armed": armed,
        "max_shots": clamped_max,
        "shots_used": shots_used,
        "shots_remaining": max(0, clamped_max - shots_used),
        **split_counts,
        "max_shots_cad_inspect": MAX_SHOTS_CAD_INSPECT,
        "max_shots_mesh_nbv": MAX_SHOTS_MESH_NBV,
        "max_shots_user_cap": MAX_SHOTS_USER_CAP,
    }


@router.post("/api/sessions/{session_id}/active-vision/budget")
async def update_active_vision_budget(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Update, increase, or decrease per-session AI photo allowance at any time (even mid-job or after 429)."""
    _require_ai_rig_control_env()
    body = payload if isinstance(payload, dict) else {}

    has_max = "max_shots" in body and body.get("max_shots") is not None
    has_add = "add_shots" in body and body.get("add_shots") is not None
    has_delta = "delta_shots" in body and body.get("delta_shots") is not None
    if int(has_max) + int(has_add) + int(has_delta) != 1:
        raise HTTPException(
            status_code=400,
            detail="Provide exactly one of max_shots (int >= 0), add_shots (int >= 1), or delta_shots (signed int).",
        )

    parsed_max: Optional[int] = None
    parsed_add: Optional[int] = None
    parsed_delta: Optional[int] = None
    if has_max:
        parsed_max = _parse_strict_int(body.get("max_shots"), "max_shots")
        if parsed_max < 0:
            raise HTTPException(status_code=400, detail="max_shots must be >= 0.")
    elif has_add:
        parsed_add = _parse_strict_int(body.get("add_shots"), "add_shots")
        if parsed_add < 1:
            raise HTTPException(status_code=400, detail="add_shots must be >= 1.")
    else:
        parsed_delta = _parse_strict_int(body.get("delta_shots"), "delta_shots")

    raw_reset = body.get("reset_counter", False)
    reset_counter = _parse_strict_bool(raw_reset, "reset_counter")

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        cur_max = data.get("active_vision_max_shots")
        base_max = (
            cur_max
            if isinstance(cur_max, int) and not isinstance(cur_max, bool) and cur_max >= 0
            else DEFAULT_MAX_SHOTS
        )
        _, _, total_used_now = _read_shot_counters(data)
        cur_used = 0 if reset_counter else total_used_now
        if parsed_max is not None:
            new_max = max(0, min(MAX_SHOTS_USER_CAP, parsed_max))
        elif parsed_add is not None:
            effective_base = max(base_max, cur_used)
            new_max = min(MAX_SHOTS_USER_CAP, effective_base + parsed_add)
        else:
            new_max = max(0, min(MAX_SHOTS_USER_CAP, base_max + int(parsed_delta or 0)))
        data["active_vision_max_shots"] = new_max
        data["active_vision_max_shots_explicit"] = True
        if reset_counter:
            data["active_vision_shots_used"] = 0
            data["active_vision_cad_shots_used"] = 0
            data["active_vision_nbv_shots_used"] = 0
        else:
            data["active_vision_shots_used"] = int(data.get("active_vision_shots_used") or 0)
        save_session(session_id, data)
        armed = bool(data.get("active_vision_armed", False))
        split_counts = _shot_counter_fields(data)
        shots_used = split_counts["total_shots_used"]

    shots_remaining = max(0, new_max - shots_used)
    try:
        clients = getattr(hub, "clients", None)
        targets = set(clients.keys()) if isinstance(clients, dict) else set()
        targets.add(session_id)
        for sid in targets:
            await hub.broadcast(
                sid,
                {
                    "type": "active_vision_status_changed",
                    "session_id": session_id,
                    "armed": armed,
                    "shots_used": shots_used,
                    "max_shots": new_max,
                    "shots_remaining": shots_remaining,
                    **split_counts,
                },
            )
    except Exception:
        pass

    return {
        "ok": True,
        "session_id": session_id,
        "armed": armed,
        "active_vision_armed": armed,
        "shots_used": shots_used,
        "max_shots": new_max,
        "shots_remaining": shots_remaining,
        **split_counts,
        "max_shots_cad_inspect": MAX_SHOTS_CAD_INSPECT,
        "max_shots_mesh_nbv": MAX_SHOTS_MESH_NBV,
        "max_shots_user_cap": MAX_SHOTS_USER_CAP,
    }


@router.post("/api/sessions/{session_id}/active-vision/plan-nbv")
async def plan_active_vision_nbv(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Read-only Next-Best-View planning over the session's best scan mesh."""
    body = payload if isinstance(payload, dict) else {}
    max_views = (
        _parse_strict_int(body.get("max_views"), "max_views", low=1, high=MAX_SHOTS_MESH_NBV)
        if body.get("max_views") is not None
        else 12
    )
    min_views_threshold = (
        _parse_strict_int(body.get("min_views_threshold"), "min_views_threshold", low=1, high=20)
        if body.get("min_views_threshold") is not None
        else 2
    )
    prefer_closeup_zoom = (
        round(_parse_strict_float(body.get("prefer_closeup_zoom"), "prefer_closeup_zoom", low=ZOOM_MIN, high=ZOOM_MAX), 2)
        if body.get("prefer_closeup_zoom") is not None
        else 1.5
    )
    enable_torch_below_deg = (
        round(_parse_strict_float(body.get("enable_torch_below_deg"), "enable_torch_below_deg", low=0.0, high=90.0), 2)
        if body.get("enable_torch_below_deg") is not None
        else 45.0
    )

    data = _require_ctx("load_session")(session_id)
    sdir = Path(_require_ctx("session_dir")(session_id))
    mesh_path, mesh_source = _resolve_session_scan_mesh(session_id)

    emitted_plan = _ACTIVE_VISION_BUSY_SESSION is None
    plan: Optional[Dict[str, Any]] = None
    plan_error: Optional[str] = None
    if emitted_plan:
        await _emit_active_vision_activity(
            session_id,
            {
                "active": True,
                "phase": "planning",
                "purpose": "plan_nbv",
                "message": "AI analyzing mesh for unseen gaps…",
                "started_at": round(time.time(), 3),
            },
        )
    try:
        plan = await asyncio.to_thread(
            _invoke_plan_nbv,
            mesh_path=mesh_path,
            session_dir=sdir,
            session_data=data,
            max_views=max_views,
            min_views_threshold=min_views_threshold,
            prefer_closeup_zoom=prefer_closeup_zoom,
            enable_torch_below_deg=enable_torch_below_deg,
        )
    except Exception as exc:
        plan_error = str(exc)
        raise
    finally:
        if emitted_plan and _ACTIVE_VISION_BUSY_SESSION is None:
            planned_count = len((plan or {}).get("views") or [])
            await _emit_active_vision_activity(
                session_id,
                {
                    "active": False,
                    "phase": "error" if plan_error is not None else "completed",
                    "purpose": "plan_nbv",
                    "message": (
                        f"NBV planning failed: {plan_error[:140]}"
                        if plan_error is not None
                        else f"Planned {planned_count} Next-Best-View shot{'s' if planned_count != 1 else ''}."
                    ),
                },
            )
    return {
        "ok": True,
        "session_id": session_id,
        "mesh_file": mesh_path.name,
        "mesh_source": mesh_source,
        **plan,
    }


@router.post("/api/sessions/{session_id}/active-vision/capture")
async def capture_active_vision_shot(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Move rig, configure phone optics/lighting, capture 1 shot, and ALWAYS reset optics in `finally:`."""
    global _ACTIVE_VISION_BUSY_SESSION
    _require_ai_rig_control_env()

    hub = _require_ctx("get_hub")()
    data = _require_ctx("load_session")(session_id)
    if data.get("active_vision_armed") is not True:
        raise HTTPException(
            status_code=403,
            detail="Session is not armed for active-vision rig control. Call /active-vision/arm first.",
        )

    body = payload if isinstance(payload, dict) else {}
    rig_profile = str(getattr(hub.rig, "rig_profile", "compact") or "compact")
    spec = _parse_single_capture_spec(body, session_data=data, rig_profile=rig_profile)

    _check_hardware_interlocks(hub)

    shot_limit = _effective_shot_limit(data, spec["purpose"])
    cad_used, nbv_used, _ = _read_shot_counters(data)
    shots_used = cad_used if spec["purpose"] == "cad_inspect" else nbv_used
    if shots_used >= shot_limit:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Active-vision shot budget exceeded for purpose='{spec['purpose']}' "
                f"({shots_used}/{shot_limit} shots used). Increase the AI photo allowance in OrbitScan Studio to continue."
            ),
        )

    _ACTIVE_VISION_BUSY_SESSION = session_id
    lease_mgr = getattr(hub, "hardware_lease", None)
    lease_acquired = False
    cap_res: Optional[Dict[str, Any]] = None
    cap_error: Optional[str] = None
    started_at = round(time.time(), 3)
    try:
        if lease_mgr is not None:
            await lease_mgr.acquire("active_vision", session_id=session_id, label="AI Active Vision")
            lease_acquired = True
        cap_res = await _run_single_capture(
            session_id,
            spec,
            shot_limit=shot_limit,
            reset_on_exit=False,
            step_index=1,
            total_steps=1,
            started_at=started_at,
            shots_used_before=shots_used,
        )
        return cap_res
    except Exception as exc:
        cap_error = str(getattr(exc, "detail", exc))
        raise
    finally:
        if lease_acquired and lease_mgr is not None:
            try:
                await asyncio.shield(lease_mgr.release("active_vision", session_id=session_id))
            except Exception:
                pass
        # Emit terminal activity BEFORE optics reset so reset WS frames remain strictly last.
        final_shots = int((cap_res or {}).get("shots_used", shots_used))
        last_fn = (cap_res or {}).get("filename")
        is_estop = bool(getattr(hub.rig, "_stop_requested", False))
        term_phase = "aborted" if is_estop else ("error" if cap_error is not None else "completed")
        term_msg = (
            "AI rig capture aborted by Emergency Stop — resetting optics."
            if is_estop
            else (
                f"AI rig capture failed: {cap_error[:140]}"
                if cap_error is not None
                else f"AI captured {'CAD close-up' if spec['purpose'] == 'cad_inspect' else 'NBV photo'} ({last_fn or 'saved'}) — resetting optics."
            )
        )
        if term_phase in ("error", "aborted"):
            try:
                from backend import chat_stream

                await chat_stream.record_session_chat_event(
                    session_id,
                    {
                        "id": f"av_term:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                        "source": "active_vision",
                        "sender": "Active Vision",
                        "type": "assistant",
                        "stage": term_phase,
                        "status": term_phase,
                        "ok": False,
                        "tone": "warn" if term_phase == "aborted" else "error",
                        "text": term_msg,
                    },
                    broadcast=True,
                )
            except Exception:
                pass
        await _emit_active_vision_activity(
            session_id,
            {
                "active": False,
                "phase": term_phase,
                "purpose": spec["purpose"],
                "step_index": 1,
                "total_steps": 1,
                "shots_used": final_shots,
                "shot_limit": shot_limit,
                "last_filename": last_fn,
                "optics_reset": True,
                "started_at": started_at,
                "message": term_msg,
            },
        )
        await _reset_optics_and_lighting(session_id)
        _ACTIVE_VISION_BUSY_SESSION = None


@router.post("/api/sessions/{session_id}/active-vision/execute-nbv")
async def execute_active_vision_nbv(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Execute a multi-view NBV capture sequence (`purpose='mesh_nbv'`) with strict safety & ALWAYS-reset."""
    global _ACTIVE_VISION_BUSY_SESSION
    _require_ai_rig_control_env()

    hub = _require_ctx("get_hub")()
    data = _require_ctx("load_session")(session_id)
    if data.get("active_vision_armed") is not True:
        raise HTTPException(
            status_code=403,
            detail="Session is not armed for active-vision rig control. Call /active-vision/arm first.",
        )

    body = payload if isinstance(payload, dict) else {}
    max_views = (
        _parse_strict_int(body.get("max_views"), "max_views", low=1, high=MAX_SHOTS_MESH_NBV)
        if body.get("max_views") is not None
        else 12
    )
    settle_ms = (
        _parse_strict_int(body.get("settle_ms"), "settle_ms", low=SETTLE_MS_MIN, high=SETTLE_MS_MAX)
        if body.get("settle_ms") is not None
        else DEFAULT_SETTLE_MS
    )
    upload_timeout_s = (
        _parse_strict_float(
            body.get("upload_timeout_s"),
            "upload_timeout_s",
            low=UPLOAD_TIMEOUT_MIN_S,
            high=UPLOAD_TIMEOUT_MAX_S,
        )
        if body.get("upload_timeout_s") is not None
        else DEFAULT_UPLOAD_TIMEOUT_S
    )

    raw_views = body.get("views")
    emitted_plan = False
    entered_capture = False
    plan_zero_views = False
    pre_capture_error: Optional[str] = None
    try:
        if raw_views is not None:
            if not isinstance(raw_views, list) or len(raw_views) == 0:
                raise HTTPException(status_code=400, detail="views must be a non-empty list of view dicts")
            selected_views = raw_views[:max_views]
        else:
            min_views_threshold = (
                _parse_strict_int(body.get("min_views_threshold"), "min_views_threshold", low=1, high=20)
                if body.get("min_views_threshold") is not None
                else 2
            )
            prefer_closeup_zoom = (
                round(
                    _parse_strict_float(body.get("prefer_closeup_zoom"), "prefer_closeup_zoom", low=ZOOM_MIN, high=ZOOM_MAX),
                    2,
                )
                if body.get("prefer_closeup_zoom") is not None
                else 1.5
            )
            enable_torch_below_deg = (
                round(
                    _parse_strict_float(body.get("enable_torch_below_deg"), "enable_torch_below_deg", low=0.0, high=90.0),
                    2,
                )
                if body.get("enable_torch_below_deg") is not None
                else 45.0
            )
            sdir = Path(_require_ctx("session_dir")(session_id))
            mesh_path, _ = _resolve_session_scan_mesh(session_id)
            emitted_plan = _ACTIVE_VISION_BUSY_SESSION is None
            if emitted_plan:
                await _emit_active_vision_activity(
                    session_id,
                    {
                        "active": True,
                        "phase": "planning",
                        "purpose": "mesh_nbv",
                        "message": "AI planning Next-Best-View infill shots…",
                        "started_at": round(time.time(), 3),
                    },
                )
            plan = await asyncio.to_thread(
                _invoke_plan_nbv,
                mesh_path=mesh_path,
                session_dir=sdir,
                session_data=data,
                max_views=max_views,
                min_views_threshold=min_views_threshold,
                prefer_closeup_zoom=prefer_closeup_zoom,
                enable_torch_below_deg=enable_torch_below_deg,
            )
            selected_views = list(plan.get("views") or [])[:max_views]
            # Re-read session after off-thread NBV planning to enforce fresh arming & shot budget before hardware motion
            data = _require_ctx("load_session")(session_id)
            if data.get("active_vision_armed") is not True:
                raise HTTPException(
                    status_code=403,
                    detail="Session is no longer armed for active-vision rig control.",
                )

        rig_profile = str(getattr(hub.rig, "rig_profile", "compact") or "compact")
        parsed_specs: List[Dict[str, Any]] = []
        for idx, view in enumerate(selected_views):
            if not isinstance(view, dict):
                raise HTTPException(status_code=400, detail=f"views[{idx}] must be an object")
            view_copy = dict(view)
            view_copy["purpose"] = "mesh_nbv"
            view_copy.setdefault("settle_ms", settle_ms)
            view_copy.setdefault("upload_timeout_s", upload_timeout_s)
            parsed_specs.append(
                _parse_single_capture_spec(
                    view_copy,
                    session_data=data,
                    rig_profile=rig_profile,
                    default_purpose="mesh_nbv",
                    default_settle_ms=settle_ms,
                    default_timeout_s=upload_timeout_s,
                )
            )

        _check_hardware_interlocks(hub)

        shot_limit = _effective_shot_limit(data, "mesh_nbv")
        split_counts_before = _shot_counter_fields(data)
        shots_used = split_counts_before["nbv_shots_used"]
        if not parsed_specs:
            plan_zero_views = True
            return {
                "ok": True,
                "session_id": session_id,
                "purpose": "mesh_nbv",
                "requested_views": 0,
                "captured_count": 0,
                "captured": [],
                "aborted": False,
                "abort_reason": None,
                "shots_used": shots_used,
                "shots_remaining": max(0, shot_limit - shots_used),
                **split_counts_before,
            }

        if shots_used + len(parsed_specs) > shot_limit:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Executing {len(parsed_specs)} NBV views exceeds remaining shot budget "
                    f"({max(0, shot_limit - shots_used)} remaining of {shot_limit}). "
                    "Increase the AI photo allowance in OrbitScan Studio to continue."
                ),
            )

        _ACTIVE_VISION_BUSY_SESSION = session_id
        entered_capture = True
    except Exception as exc:
        pre_capture_error = str(getattr(exc, "detail", exc))
        raise
    finally:
        if emitted_plan and not entered_capture and _ACTIVE_VISION_BUSY_SESSION is None:
            await _emit_active_vision_activity(
                session_id,
                {
                    "active": False,
                    "phase": "completed" if plan_zero_views else "error",
                    "purpose": "mesh_nbv",
                    "message": (
                        "No unseen mesh gaps found — no extra shots needed."
                        if plan_zero_views
                        else f"NBV planning stopped: {(pre_capture_error or 'error')[:140]}"
                    ),
                },
            )

    captured: List[Dict[str, Any]] = []
    aborted = False
    abort_reason: Optional[str] = None
    latest_shots_used = shots_used

    nbv_error: Optional[str] = None
    started_at = round(time.time(), 3)
    lease_mgr = getattr(hub, "hardware_lease", None)
    lease_acquired = False
    try:
        if lease_mgr is not None:
            await lease_mgr.acquire("active_vision", session_id=session_id, label="AI Active Vision NBV")
            lease_acquired = True
        for idx, spec in enumerate(parsed_specs, start=1):
            if getattr(hub.rig, "_stop_requested", False):
                aborted = True
                abort_reason = "emergency_stop"
                break
            shot_res = await _run_single_capture(
                session_id,
                spec,
                shot_limit=shot_limit,
                reset_on_exit=False,
                step_index=idx,
                total_steps=len(parsed_specs),
                started_at=started_at,
                shots_used_before=latest_shots_used,
            )
            captured.append(shot_res)
            latest_shots_used = int(shot_res.get("shots_used", latest_shots_used))
    except Exception as exc:
        nbv_error = str(getattr(exc, "detail", exc))
        raise
    finally:
        if lease_acquired and lease_mgr is not None:
            try:
                await asyncio.shield(lease_mgr.release("active_vision", session_id=session_id))
            except Exception:
                pass
        # Emit terminal activity BEFORE optics reset so reset WS frames remain strictly last.
        is_estop = aborted or bool(getattr(hub.rig, "_stop_requested", False))
        term_phase = "aborted" if is_estop else ("error" if nbv_error is not None else "completed")
        last_fn = captured[-1].get("filename") if captured else None
        term_msg = (
            f"AI NBV sweep stopped ({len(captured)}/{len(parsed_specs)} captured) — resetting optics."
            if is_estop
            else (
                f"AI NBV sweep failed after {len(captured)}/{len(parsed_specs)}: {nbv_error[:120]}"
                if nbv_error is not None
                else f"AI NBV sweep complete ({len(captured)}/{len(parsed_specs)} captured) — resetting optics."
            )
        )
        if term_phase in ("error", "aborted"):
            try:
                from backend import chat_stream

                await chat_stream.record_session_chat_event(
                    session_id,
                    {
                        "id": f"av_nbv_term:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                        "source": "active_vision",
                        "sender": "Active Vision",
                        "type": "assistant",
                        "stage": term_phase,
                        "status": term_phase,
                        "ok": False,
                        "tone": "warn" if term_phase == "aborted" else "error",
                        "text": term_msg,
                    },
                    broadcast=True,
                )
            except Exception:
                pass
        await _emit_active_vision_activity(
            session_id,
            {
                "active": False,
                "phase": term_phase,
                "purpose": "mesh_nbv",
                "step_index": len(captured),
                "total_steps": len(parsed_specs),
                "shots_used": latest_shots_used,
                "shot_limit": shot_limit,
                "last_filename": last_fn,
                "optics_reset": True,
                "started_at": started_at,
                "message": term_msg,
            },
        )
        await _reset_optics_and_lighting(session_id)
        _ACTIVE_VISION_BUSY_SESSION = None

    final_split_counts = _shot_counter_fields(_require_ctx("load_session")(session_id))
    return {
        "ok": not aborted,
        "session_id": session_id,
        "purpose": "mesh_nbv",
        "requested_views": len(parsed_specs),
        "captured_count": len(captured),
        "captured": captured,
        "aborted": aborted,
        "abort_reason": abort_reason,
        "shots_used": latest_shots_used,
        "shots_remaining": max(0, shot_limit - latest_shots_used),
        **final_split_counts,
    }


_VALID_FLIP_NEXT_ACTIONS = frozenset({"closeup_photos", "pass2_scan", "either"})
_VALID_FLIP_ACK_STATUSES = frozenset({"flipped", "dismissed"})
_DEFAULT_FLIP_ORIENTATION = "Flip the part upside down (180°) so the occluded underside faces upward"


def _strip_ctrl_chars(raw: Any, *, max_len: int) -> str:
    txt = str(raw if raw is not None else "")
    cleaned = "".join(ch for ch in txt if ord(ch) >= 32 and ord(ch) != 127)
    return cleaned.strip()[:max_len]


@router.post("/api/sessions/{session_id}/active-vision/request-flip")
async def request_active_vision_part_flip(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Request that the user physically flip the part over and send an immediate notification.

    Does NOT actuate any hardware, so it works whether or not AI rig control is armed.
    """
    body = payload if isinstance(payload, dict) else {}
    raw_reason = body.get("reason")
    if not isinstance(raw_reason, str):
        raise HTTPException(status_code=400, detail="reason (non-empty string) is required")
    clean_reason = _strip_ctrl_chars(raw_reason, max_len=500)
    if not clean_reason:
        raise HTTPException(status_code=400, detail="reason (non-empty string) is required")

    raw_orient = body.get("target_orientation")
    if raw_orient is None:
        clean_orient = _DEFAULT_FLIP_ORIENTATION
    elif isinstance(raw_orient, str):
        clean_orient = _strip_ctrl_chars(raw_orient, max_len=200) or _DEFAULT_FLIP_ORIENTATION
    else:
        raise HTTPException(status_code=400, detail="target_orientation must be a string")

    raw_features = body.get("missing_features")
    clean_features: List[str] = []
    if raw_features is not None:
        if not isinstance(raw_features, list) or len(raw_features) > 12 or not all(isinstance(x, str) for x in raw_features):
            raise HTTPException(status_code=400, detail="missing_features must be a list of at most 12 strings")
        for item in raw_features:
            cleaned_item = _strip_ctrl_chars(item, max_len=120)
            if cleaned_item:
                clean_features.append(cleaned_item)

    raw_next = body.get("next_action", "either")
    if not isinstance(raw_next, str) or raw_next.strip().lower() not in _VALID_FLIP_NEXT_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail="next_action must be one of: closeup_photos, pass2_scan, either",
        )
    next_action = raw_next.strip().lower()

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    _require_ctx("session_dir")(session_id)

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        part_name = _strip_ctrl_chars(data.get("name") or session_id, max_len=100) or session_id
        flip_req: Dict[str, Any] = {
            "id": f"flip_{uuid.uuid4().hex[:8]}",
            "status": "pending",
            "reason": clean_reason,
            "target_orientation": clean_orient,
            "missing_features": clean_features,
            "next_action": next_action,
            "requested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "acknowledged_at": None,
            "user_note": "",
        }
        data["part_flip_request"] = flip_req
        flip_gate_ev: Optional[Dict[str, Any]] = None
        flip_latest_seq = 0
        try:
            from backend import chat_stream

            flip_gate_id = f"part_flip:{flip_req['id']}"
            flip_detail = f"{clean_reason} — {clean_orient}"
            if clean_features:
                flip_detail += f" (Missing: {', '.join(clean_features[:4])})"
            flip_gate_ev = chat_stream.append_project_chat_event(
                data,
                {
                    "id": f"gate:{flip_gate_id}",
                    "source": "active_vision",
                    "run_id": flip_req["id"],
                    "sender": "Active Vision",
                    "type": "gate",
                    "stage": "part_flip",
                    "status": "pending",
                    "text": flip_detail,
                    "tone": "warn",
                    "gate": {
                        "gate_id": flip_gate_id,
                        "gate_kind": "part_flip",
                        "status": "pending",
                        "blocking": True,
                        "title": "Flip Part Over on Platter",
                        "detail": flip_detail,
                        "inspect_target": {"stage": 1, "layer": "raw"},
                        "actions": [
                            {"id": "flipped", "label": "Part Flipped — Resume", "cls": "emerald"},
                            {"id": "dismissed", "label": "Skip Flip", "cls": "ghost"},
                        ],
                        "meta": {"flip_id": flip_req["id"], "next_action": next_action},
                    },
                },
            )
            flip_latest_seq = int(data.get("project_chat_seq") or 0)
        except Exception:
            pass
        save_session(session_id, data)

    if flip_gate_ev:
        try:
            from backend import chat_stream

            await chat_stream.broadcast_project_chat_event(session_id, flip_gate_ev, flip_latest_seq)
        except Exception:
            pass

    feat_suffix = f" Missing: {', '.join(clean_features[:4])}." if clean_features else ""
    notif_body = f"{clean_reason} — {clean_orient}.{feat_suffix}"
    notif_res: Dict[str, Any] = {"ok": False, "skipped": "unavailable"}
    try:
        notif_res = await notifier.notify_event(
            "part_flip_requested",
            session_id,
            title=f"Flip Part: {part_name}",
            body=notif_body[:360],
            dedupe_key=f"{session_id}:part_flip:{flip_req['id']}",
        )
    except Exception as exc:
        logger.warning("part_flip_requested notification failed for session=%s: %s", session_id, exc)
        notif_res = {"ok": False, "error": str(exc)[:160]}

    try:
        clients = getattr(hub, "clients", None)
        targets = set(clients.keys()) if isinstance(clients, dict) else set()
        targets.add(session_id)
        for sid in targets:
            await hub.broadcast(
                sid,
                {"type": "part_flip_requested", "session_id": session_id, "flip_request": flip_req},
            )
            await hub.broadcast(sid, {"type": "session_updated", "session": data})
    except Exception:
        pass

    return {
        "ok": True,
        "session_id": session_id,
        "flip_request": flip_req,
        "notification": notif_res,
        "next_step": (
            "The user has been notified to flip the part. Pause/wait or check "
            "active_vision_status for part_flip_request.status == 'flipped' before "
            "capturing flipped close-ups or continuing."
        ),
    }


@router.post("/api/sessions/{session_id}/active-vision/flip-ack")
async def acknowledge_active_vision_part_flip(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Acknowledge or dismiss a pending agent part-flip request."""
    body = payload if isinstance(payload, dict) else {}
    raw_status = body.get("status")
    if not isinstance(raw_status, str) or raw_status.strip().lower() not in _VALID_FLIP_ACK_STATUSES:
        raise HTTPException(status_code=400, detail="status must be 'flipped' or 'dismissed'")
    ack_status = raw_status.strip().lower()
    raw_note = body.get("user_note", "")
    if not isinstance(raw_note, str):
        raise HTTPException(status_code=400, detail="user_note must be a string")
    clean_note = _strip_ctrl_chars(raw_note, max_len=300)
    resume_agent = True
    if "resume_agent" in body:
        resume_agent = _parse_strict_bool(body.get("resume_agent"), "resume_agent")

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    _require_ctx("session_dir")(session_id)

    if resume_agent:
        try:
            from backend import cad_agent

            cad_agent.mark_part_flip_resuming(session_id)
        except Exception:
            pass

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    async with hub.session_lock(session_id):
        data = load_session(session_id)
        existing = data.get("part_flip_request")
        if isinstance(existing, dict):
            flip_req = dict(existing)
        else:
            flip_req = {
                "id": f"flip_{uuid.uuid4().hex[:8]}",
                "reason": "",
                "target_orientation": _DEFAULT_FLIP_ORIENTATION,
                "missing_features": [],
                "next_action": "either",
                "requested_at": now_iso,
            }
        flip_req["status"] = ack_status
        flip_req["acknowledged_at"] = now_iso
        flip_req["user_note"] = clean_note
        data["part_flip_request"] = flip_req
        resolved_flip_ev: Optional[Dict[str, Any]] = None
        resolved_flip_seq = 0
        try:
            from backend import chat_stream

            if flip_req.get("id"):
                resolved_flip_ev, already_res = chat_stream.resolve_project_gate(
                    data,
                    f"part_flip:{flip_req['id']}",
                    action_id=ack_status,
                    resolved_label="Part Flipped" if ack_status == "flipped" else "Flip Skipped",
                    resolved_at=now_iso,
                )
                if already_res:
                    resolved_flip_ev = None
                resolved_flip_seq = int(data.get("project_chat_seq") or 0)
        except Exception:
            pass
        save_session(session_id, data)

    if resolved_flip_ev:
        try:
            from backend import chat_stream

            await chat_stream.broadcast_project_chat_event(session_id, resolved_flip_ev, resolved_flip_seq)
        except Exception:
            pass

    try:
        clients = getattr(hub, "clients", None)
        targets = set(clients.keys()) if isinstance(clients, dict) else set()
        targets.add(session_id)
        for sid in targets:
            await hub.broadcast(
                sid,
                {"type": "part_flip_updated", "session_id": session_id, "flip_request": flip_req},
            )
            await hub.broadcast(sid, {"type": "session_updated", "session": data})
    except Exception:
        pass

    resume_res: Dict[str, Any] = {"resumed": False, "reason": "skipped_by_caller"}
    if resume_agent:
        try:
            from backend import cad_agent

            resume_res = await cad_agent.resume_cad_job_after_part_flip(session_id, flip_req)
        except Exception as exc:
            logger.warning("Failed to auto-resume CAD job after part flip for session=%s: %s", session_id, exc)
            resume_res = {"resumed": False, "reason": "error", "error": str(exc)[:200]}

    return {
        "ok": True,
        "session_id": session_id,
        "flip_request": flip_req,
        "cad_job_resumed": resume_res,
    }
