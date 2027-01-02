# SPDX-License-Identifier: AGPL-3.0-or-later
"""AI-Assisted Pre-Scan Mesh Setup Routes & Orchestrator for OrbitScan Studio.

Provides clean, fail-closed HTTP endpoints and an automated 3-phase pre-flight
orchestrator that probes the part on the turntable, optimizes continuous optical
zoom (`0.50..8.00`, `0.01` precision), lighting/torch, and focus before launching
Auto-Scan:

- `GET  /api/sessions/{session_id}/prescan-setup/status`
- `POST /api/sessions/{session_id}/prescan-setup/probe`
- `POST /api/sessions/{session_id}/prescan-setup/analyze`
- `POST /api/sessions/{session_id}/prescan-setup/request-calibration`
- `POST /api/sessions/{session_id}/prescan-setup/calibration-ack`
- `POST /api/sessions/{session_id}/prescan-setup/apply`
- `POST /api/sessions/{session_id}/prescan-setup/cancel`

Key invariants:
1. Probe uploads matching active `pair_id` are intercepted and written ONLY under
   `scans/{sid}/prescan_probes/` (symlink-safe via `ensure_within_dir`), NEVER
   polluting `session["frames"]`.
2. Zoom is strictly continuous (`0.50..8.00`, rounded to 2 decimal places) and
   NEVER snapped to discrete stops `[0.5, 1, 2, 4]`.
3. Hardware interlocks (connected rig, homed arm unless manual-arm, no active
   Auto-Scan / calibration / Active-Vision / E-stop) are enforced before motion.
4. Phone optics are always reset in `finally:` unless `keep_optics=True` (and
   always reset on E-stop, cancellation, or error).
5. `backend.prescan_optics` is loaded lazily via `_load_prescan_optics()`, with
   a minimal pure-Python fallback when that module is not yet present.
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
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple, Union
import urllib.parse
import uuid

from fastapi import APIRouter, Body, HTTPException
import numpy as np
from PIL import Image

from backend import notifier
from backend.process_launcher import run_cmd as _run_cmd
from backend.rig_controller import RigNotHomedError
from backend.security import ensure_within_dir, read_upload_limited

logger = logging.getLogger(__name__)

router = APIRouter()

ARM_DEG_MIN = 15.0
ARM_DEG_MAX = 65.0
TURNTABLE_DEG_ABS_MAX = 3600.0

ZOOM_MIN = 0.50
ZOOM_MAX = 8.00
EV_BIAS_MIN = -2.0
EV_BIAS_MAX = 2.0
FOCUS_MIN = 0.0
FOCUS_MAX = 1.0
FOCUS_BRACKET_MIN = 1
FOCUS_BRACKET_MAX = 5
SETTLE_MS_MIN = 0
SETTLE_MS_MAX = 3000
DEFAULT_SETTLE_MS = 250
UPLOAD_TIMEOUT_MIN_S = 0.05
UPLOAD_TIMEOUT_MAX_S = 60.0
DEFAULT_UPLOAD_TIMEOUT_S = 15.0

ALLOWED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff"})
DEFAULT_CAPTURE_PROFILES = frozenset(
    {
        "standard_rear_1x",
        "close_2x_telephoto",
        "front_truedepth_ir",
        "two_pass_lidar_macro",
        "photometric_4led",
    }
)
VALID_STATUSES = frozenset(
    {
        "idle",
        "probing",
        "awaiting_agent",
        "awaiting_part_removal",
        "calibrating",
        "awaiting_part_replace",
        "ready",
        "completed",
        "cancelled",
        "failed",
    }
)
VALID_CALIBRATION_ACK_ACTIONS = frozenset({"part_removed", "override_skip", "part_replaced"})

DEFAULT_CALIBRATION_REASON = (
    "Close-up zoom hides the ArUco calibration mat. Remove the part briefly so OrbitScan can "
    "capture a 1.0× scale reference, or override to continue without re-calibrating."
)

_CTX: Dict[str, Any] = {}


def configure_context(
    *,
    get_hub: Callable[[], Any],
    get_scans_dir: Callable[[], Path],
    session_dir: Callable[[str], Path],
    load_session: Callable[[str], Dict[str, Any]],
    save_session: Callable[[str, Dict[str, Any]], None],
    now_ms: Callable[[], float],
    start_auto_scan: Optional[Callable[[str, Dict[str, Any]], Awaitable[Dict[str, Any]]]] = None,
    load_global_rig_calibration: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    valid_capture_profiles: Optional[Any] = None,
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
            "start_auto_scan": start_auto_scan,
            "load_global_rig_calibration": load_global_rig_calibration,
            "valid_capture_profiles": (
                frozenset(valid_capture_profiles)
                if valid_capture_profiles is not None
                else DEFAULT_CAPTURE_PROFILES
            ),
        }
    )


# Alias for parity with `active_vision_routes.bind`
bind = configure_context


def _require_ctx(key: str) -> Any:
    val = _CTX.get(key)
    if val is None:
        raise RuntimeError(f"prescan_setup_routes not configured: missing '{key}'")
    return val


def _allowed_capture_profiles() -> frozenset[str]:
    profiles = _CTX.get("valid_capture_profiles")
    return profiles if isinstance(profiles, frozenset) else DEFAULT_CAPTURE_PROFILES


def _get_probe_waiters(hub: Any) -> Dict[Tuple[str, str], Dict[str, Any]]:
    waiters = getattr(hub, "prescan_probe_waiters", None)
    if not isinstance(waiters, dict):
        waiters = {}
        hub.prescan_probe_waiters = waiters
    return waiters


def _get_setup_tasks(hub: Any) -> Dict[str, asyncio.Task]:
    tasks = getattr(hub, "prescan_setup_tasks", None)
    if not isinstance(tasks, dict):
        tasks = {}
        hub.prescan_setup_tasks = tasks
    return tasks


def get_active_prescan_session(hub: Optional[Any] = None) -> Optional[str]:
    """Return session_id with an actively running pre-scan orchestrator task, or None."""
    if hub is None:
        getter = _CTX.get("get_hub")
        if not callable(getter):
            return None
        try:
            hub = getter()
        except Exception:
            return None
    tasks = getattr(hub, "prescan_setup_tasks", None)
    if not isinstance(tasks, dict):
        return None
    for sid, task in list(tasks.items()):
        if task is not None and not task.done():
            return sid
    return None


# ---------------------------------------------------------------------------
# Strict validation & security helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _strip_ctrl_chars(raw: Any, *, max_len: int = 400) -> str:
    txt = str(raw if raw is not None else "")
    cleaned = "".join(ch for ch in txt if ord(ch) >= 32 and ord(ch) != 127)
    return cleaned.strip()[:max_len]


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


def _parse_zoom_factor(raw: Any, name: str = "zoom_factor", *, default: float = 1.0) -> float:
    """Validate continuous optical zoom in [0.50, 8.00] rounded to 2 decimals (NEVER snapped)."""
    if raw is None:
        return round(float(default), 2)
    val = _parse_strict_float(raw, name, low=ZOOM_MIN, high=ZOOM_MAX)
    return round(val, 2)


def _clamp_zoom_continuous(val: float) -> float:
    """Clamp and round continuous zoom to [0.50, 8.00] with 0.01 precision."""
    if not math.isfinite(val):
        return 1.0
    return round(max(ZOOM_MIN, min(ZOOM_MAX, float(val))), 2)


def _parse_arm_deg(raw: Any, name: str = "arm_deg") -> float:
    return round(_parse_strict_float(raw, name, low=ARM_DEG_MIN, high=ARM_DEG_MAX), 2)


def _clamp_arm_deg(val: float) -> float:
    return round(max(ARM_DEG_MIN, min(ARM_DEG_MAX, float(val))), 2)


def _parse_turntable_deg(raw: Any, name: str = "turntable_deg") -> float:
    val = _parse_strict_float(raw, name, low=-TURNTABLE_DEG_ABS_MAX, high=TURNTABLE_DEG_ABS_MAX)
    return round(val % 360.0, 2)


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


def _parse_focus_settings(
    raw_mode: Any,
    raw_position: Any,
) -> Tuple[str, Union[str, float]]:
    """Strictly validate focus_mode ('auto'|'manual') and focus_position (0.0..1.0 or 'auto')."""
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
    if mode == "auto":
        return ("auto", "auto")
    return ("manual", round(pos, 4))


def _synthesize_focus_bracket_positions(count: int, center: Optional[float] = None, spread: float = 0.14) -> List[float]:
    n = max(FOCUS_BRACKET_MIN, min(FOCUS_BRACKET_MAX, int(count)))
    if n <= 1:
        return []
    c = 0.5
    if isinstance(center, (int, float)) and not isinstance(center, bool) and math.isfinite(float(center)):
        c = max(0.0, min(1.0, float(center)))
    half = max(0.04, min(0.45, float(spread)))
    lo = max(0.0, c - half)
    hi = min(1.0, c + half)
    if hi - lo < 0.04:
        lo = max(0.0, min(0.92, c - 0.04))
        hi = min(1.0, lo + 0.08)
    step = (hi - lo) / float(n - 1)
    return [round(lo + i * step, 4) for i in range(n)]


def _parse_focus_bracket_positions(
    raw: Any,
    count: int,
    *,
    center: Optional[float] = None,
) -> List[float]:
    if count <= 1:
        if raw is not None:
            if not isinstance(raw, list):
                raise HTTPException(status_code=400, detail="focus_bracket_positions must be a list")
            if len(raw) > 0:
                raise HTTPException(
                    status_code=400,
                    detail="focus_bracket_positions must be empty when focus_bracket_count is 1",
                )
        return []
    if raw is None:
        return _synthesize_focus_bracket_positions(count, center=center)
    if not isinstance(raw, list) or len(raw) < 2 or len(raw) > FOCUS_BRACKET_MAX:
        raise HTTPException(
            status_code=400,
            detail="focus_bracket_positions must be a list of 2 to 5 finite floats in [0.0, 1.0]",
        )
    out: List[float] = []
    for idx, item in enumerate(raw):
        out.append(round(_parse_strict_float(item, f"focus_bracket_positions[{idx}]", low=0.0, high=1.0), 4))
    return out


def _validate_image_ext(filename: Optional[str]) -> str:
    raw = str(filename or "").strip()
    ext = Path(raw).suffix.lower() if raw else ""
    if not ext:
        return ".jpg"
    if ext not in ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported image extension '{ext}'.")
    return ext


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


def _resolve_prescan_probes_dir(sdir: Path, *, create: bool = False) -> Path:
    """Validate and optionally create `scans/{sid}/prescan_probes/` with strict symlink hygiene."""
    scans_dir = Path(_require_ctx("get_scans_dir")())
    _reject_symlink_chain(sdir, scans_dir, "session directory")
    probes_dir = sdir / "prescan_probes"
    resolved = _reject_symlink_chain(probes_dir, sdir, "prescan_probes directory")
    if create:
        probes_dir.mkdir(parents=True, exist_ok=True)
        resolved = _reject_symlink_chain(probes_dir, sdir, "prescan_probes directory")
    return resolved


def _atomic_write_text_safe(target: Path, anchor: Path, text: str, label: str) -> Path:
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


def _convert_heif_to_sibling_jpg(src_path: Path, probes_dir: Path, stem: str) -> Optional[Path]:
    safe_src = _reject_symlink_chain(src_path, probes_dir, "probe heif source")
    jpg_target = _reject_symlink_chain(probes_dir / f"{stem}.jpg", probes_dir, "probe sibling jpg")

    tmp_pil = _reject_symlink_chain(
        probes_dir / f".{stem}.{uuid.uuid4().hex[:6]}.pil.jpg",
        probes_dir,
        "probe pil temp jpg",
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

    sips_bin = Path("/usr/bin/sips")
    if sips_bin.is_file() and not sips_bin.is_symlink():
        tmp_sips = _reject_symlink_chain(
            probes_dir / f".{stem}.{uuid.uuid4().hex[:6]}.sips.jpg",
            probes_dir,
            "probe sips temp jpg",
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


def _resolve_rig_calibration(session_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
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


# ---------------------------------------------------------------------------
# Lazy `backend.prescan_optics` adapter + minimal pure-Python fallback
# ---------------------------------------------------------------------------


def _call_with_compatible_kwargs(fn: Callable[..., Any], candidate_kwargs: Dict[str, Any]) -> Any:
    """Invoke `fn` passing only accepted keyword arguments (or all if **kwargs present)."""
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


class _FallbackPrescanOptics:
    """Minimal pure-Python CV fallback used ONLY when `backend.prescan_optics` is not yet merged."""

    @staticmethod
    def analyze_prescan_probe(
        image_path: Union[str, Path],
        *,
        zoom_factor: float = 1.0,
        torch: bool = False,
        focus_position: Union[str, float] = "auto",
        ev_bias: float = 0.0,
        mat_preset: str = "standard",
        **_: Any,
    ) -> Dict[str, Any]:
        width, height = 1920, 1080
        mean_luma = 128.0
        highlight_clip_frac = 0.0
        shadow_frac = 0.05
        sharpness = 120.0
        fill_ratio = 0.42
        edge_clipped = False
        bbox_frac = [0.29, 0.29, 0.71, 0.71]

        p = Path(image_path)
        if p.is_file() and not p.is_symlink():
            try:
                import numpy as np
                from PIL import Image, ImageOps

                with Image.open(p) as im:
                    rgb = ImageOps.exif_transpose(im).convert("RGB")
                    width, height = int(rgb.width), int(rgb.height)
                    small = rgb.resize((min(320, max(16, width)), min(240, max(16, height))))
                    arr = np.asarray(small, dtype=np.float32)
                    gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
                    mean_luma = round(float(gray.mean()), 2)
                    highlight_clip_frac = round(float((gray >= 250.0).mean()), 4)
                    shadow_frac = round(float((gray <= 35.0).mean()), 4)
                    gx = np.diff(gray, axis=1)
                    gy = np.diff(gray, axis=0)
                    sharpness = round(float(np.mean(gx * gx) + np.mean(gy * gy)), 2)

                    # Estimate foreground bbox relative to border median luminance
                    border = np.concatenate(
                        [gray[0, :], gray[-1, :], gray[:, 0], gray[:, -1]]
                    )
                    bg = float(np.median(border))
                    diff = np.abs(gray - bg)
                    fg = diff > max(18.0, float(np.std(gray)) * 0.65)
                    ys, xs = np.where(fg)
                    if xs.size >= 16:
                        h_s, w_s = gray.shape
                        x0 = float(xs.min()) / float(w_s)
                        x1 = float(xs.max() + 1) / float(w_s)
                        y0 = float(ys.min()) / float(h_s)
                        y1 = float(ys.max() + 1) / float(h_s)
                        bbox_frac = [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]
                        fill_ratio = round(max(x1 - x0, y1 - y0), 4)
                        edge_clipped = bool(x0 <= 0.02 or y0 <= 0.02 or x1 >= 0.98 or y1 >= 0.98)
            except Exception as exc:
                logger.debug("Fallback probe image inspect skipped for %s: %s", p.name, exc)

        return {
            "ok": True,
            "engine": "fallback",
            "image_path": str(p),
            "width": width,
            "height": height,
            "mean_luma": mean_luma,
            "highlight_clip_frac": highlight_clip_frac,
            "shadow_frac": shadow_frac,
            "sharpness": sharpness,
            "object_bbox_frac": bbox_frac,
            "fill_ratio": fill_ratio,
            "edge_clipped": edge_clipped,
            "detected_markers": 0,
            "scale_mm_per_unit": None,
            "zoom_factor": _clamp_zoom_continuous(float(zoom_factor)),
            "torch": bool(torch),
            "focus_position": focus_position,
            "ev_bias": round(float(ev_bias), 3),
            "mat_preset": str(mat_preset or "standard"),
        }

    @staticmethod
    def recommend_best_zoom(
        probes: List[Dict[str, Any]],
        *,
        target_fill: float = 0.72,
        min_zoom: float = ZOOM_MIN,
        max_zoom: float = ZOOM_MAX,
        **_: Any,
    ) -> Dict[str, Any]:
        fills: List[float] = []
        clipped = False
        base_zoom = 1.0
        for pr in probes or []:
            an = pr.get("analysis") if isinstance(pr.get("analysis"), dict) else pr
            if not isinstance(an, dict):
                continue
            if an.get("edge_clipped") is True:
                clipped = True
            fr = an.get("fill_ratio")
            if isinstance(fr, (int, float)) and not isinstance(fr, bool) and math.isfinite(float(fr)) and float(fr) > 0.0:
                fills.append(float(fr))
            zf = an.get("zoom_factor")
            if isinstance(zf, (int, float)) and not isinstance(zf, bool) and math.isfinite(float(zf)) and float(zf) > 0.0:
                base_zoom = float(zf)

        max_fill = max(fills) if fills else 0.5
        if clipped:
            rec = max(min_zoom, base_zoom - 0.10)
            reason = "Object approached frame boundary; backing off zoom slightly."
        elif max_fill > 0.05:
            raw_zoom = base_zoom * (float(target_fill) / max_fill)
            rec = max(1.0, min(4.0, raw_zoom))
            reason = f"Continuous zoom tuned for ~{int(round(target_fill * 100))}% framing (measured {int(round(max_fill * 100))}%)."
        else:
            rec = 1.0
            reason = "Default 1.0× framing."

        rec_clamped = round(max(float(min_zoom), min(float(max_zoom), float(rec))), 2)
        return {
            "recommended_zoom": rec_clamped,
            "zoom_factor": rec_clamped,
            "max_fill_ratio": round(max_fill, 4),
            "edge_clipped": clipped,
            "reason": reason,
        }

    @staticmethod
    def evaluate_focus_sweep(
        focus_samples: List[Dict[str, Any]],
        **_: Any,
    ) -> Dict[str, Any]:
        scored: List[Tuple[float, float]] = []
        for s in focus_samples or []:
            if not isinstance(s, dict):
                continue
            fp = s.get("focus_position")
            sh = s.get("sharpness")
            if sh is None and isinstance(s.get("analysis"), dict):
                sh = s["analysis"].get("sharpness")
            if (
                isinstance(fp, (int, float))
                and not isinstance(fp, bool)
                and math.isfinite(float(fp))
                and isinstance(sh, (int, float))
                and not isinstance(sh, bool)
                and math.isfinite(float(sh))
            ):
                scored.append((max(0.0, min(1.0, float(fp))), float(sh)))

        if not scored:
            return {
                "focus_mode": "auto",
                "best_focus_position": "auto",
                "focus_position": "auto",
                "focus_bracket_count": 1,
                "focus_bracket_positions": [],
                "sharpness_scores": [],
                "reason": "No manual focus sweep samples provided; using auto focus.",
            }

        best_fp, best_sh = max(scored, key=lambda pair: pair[1])
        best_fp = round(best_fp, 4)
        min_sh = min(p[1] for p in scored)
        bracket_count = 1
        bracket_positions: List[float] = []
        if len(scored) >= 3 and best_sh > 0.0 and (min_sh / best_sh) < 0.55:
            bracket_count = 3
            bracket_positions = _synthesize_focus_bracket_positions(3, center=best_fp, spread=0.12)

        return {
            "focus_mode": "manual",
            "best_focus_position": best_fp,
            "focus_position": best_fp,
            "focus_bracket_count": bracket_count,
            "focus_bracket_positions": bracket_positions,
            "sharpness_scores": [{"focus_position": round(fp, 4), "sharpness": round(sh, 2)} for fp, sh in scored],
            "reason": f"Peak sharpness ({best_sh:.1f}) at focus position {best_fp:.2f}.",
        }

    @staticmethod
    def assess_calibration_need(
        probes: List[Dict[str, Any]],
        *,
        zoom_factor: float = 1.0,
        rig_calibration: Optional[Dict[str, Any]] = None,
        session_data: Optional[Dict[str, Any]] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        has_rig_cal = bool(isinstance(rig_calibration, dict) and rig_calibration and rig_calibration.get("valid") is not False)
        has_scale_ref = bool(
            isinstance(session_data, dict)
            and (
                isinstance(session_data.get("prescan_scale_reference"), dict)
                or session_data.get("calibration_scale_mm_per_unit") is not None
            )
        )
        max_markers = 0
        for pr in probes or []:
            an = pr.get("analysis") if isinstance(pr.get("analysis"), dict) else pr
            if isinstance(an, dict):
                dm = an.get("detected_markers")
                if isinstance(dm, int) and not isinstance(dm, bool):
                    max_markers = max(max_markers, dm)

        zf = _clamp_zoom_continuous(float(zoom_factor))
        cal_needed = bool(zf > 1.35 and not has_rig_cal and not has_scale_ref and max_markers < 2)
        reason = (
            f"Recommended {zf:.2f}× framing hides the ArUco calibration mat ({max_markers} markers visible). "
            "Remove the part briefly for a 1.0× scale reference, or override to keep the part in place."
            if cal_needed
            else "Scale calibration satisfied."
        )
        return {
            "calibration_needed": cal_needed,
            "reason": reason,
            "allow_override": True,
            "detected_markers": max_markers,
            "has_rig_calibration": has_rig_cal,
            "has_prescan_scale_reference": has_scale_ref,
        }

    @staticmethod
    def build_prescan_setup_plan(
        probes: List[Dict[str, Any]],
        *,
        focus_samples: Optional[List[Dict[str, Any]]] = None,
        rig_calibration: Optional[Dict[str, Any]] = None,
        session_data: Optional[Dict[str, Any]] = None,
        target_fill: float = 0.72,
        **_: Any,
    ) -> Dict[str, Any]:
        zoom_res = _FallbackPrescanOptics.recommend_best_zoom(probes, target_fill=target_fill)
        zoom_factor = _clamp_zoom_continuous(float(zoom_res["recommended_zoom"]))
        focus_res = _FallbackPrescanOptics.evaluate_focus_sweep(focus_samples or [])
        cal_res = _FallbackPrescanOptics.assess_calibration_need(
            probes,
            zoom_factor=zoom_factor,
            rig_calibration=rig_calibration,
            session_data=session_data,
        )

        # Evaluate torch preference from probes
        torch_on = False
        ev_bias = 0.0
        dark_probes = [
            (pr.get("analysis") if isinstance(pr.get("analysis"), dict) else pr)
            for pr in (probes or [])
            if isinstance(pr, dict)
        ]
        torch_true = [a for a in dark_probes if isinstance(a, dict) and a.get("torch") is True]
        torch_false = [a for a in dark_probes if isinstance(a, dict) and a.get("torch") is not True]
        if torch_true:
            best_t = torch_true[-1]
            best_f = torch_false[-1] if torch_false else None
            t_clip = float(best_t.get("highlight_clip_frac") or 0.0)
            t_luma = float(best_t.get("mean_luma") or 128.0)
            f_luma = float(best_f.get("mean_luma") or 128.0) if best_f else 80.0
            if t_clip < 0.08 and t_luma >= f_luma + 5.0:
                torch_on = True
        elif torch_false:
            avg_luma = sum(float(a.get("mean_luma") or 128.0) for a in torch_false) / max(1, len(torch_false))
            if avg_luma < 80.0:
                torch_on = True

        auto_torch = not torch_on
        capture_profile = "standard_rear_1x"
        if isinstance(session_data, dict):
            raw_cp = str(session_data.get("capture_profile") or "").strip().lower()
            if raw_cp in _allowed_capture_profiles():
                capture_profile = raw_cp

        return {
            "zoom_factor": zoom_factor,
            "focus_mode": focus_res["focus_mode"],
            "focus_position": focus_res["focus_position"],
            "focus_bracket_count": int(focus_res["focus_bracket_count"]),
            "focus_bracket_positions": list(focus_res["focus_bracket_positions"]),
            "torch": torch_on,
            "auto_torch": auto_torch,
            "ev_bias": ev_bias,
            "capture_profile": capture_profile,
            "calibration_needed": bool(cal_res["calibration_needed"]),
            "calibration_reason": str(cal_res["reason"]),
            "calibration_overridden": False,
            "notes": zoom_res.get("reason") or "",
        }


def _load_prescan_optics() -> Any:
    """Lazy-load `backend.prescan_optics`, falling back to `_FallbackPrescanOptics` if absent."""
    try:
        return importlib.import_module("backend.prescan_optics")
    except (ImportError, ModuleNotFoundError):
        return _FallbackPrescanOptics


def _load_probe_rgb(path: Path) -> Optional[np.ndarray]:
    """Load a probe image as uint8 RGB ndarray via vision_pipeline (with PIL fallback)."""
    try:
        vp = importlib.import_module("backend.vision_pipeline")
        img_rgb, _ = vp.load_image_rgb_and_exif(path)
        if isinstance(img_rgb, np.ndarray) and img_rgb.size > 0:
            return img_rgb
    except Exception:
        pass
    try:
        with Image.open(path) as im:
            return np.asarray(im.convert("RGB"), dtype=np.uint8)
    except Exception:
        return None


def _flatten_probes_for_optics(probes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flatten stored probe wrappers (`{id, pose, optics, analysis}`) into flat optics dicts."""
    flat: List[Dict[str, Any]] = []
    for p in probes or []:
        if not isinstance(p, dict):
            continue
        an = p.get("analysis") if isinstance(p.get("analysis"), dict) else None
        if an is None:
            flat.append(dict(p))
            continue
        optics = p.get("optics") if isinstance(p.get("optics"), dict) else {}
        pose = p.get("pose") if isinstance(p.get("pose"), dict) else {}
        merged: Dict[str, Any] = {}
        for k in ("zoom_factor", "torch", "focus_position", "ev_bias", "arm_deg", "turntable_deg"):
            if p.get(k) is not None:
                merged[k] = p[k]
            elif k in optics and optics.get(k) is not None:
                merged[k] = optics[k]
            elif k in pose and pose.get(k) is not None:
                merged[k] = pose[k]
        merged.update(an)
        if merged.get("zoom_factor") is None and optics.get("zoom_factor") is not None:
            merged["zoom_factor"] = optics["zoom_factor"]
        flat.append(merged)
    return flat


def _is_probe_edge_clipped(analysis: Dict[str, Any]) -> bool:
    """Return True across both fallback and CV engine schemas when the object clips a frame edge."""
    if not isinstance(analysis, dict):
        return False
    if analysis.get("edge_clipped") is True:
        return True
    if bool(analysis.get("clipped_edges")):
        return True
    if analysis.get("object_found") is True and analysis.get("in_frame") is False:
        return True
    return False


def _invoke_optics(fn_name: str, candidate_kwargs: Dict[str, Any]) -> Dict[str, Any]:
    mod = _load_prescan_optics()
    fn = getattr(mod, fn_name, None)
    if not callable(fn):
        fn = getattr(_FallbackPrescanOptics, fn_name)
    raw = _to_plain_dict(_call_with_compatible_kwargs(fn, candidate_kwargs))
    if isinstance(raw, dict):
        return dict(raw)
    return {"value": raw}


# ---------------------------------------------------------------------------
# State machine helpers & WS broadcasts
# ---------------------------------------------------------------------------


_HOME_PATH_RE = re.compile(r"/(?:Users|home)/[^/\s\"']+/")
_SECRET_KEY_RE = re.compile(r"(key|token|secret|password|auth|header)", re.IGNORECASE)
_PREVIEW_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
_CLIENT_MSG_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
ACTIVE_PRESCAN_REPLY_STATUSES = frozenset(
    {
        "probing",
        "awaiting_agent",
        "awaiting_part_removal",
        "calibrating",
        "awaiting_part_replace",
    }
)


def _compact_prescan_detail(val: Any, *, max_chars: int = 800, depth: int = 0) -> Any:
    if depth > 3:
        return "…"
    try:
        if val is None or isinstance(val, (bool, int)):
            return val
        if isinstance(val, float):
            return round(val, 4) if math.isfinite(val) else str(val)
        if isinstance(val, str):
            scrubbed = _HOME_PATH_RE.sub("~/", val.replace("\x00", "")).strip()
            return scrubbed[:max_chars] + ("…" if len(scrubbed) > max_chars else "")
        if isinstance(val, (list, tuple)):
            return [_compact_prescan_detail(x, max_chars=240, depth=depth + 1) for x in val[:10]]
        if isinstance(val, dict):
            cleaned: Dict[str, Any] = {}
            for k, v in list(val.items())[:16]:
                sk = str(k)
                if sk == "_mcp_image_content" or _SECRET_KEY_RE.search(sk):
                    continue
                cleaned[sk] = _compact_prescan_detail(v, max_chars=240, depth=depth + 1)
            raw = json.dumps(cleaned, default=str)
            if len(raw) > max_chars:
                return {"preview": _HOME_PATH_RE.sub("~/", raw)[: max_chars - 1] + "…"}
            return cleaned
        return _HOME_PATH_RE.sub("~/", str(val))[:max_chars]
    except Exception:
        return ""


def append_prescan_chat_event(
    ps: Dict[str, Any],
    event: Dict[str, Any],
    *,
    max_events: int = 150,
    session_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Append or update in-place a structured `ps['chat_events']` item keyed strictly by `event['id']`."""
    if not isinstance(ps, dict) or not isinstance(event, dict):
        return {}
    ev_id = str(event.get("id") or "").strip() or f"ps_ev_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    cleaned: Dict[str, Any] = dict(event)
    cleaned["id"] = ev_id
    cleaned.setdefault("type", "assistant")
    cleaned.setdefault("ts", round(time.time(), 3))
    for tk in ("text", "args_summary", "result_summary", "label"):
        if isinstance(cleaned.get(tk), str):
            cleaned[tk] = _HOME_PATH_RE.sub("~/", cleaned[tk])

    events = ps.get("chat_events")
    if not isinstance(events, list):
        events = []
        ps["chat_events"] = events
    result_ev: Optional[Dict[str, Any]] = None
    for idx in range(len(events) - 1, -1, -1):
        existing = events[idx]
        if isinstance(existing, dict) and existing.get("id") == ev_id:
            merged = dict(existing)
            merged.update(cleaned)
            events[idx] = merged
            result_ev = merged
            break
    if result_ev is None:
        events.append(cleaned)
        if len(events) > max_events:
            del events[: len(events) - max_events]
        result_ev = cleaned

    if isinstance(session_data, dict):
        try:
            from backend import chat_stream

            mirrored = dict(result_ev)
            mirrored.setdefault("source", "prescan")
            if ps.get("run_id") and not mirrored.get("run_id"):
                mirrored["run_id"] = str(ps["run_id"])
            chat_stream.append_project_chat_event(session_data, mirrored)
        except Exception:
            pass
    return result_ev


def _mirror_prescan_events_to_session(
    session_data: Dict[str, Any],
    ps: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Mirror `ps['chat_events']` into `session_data['project_chat_events']`, returning newly bumped events."""
    if not isinstance(session_data, dict) or not isinstance(ps, dict):
        return []
    try:
        from backend import chat_stream
    except Exception:
        return []
    before_seq = int(session_data.get("project_chat_seq") or 0)
    run_id = str(ps.get("run_id") or "") or None
    for raw_ev in ps.get("chat_events") or ():
        if not isinstance(raw_ev, dict):
            continue
        ev_copy = dict(raw_ev)
        ev_copy.setdefault("source", "prescan")
        if run_id and not ev_copy.get("run_id"):
            ev_copy["run_id"] = run_id
        chat_stream.append_project_chat_event(session_data, ev_copy)
    emitted, _ = chat_stream.get_events_after(session_data, after_seq=before_seq)
    return emitted


def _probe_preview_rel(rec: Dict[str, Any]) -> Optional[str]:
    jpg_fn = rec.get("jpg_filename")
    if isinstance(jpg_fn, str) and jpg_fn.strip():
        clean_jpg = jpg_fn.strip()
        if "/" not in clean_jpg and "\\" not in clean_jpg and not clean_jpg.startswith("."):
            if Path(clean_jpg).suffix.lower() in _PREVIEW_IMAGE_EXTS:
                return f"prescan_probes/{clean_jpg}"
    saved_rel = rec.get("saved_path")
    if isinstance(saved_rel, str) and saved_rel.strip():
        clean_saved = saved_rel.strip()
        if clean_saved.startswith("prescan_probes/") and "\\" not in clean_saved and ".." not in clean_saved.split("/"):
            if Path(clean_saved).suffix.lower() in _PREVIEW_IMAGE_EXTS:
                return clean_saved
    return None


def _probe_thumbnail_url(session_id: str, preview_rel: Optional[str]) -> Optional[str]:
    if not preview_rel or not isinstance(preview_rel, str):
        return None
    clean_rel = preview_rel.strip().lstrip("/")
    parts = clean_rel.split("/")
    if (
        len(parts) < 2
        or parts[0] != "prescan_probes"
        or "\\" in clean_rel
        or "\x00" in clean_rel
        or any((not p or p in (".", "..") or p.startswith(".")) for p in parts)
    ):
        return None
    if Path(parts[-1]).suffix.lower() not in _PREVIEW_IMAGE_EXTS:
        return None
    safe_sid = urllib.parse.quote(str(session_id), safe="")
    safe_rel = urllib.parse.quote(clean_rel, safe="/")
    return f"/api/sessions/{safe_sid}/files/{safe_rel}"


def _default_prescan_setup() -> Dict[str, Any]:
    return {
        "status": "idle",
        "phase": "idle",
        "run_id": None,
        "message": "",
        "latest_activity": "",
        "live_optics": None,
        "ai_provider": None,
        "ai_model": None,
        "agent_thread_id": None,
        "agent_thread_link": None,
        "agent_rounds": 0,
        "agent_summary": "",
        "chat_events": [],
        "pending_user_messages": [],
        "probes": [],
        "focus_samples": [],
        "recommended_plan": None,
        "applied_plan": None,
        "calibration_request": None,
        "calibration_overridden": False,
        "pending_scan_payload": None,
        "error": None,
        "updated_at": None,
    }


def _normalize_prescan_setup_state(raw: Any) -> Dict[str, Any]:
    base = _default_prescan_setup()
    if not isinstance(raw, dict):
        return base
    out = {**base, **raw}
    if out.get("status") not in VALID_STATUSES:
        out["status"] = "idle"
    if not isinstance(out.get("probes"), list):
        out["probes"] = []
    if not isinstance(out.get("focus_samples"), list):
        out["focus_samples"] = []
    if not isinstance(out.get("chat_events"), list):
        out["chat_events"] = []
    if not isinstance(out.get("pending_user_messages"), list):
        out["pending_user_messages"] = []
    if not isinstance(out.get("latest_activity"), str):
        out["latest_activity"] = ""
    if not isinstance(out.get("live_optics"), dict):
        out["live_optics"] = None
    try:
        out["agent_rounds"] = max(0, int(out.get("agent_rounds") or 0))
    except (TypeError, ValueError):
        out["agent_rounds"] = 0
    if not isinstance(out.get("agent_summary"), str):
        out["agent_summary"] = ""
    out["calibration_overridden"] = bool(out.get("calibration_overridden", False))
    return out


def _normalize_plan_dict(raw: Dict[str, Any], *, strict: bool = True) -> Dict[str, Any]:
    """Validate & normalize a locked or recommended optics plan (preserving continuous zoom)."""
    if not isinstance(raw, dict):
        if strict:
            raise HTTPException(status_code=400, detail="plan must be an object")
        raw = {}

    raw_zoom = raw.get("zoom_factor", raw.get("recommended_zoom"))
    if strict:
        zoom_factor = _parse_zoom_factor(raw_zoom, "zoom_factor", default=1.0)
    else:
        try:
            zoom_factor = _clamp_zoom_continuous(float(raw_zoom if raw_zoom is not None else 1.0))
        except (TypeError, ValueError):
            zoom_factor = 1.0

    raw_fmode = raw.get("focus_mode")
    raw_fpos = raw.get("focus_position", raw.get("best_focus_position"))
    if strict:
        focus_mode, focus_position = _parse_focus_settings(raw_fmode, raw_fpos)
    else:
        try:
            focus_mode, focus_position = _parse_focus_settings(raw_fmode, raw_fpos)
        except HTTPException:
            focus_mode, focus_position = ("auto", "auto")

    raw_fbc = raw.get("focus_bracket_count", 1)
    if strict:
        fb_count = (
            _parse_strict_int(raw_fbc, "focus_bracket_count", low=FOCUS_BRACKET_MIN, high=FOCUS_BRACKET_MAX)
            if raw_fbc is not None
            else 1
        )
        fb_center = float(focus_position) if isinstance(focus_position, (int, float)) else None
        fb_positions = _parse_focus_bracket_positions(
            raw.get("focus_bracket_positions"),
            fb_count,
            center=fb_center,
        )
    else:
        try:
            fb_count = max(FOCUS_BRACKET_MIN, min(FOCUS_BRACKET_MAX, int(raw_fbc or 1)))
        except (TypeError, ValueError):
            fb_count = 1
        fb_center = float(focus_position) if isinstance(focus_position, (int, float)) else None
        try:
            fb_positions = _parse_focus_bracket_positions(
                raw.get("focus_bracket_positions"),
                fb_count,
                center=fb_center,
            )
        except HTTPException:
            fb_positions = _synthesize_focus_bracket_positions(fb_count, center=fb_center)

    raw_torch = raw.get("torch", False)
    if strict:
        torch = _parse_strict_bool(raw_torch, "torch") if raw_torch is not None else False
    else:
        torch = bool(raw_torch)

    raw_auto_torch = raw.get("auto_torch")
    if raw_auto_torch is None:
        auto_torch = not torch
    elif strict:
        auto_torch = _parse_strict_bool(raw_auto_torch, "auto_torch")
    else:
        auto_torch = bool(raw_auto_torch)

    raw_ev = raw.get("ev_bias", 0.0)
    if strict:
        ev_bias = (
            round(_parse_strict_float(raw_ev, "ev_bias", low=EV_BIAS_MIN, high=EV_BIAS_MAX), 3)
            if raw_ev is not None
            else 0.0
        )
    else:
        try:
            ev_f = float(raw_ev if raw_ev is not None else 0.0)
            ev_bias = round(max(EV_BIAS_MIN, min(EV_BIAS_MAX, ev_f)), 3) if math.isfinite(ev_f) else 0.0
        except (TypeError, ValueError):
            ev_bias = 0.0

    allowed_cp = _allowed_capture_profiles()
    raw_cp = raw.get("capture_profile")
    if raw_cp is None:
        capture_profile = "standard_rear_1x"
    else:
        if strict and not isinstance(raw_cp, str):
            raise HTTPException(status_code=400, detail="capture_profile must be a string")
        cp_norm = str(raw_cp).strip().lower()
        if cp_norm not in allowed_cp:
            if strict:
                raise HTTPException(
                    status_code=400,
                    detail=f"capture_profile must be one of: {', '.join(sorted(allowed_cp))}",
                )
            cp_norm = "standard_rear_1x"
        capture_profile = cp_norm

    raw_cal_ov = raw.get("calibration_overridden", False)
    if strict:
        cal_overridden = (
            _parse_strict_bool(raw_cal_ov, "calibration_overridden")
            if raw_cal_ov is not None
            else False
        )
    else:
        cal_overridden = bool(raw_cal_ov)

    raw_notes = raw.get("notes", "")
    if strict and raw_notes is not None and not isinstance(raw_notes, str):
        raise HTTPException(status_code=400, detail="notes must be a string")
    notes = _strip_ctrl_chars(raw_notes or "", max_len=500)

    out: Dict[str, Any] = {
        "zoom_factor": zoom_factor,
        "focus_mode": focus_mode,
        "focus_position": focus_position,
        "focus_bracket_count": fb_count,
        "focus_bracket_positions": fb_positions,
        "torch": torch,
        "auto_torch": auto_torch,
        "ev_bias": ev_bias,
        "capture_profile": capture_profile,
        "calibration_overridden": cal_overridden,
        "notes": notes,
    }
    if "needs_part_removal_calibration" in raw or "calibration_needed" in raw:
        cal_flag = bool(raw.get("needs_part_removal_calibration", raw.get("calibration_needed")))
        out["calibration_needed"] = cal_flag
        out["needs_part_removal_calibration"] = cal_flag
    if isinstance(raw.get("calibration_reason"), str):
        out["calibration_reason"] = _strip_ctrl_chars(raw["calibration_reason"], max_len=400)
    return out


async def _broadcast_prescan_setup(
    session_id: str,
    prescan_state: Dict[str, Any],
    *,
    session_data: Optional[Dict[str, Any]] = None,
) -> None:
    hub = _require_ctx("get_hub")()
    load_session = _CTX.get("load_session")
    save_session = _CTX.get("save_session")
    mirrored_events: List[Dict[str, Any]] = []
    latest_seq = 0
    try:
        from backend import chat_stream

        if callable(load_session) and callable(save_session):
            async with hub.session_lock(session_id):
                s_live = load_session(session_id)
                mirrored_events = _mirror_prescan_events_to_session(s_live, prescan_state)
                latest_seq = int(s_live.get("project_chat_seq") or 0)
                if mirrored_events:
                    save_session(session_id, s_live)
                if session_data is not None and mirrored_events:
                    session_data["project_chat_events"] = s_live.get("project_chat_events")
                    session_data["project_chat_seq"] = latest_seq
        for ev in mirrored_events:
            await chat_stream.broadcast_project_chat_event(session_id, ev, latest_seq)
    except Exception:
        logger.debug("Pre-scan blackboard mirror skipped for session=%s", session_id, exc_info=True)

    clients = getattr(hub, "clients", None)
    targets = set(clients.keys()) if isinstance(clients, dict) else set()
    targets.add(session_id)
    msg = {
        "type": "prescan_setup_updated",
        "session_id": session_id,
        "prescan_setup": dict(prescan_state),
    }
    for sid in targets:
        try:
            await hub.broadcast(sid, msg)
            if session_data is not None and sid == session_id:
                await hub.broadcast(sid, {"type": "session_updated", "session": session_data})
        except Exception as exc:
            logger.debug("Pre-scan setup WS broadcast skipped for session=%s: %s", sid, exc)


# ---------------------------------------------------------------------------
# Hardware interlocks, optics control & E-stop waits
# ---------------------------------------------------------------------------


def _check_hardware_interlocks(
    hub: Any,
    *,
    manual_arm: bool = False,
    allow_own_prescan_session: Optional[str] = None,
) -> None:
    """Verify connected rig, homed arm (unless manual_arm), and no active scan/cal/AV/E-stop."""
    if not getattr(hub.rig, "connected", False):
        raise HTTPException(status_code=400, detail="ESP32 rig is not connected.")
    if not manual_arm and getattr(hub.rig, "arm_homed", False) is not True:
        raise HTTPException(
            status_code=409,
            detail="Rig elevation arm is not homed. Home the rig before AI pre-scan setup.",
        )
    active_scan = hub.active_autoscan_session() if callable(getattr(hub, "active_autoscan_session", None)) else None
    if active_scan is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Auto-Scan is currently active for session '{active_scan}'.",
        )
    cal_state = getattr(hub, "calibration_state", None)
    if isinstance(cal_state, dict) and cal_state.get("active"):
        raise HTTPException(status_code=409, detail="Rig calibration is currently active.")
    if getattr(hub.rig, "_stop_requested", False):
        raise HTTPException(
            status_code=409,
            detail="Rig emergency stop is active; clear emergency stop before probing.",
        )
    try:
        from backend import active_vision_routes

        av_busy = active_vision_routes.get_busy_session()
        if av_busy is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Active-vision capture is currently running for session '{av_busy}'.",
            )
    except HTTPException:
        raise
    except Exception:
        pass

    active_prescan = get_active_prescan_session(hub)
    if active_prescan is not None and active_prescan != allow_own_prescan_session:
        raise HTTPException(
            status_code=409,
            detail=f"AI pre-scan setup is already running for session '{active_prescan}'.",
        )


async def _apply_prescan_optics(
    session_id: str,
    *,
    zoom_factor: float,
    focus_mode: str,
    focus_position: Union[str, float],
    torch: bool,
    ev_bias: float,
    source: str = "ai_prescan",
) -> None:
    hub = _require_ctx("get_hub")()
    exact_zoom = _clamp_zoom_continuous(float(zoom_factor))
    eff_focus = "auto" if focus_mode == "auto" else focus_position
    eff_ev = round(float(ev_bias), 3)
    await hub.broadcast(session_id, {"type": "set_zoom", "zoom": exact_zoom}, roles={"single"})
    await hub.broadcast(
        session_id,
        {"type": "set_focus", "focus_position": eff_focus},
        roles={"single"},
    )
    await hub.broadcast(session_id, {"type": "set_torch", "enabled": bool(torch)}, roles={"single"})
    await hub.broadcast(
        session_id,
        {"type": "set_exposure_bias", "ev_bias": eff_ev},
        roles={"single"},
    )
    try:
        await hub.broadcast(
            session_id,
            {
                "type": "camera_optics_updated",
                "session_id": session_id,
                "zoom_factor": exact_zoom,
                "focus_mode": focus_mode,
                "focus_position": eff_focus,
                "torch_enabled": bool(torch),
                "ev_bias": eff_ev,
                "source": source,
            },
            roles={"studio"},
        )
    except Exception as exc:
        logger.debug("Pre-scan studio optics broadcast skipped for session=%s: %s", session_id, exc)


async def _reset_prescan_optics(session_id: str) -> None:
    """Best-effort reset phone optics (`zoom=1.0`, `torch=False`, `focus='auto'`, `ev_bias=0.0`)."""
    hub = _require_ctx("get_hub")()
    resets = (
        {"type": "set_torch", "enabled": False},
        {"type": "set_zoom", "zoom": 1.0},
        {"type": "set_focus", "focus_position": "auto"},
        {"type": "set_exposure_bias", "ev_bias": 0.0},
    )
    for msg in resets:
        try:
            await hub.broadcast(session_id, msg, roles={"single"})
        except Exception as exc:
            logger.warning(
                "Pre-scan optics reset failed for session=%s cmd=%s: %s",
                session_id,
                msg["type"],
                exc,
            )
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
                "source": "ai_prescan_reset",
            },
            roles={"studio"},
        )
    except Exception as exc:
        logger.debug("Pre-scan studio optics reset broadcast skipped for session=%s: %s", session_id, exc)


async def _sleep_with_estop(hub: Any, duration_s: float) -> None:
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
    deadline = time.monotonic() + timeout_s
    while not event.is_set():
        if getattr(hub.rig, "_stop_requested", False):
            raise HTTPException(status_code=409, detail="Rig emergency stop requested while waiting for probe upload.")
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            raise HTTPException(
                status_code=504,
                detail=f"Timed out waiting for pre-scan probe upload for pair_id={pair_id}.",
            )
        try:
            await asyncio.wait_for(event.wait(), timeout=min(0.05, rem))
        except asyncio.TimeoutError:
            continue


# ---------------------------------------------------------------------------
# Probe upload interception (NEVER pollutes session["frames"])
# ---------------------------------------------------------------------------


async def handle_prescan_probe_upload(
    *,
    session_id: str,
    pair_id: str,
    file: Any,
    depth_file: Any = None,
    depth_meta: Optional[str] = None,
    camera_meta: Optional[str] = None,
    device_name: str = "iPhone",
    capture_skew_ms: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """Intercept an active pre-scan probe upload and save ONLY under `scans/{sid}/prescan_probes/`.

    Returns the saved probe record if `(session_id, pair_id)` matches an active
    waiter; returns `None` otherwise so normal `_ingest_frame` runs.
    """
    hub = _require_ctx("get_hub")()
    waiters = _get_probe_waiters(hub)
    if not pair_id:
        return None
    waiter = waiters.get((session_id, pair_id))
    if waiter is None:
        return None

    sdir = Path(_require_ctx("session_dir")(session_id))
    probes_dir = _resolve_prescan_probes_dir(sdir, create=True)
    ext = _validate_image_ext(getattr(file, "filename", None))
    stem = f"{pair_id}_{uuid.uuid4().hex[:6]}"
    filename = f"{stem}{ext}"
    target_path = _reject_symlink_chain(probes_dir / filename, probes_dir, "prescan probe image")

    raw_bytes = await read_upload_limited(file)
    tmp_path = _reject_symlink_chain(
        probes_dir / f".{filename}.{uuid.uuid4().hex[:6]}.tmp",
        probes_dir,
        "prescan probe temp image",
    )
    await asyncio.to_thread(tmp_path.write_bytes, raw_bytes)
    await asyncio.to_thread(os.replace, tmp_path, target_path)
    del raw_bytes

    jpg_filename: Optional[str] = None
    readable_path: Path = target_path
    if ext in (".jpg", ".jpeg"):
        jpg_filename = filename
    elif ext in (".heic", ".heif"):
        converted = await asyncio.to_thread(_convert_heif_to_sibling_jpg, target_path, probes_dir, stem)
        if converted is not None:
            jpg_filename = converted.name
            readable_path = converted

    has_native_depth = False
    if depth_file is not None and depth_meta:
        depth_bytes = await read_upload_limited(depth_file)
        depth_bin = _reject_symlink_chain(probes_dir / f"{stem}_depth.bin", probes_dir, "prescan probe depth bin")
        depth_json = _reject_symlink_chain(probes_dir / f"{stem}_depth.json", probes_dir, "prescan probe depth json")
        await asyncio.to_thread(depth_bin.write_bytes, depth_bytes)
        await asyncio.to_thread(_atomic_write_text_safe, depth_json, probes_dir, depth_meta, "prescan probe depth json")
        has_native_depth = True

    parsed_cam_meta: Dict[str, Any] = {}
    if isinstance(camera_meta, str) and camera_meta.strip():
        try:
            raw_cm = json.loads(camera_meta)
            if isinstance(raw_cm, dict):
                for ck in ("zoom_factor", "lens", "focus_lens_position", "resolution"):
                    if ck in raw_cm and raw_cm[ck] is not None:
                        parsed_cam_meta[ck] = raw_cm[ck]
        except ValueError:
            pass

    meta_filename = f"{stem}_meta.json"
    record: Dict[str, Any] = {
        "id": f"psp_{uuid.uuid4().hex[:8]}",
        "purpose": str(waiter.get("purpose") or "prescan_probe"),
        "filename": filename,
        "saved_path": f"prescan_probes/{filename}",
        "readable_path": str(readable_path),
        "jpg_filename": jpg_filename,
        "meta_path": f"prescan_probes/{meta_filename}",
        "pair_id": pair_id,
        "device_name": device_name,
        "capture_skew_ms": round(float(capture_skew_ms), 2),
        "has_native_depth": has_native_depth,
        "camera_meta": parsed_cam_meta,
        "pose": dict(waiter.get("pose") or {}),
        "optics": dict(waiter.get("optics") or {}),
        "uploaded_at": _now_iso(),
    }

    await asyncio.to_thread(
        _atomic_write_text_safe,
        probes_dir / meta_filename,
        probes_dir,
        json.dumps(record, indent=2),
        "prescan probe metadata",
    )

    waiter["received"].append(record)
    waiter["event"].set()
    return record


# ---------------------------------------------------------------------------
# Core probe capture executor
# ---------------------------------------------------------------------------


async def _capture_and_analyze_probe(
    session_id: str,
    *,
    turntable_deg: Optional[float] = None,
    arm_deg: Optional[float] = None,
    zoom_factor: float = 1.0,
    focus_mode: str = "auto",
    focus_position: Union[str, float] = "auto",
    torch: bool = False,
    ev_bias: float = 0.0,
    keep_optics: bool = False,
    settle_ms: int = DEFAULT_SETTLE_MS,
    upload_timeout_s: float = DEFAULT_UPLOAD_TIMEOUT_S,
    purpose: str = "framing",
    manual_arm: bool = False,
    record_focus_sample: bool = False,
    include_cv_metrics: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """Capture 1 probe into `prescan_probes/`, optionally compute CV metrics, and persist metadata."""
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    session_dir = _require_ctx("session_dir")
    now_ms = _require_ctx("now_ms")

    exact_zoom = _clamp_zoom_continuous(float(zoom_factor))
    sdir = Path(session_dir(session_id))
    _resolve_prescan_probes_dir(sdir, create=True)

    optics_dict = {
        "zoom_factor": exact_zoom,
        "focus_mode": focus_mode,
        "focus_position": focus_position,
        "torch": bool(torch),
        "ev_bias": round(float(ev_bias), 3),
    }

    pair_id = f"prescan_{uuid.uuid4().hex[:8]}"
    probe_ev_id = f"ps_probe:{pair_id}"
    t_probe_start = time.monotonic()
    arg_parts: List[str] = []
    if arm_deg is not None and not manual_arm:
        arg_parts.append(f"arm {_clamp_arm_deg(float(arm_deg)):.0f}°")
    if turntable_deg is not None:
        arg_parts.append(f"pan {float(turntable_deg):.0f}°")
    arg_parts.append(f"{exact_zoom:.2f}×")
    arg_parts.append(f"focus={focus_mode}" if focus_mode == "auto" else f"focus={float(focus_position):.2f}")
    if torch:
        arg_parts.append("torch")
    if abs(float(ev_bias)) >= 0.05:
        arg_parts.append(f"EV {float(ev_bias):+.1f}")
    probe_args_summary = " · ".join(arg_parts)
    probe_args_detail = _compact_prescan_detail(
        {
            "arm_deg": arm_deg,
            "turntable_deg": turntable_deg,
            "zoom_factor": exact_zoom,
            "focus_mode": focus_mode,
            "focus_position": focus_position,
            "torch": bool(torch),
            "ev_bias": round(float(ev_bias), 3),
            "purpose": purpose,
        }
    )

    async with hub.session_lock(session_id):
        d_start = load_session(session_id)
        ps_start = _normalize_prescan_setup_state(d_start.get("prescan_setup"))
        ps_start["live_optics"] = dict(optics_dict)
        ps_start["latest_activity"] = f"Probing {probe_args_summary}…"
        append_prescan_chat_event(
            ps_start,
            {
                "id": probe_ev_id,
                "type": "mcp_call",
                "server": "OrbitScan MCP",
                "tool": "probe_prescan_view",
                "status": "running",
                "ok": None,
                "args_summary": probe_args_summary,
                "args_detail": probe_args_detail,
            },
        )
        ps_start["updated_at"] = _now_iso()
        d_start["prescan_setup"] = ps_start
        save_session(session_id, d_start)
    await _broadcast_prescan_setup(session_id, ps_start)

    error_or_estop = False
    lease_mgr = getattr(hub, "hardware_lease", None)
    lease_acquired = False
    try:
        if lease_mgr is not None:
            await lease_mgr.acquire("prescan", session_id=session_id, label="AI Pre-Scan Setup")
            lease_acquired = True
        if getattr(hub.rig, "_stop_requested", False):
            error_or_estop = True
            raise HTTPException(status_code=409, detail="Rig emergency stop requested.")

        if turntable_deg is not None or (arm_deg is not None and not manual_arm):
            move_kwargs: Dict[str, Any] = {}
            if turntable_deg is not None:
                cur_tt = float(getattr(hub.rig, "turntable_deg", 0.0))
                move_kwargs["turntable_deg"] = _shortest_turntable_target_deg(cur_tt, float(turntable_deg))
            if arm_deg is not None and not manual_arm:
                move_kwargs["arm_deg"] = _clamp_arm_deg(float(arm_deg))
            if move_kwargs:
                try:
                    await hub.rig.move(**move_kwargs)
                except RigNotHomedError as exc:
                    error_or_estop = True
                    raise HTTPException(status_code=409, detail=str(exc)) from exc

        if getattr(hub.rig, "_stop_requested", False):
            error_or_estop = True
            raise HTTPException(status_code=409, detail="Rig emergency stop requested after rig move.")

        actual_pose = {
            "turntable_deg": round(float(getattr(hub.rig, "turntable_deg", 0.0)), 2),
            "arm_deg": round(float(getattr(hub.rig, "arm_deg", 0.0)), 2),
        }

        await _apply_prescan_optics(
            session_id,
            zoom_factor=exact_zoom,
            focus_mode=focus_mode,
            focus_position=focus_position,
            torch=torch,
            ev_bias=ev_bias,
            source="ai_prescan_probe",
        )

        await _sleep_with_estop(hub, settle_ms / 1000.0)

        if getattr(hub.rig, "_stop_requested", False):
            error_or_estop = True
            raise HTTPException(status_code=409, detail="Rig emergency stop requested before shutter.")

        upload_ev = asyncio.Event()
        received: List[Dict[str, Any]] = []
        waiters = _get_probe_waiters(hub)
        waiters[(session_id, pair_id)] = {
            "event": upload_ev,
            "received": received,
            "pose": actual_pose,
            "optics": optics_dict,
            "purpose": purpose,
        }

        try:
            fire_now = now_ms()
            await hub.broadcast(
                session_id,
                {
                    "type": "fire_shutter",
                    "pair_id": pair_id,
                    "capture_mode": "single",
                    "purpose": "prescan_probe",
                    "zoom_factor": exact_zoom,
                    "fire_at_server_ms": fire_now + 25.0,
                    "server_now_ms": fire_now,
                },
                roles={"single", "studio"},
            )
            await _wait_for_upload_with_estop(hub, upload_ev, upload_timeout_s, pair_id)
        finally:
            waiters.pop((session_id, pair_id), None)

        if not received:
            error_or_estop = True
            raise HTTPException(status_code=500, detail=f"Probe upload finished without record for pair_id={pair_id}.")

        rec = received[0]
        readable_path = Path(str(rec.get("readable_path") or (sdir / str(rec.get("saved_path") or ""))))
        session_snap = load_session(session_id)
        mat_preset = str(session_snap.get("mat_preset") or "standard")
        rig_cal = _resolve_rig_calibration(session_snap)

        if include_cv_metrics:
            image_rgb = await asyncio.to_thread(_load_probe_rgb, readable_path)
            probe_kwargs: Dict[str, Any] = {
                "image_path": str(readable_path),
                "probe_path": str(readable_path),
                "path": str(readable_path),
                "zoom_factor": exact_zoom,
                "arm_deg": actual_pose.get("arm_deg"),
                "turntable_deg": actual_pose.get("turntable_deg"),
                "torch": bool(torch),
                "focus_mode": focus_mode,
                "focus_position": focus_position,
                "ev_bias": round(float(ev_bias), 3),
                "pose": actual_pose,
                "mat_preset": mat_preset,
                "rig_calibration": rig_cal,
                "session_data": session_snap,
            }
            if image_rgb is not None:
                probe_kwargs["image_rgb"] = image_rgb
            analysis = await asyncio.to_thread(
                _invoke_optics,
                "analyze_prescan_probe",
                probe_kwargs,
            )
            analysis["zoom_factor"] = exact_zoom
        else:
            analysis = {"zoom_factor": exact_zoom, "cv_metrics_skipped": True}

        cam_meta = rec.get("camera_meta") if isinstance(rec.get("camera_meta"), dict) else {}
        actual_cam_zoom: Optional[float] = None
        actual_lens: Optional[str] = None
        raw_az = cam_meta.get("zoom_factor")
        if isinstance(raw_az, (int, float)) and not isinstance(raw_az, bool) and math.isfinite(float(raw_az)):
            actual_cam_zoom = round(float(raw_az), 2)
        if isinstance(cam_meta.get("lens"), str) and cam_meta["lens"].strip():
            actual_lens = cam_meta["lens"].strip()[:40]
        if actual_cam_zoom is None or actual_lens is None:
            devices = hub.connected_devices(session_id) if callable(getattr(hub, "connected_devices", None)) else []
            if devices and isinstance(devices[0], dict):
                if actual_cam_zoom is None:
                    dz = devices[0].get("zoom_factor")
                    if isinstance(dz, (int, float)) and not isinstance(dz, bool) and math.isfinite(float(dz)):
                        actual_cam_zoom = round(float(dz), 2)
                if actual_lens is None and isinstance(devices[0].get("lens"), str) and devices[0]["lens"].strip():
                    actual_lens = devices[0]["lens"].strip()[:40]

        probe_optics = dict(optics_dict)
        if actual_cam_zoom is not None:
            probe_optics["actual_camera_zoom"] = actual_cam_zoom
        if actual_lens is not None:
            probe_optics["actual_lens"] = actual_lens

        zoom_mismatch_warning: Optional[str] = None
        if actual_cam_zoom is not None and abs(actual_cam_zoom - exact_zoom) > 0.08:
            probe_optics["zoom_mismatch"] = True
            lens_note = f" ({actual_lens})" if actual_lens else ""
            hint_note = (
                " Try requesting the exact 0.50 ultra-wide stop (`zoom_factor: 0.5`) to switch lenses."
                if exact_zoom < 1.0
                else ""
            )
            zoom_mismatch_warning = (
                f"Requested zoom {exact_zoom:.2f}×, but phone captured at {actual_cam_zoom:.2f}×{lens_note}."
                f"{hint_note}"
            )

        preview_rel = _probe_preview_rel(rec)
        thumb_url = _probe_thumbnail_url(session_id, preview_rel)
        probe_entry: Dict[str, Any] = {
            "id": rec["id"],
            "pair_id": pair_id,
            "purpose": purpose,
            "filename": rec["filename"],
            "saved_path": rec["saved_path"],
            "preview_path": preview_rel,
            "thumbnail_url": thumb_url,
            "image_path": f"scans/{session_id}/{preview_rel or rec['saved_path']}",
            "meta_path": rec.get("meta_path"),
            "pose": actual_pose,
            "optics": probe_optics,
            "camera_meta": cam_meta,
            "analysis": analysis,
            "captured_at": rec.get("uploaded_at") or _now_iso(),
        }
        if zoom_mismatch_warning:
            probe_entry["zoom_mismatch_warning"] = zoom_mismatch_warning

        res_bits: List[str] = []
        if actual_cam_zoom is not None:
            lens_suf = f" {actual_lens}" if actual_lens else ""
            res_bits.append(f"{actual_cam_zoom:.2f}×{lens_suf}")
        else:
            res_bits.append(f"{exact_zoom:.2f}×")
        fill_pct = analysis.get("part_fill_pct")
        if isinstance(fill_pct, (int, float)) and not isinstance(fill_pct, bool):
            res_bits.append(f"fill {fill_pct:.0f}%")
        elif isinstance(analysis.get("fill_ratio"), (int, float)) and not isinstance(analysis.get("fill_ratio"), bool):
            res_bits.append(f"fill {float(analysis['fill_ratio']) * 100.0:.0f}%")
        aruco_cnt = analysis.get("aruco_markers_visible", analysis.get("detected_markers"))
        if isinstance(aruco_cnt, int) and not isinstance(aruco_cnt, bool):
            res_bits.append(f"{aruco_cnt} ArUco")
        if zoom_mismatch_warning:
            res_bits.append(f"⚠ {zoom_mismatch_warning}")
        probe_dur_ms = int(max(0.0, (time.monotonic() - t_probe_start) * 1000))
        probe_res_summary = " · ".join(res_bits)

        async with hub.session_lock(session_id):
            data = load_session(session_id)
            ps = _normalize_prescan_setup_state(data.get("prescan_setup"))
            probes_list = list(ps.get("probes") or [])
            probes_list.append(probe_entry)
            ps["probes"] = probes_list[-48:]
            if record_focus_sample and isinstance(focus_position, (int, float)):
                fs_list = list(ps.get("focus_samples") or [])
                fs_list.append(
                    {
                        "probe_id": probe_entry["id"],
                        "focus_position": round(float(focus_position), 4),
                        "sharpness": analysis.get("sharpness"),
                        "zoom_factor": exact_zoom,
                        "analysis": analysis,
                    }
                )
                ps["focus_samples"] = fs_list[-24:]
            ps["live_optics"] = dict(probe_optics)
            ps["latest_activity"] = f"Probed {probe_res_summary}"[:220]
            append_prescan_chat_event(
                ps,
                {
                    "id": probe_ev_id,
                    "type": "mcp_call",
                    "server": "OrbitScan MCP",
                    "tool": "probe_prescan_view",
                    "status": "ok",
                    "ok": True,
                    "duration_ms": probe_dur_ms,
                    "args_summary": probe_args_summary,
                    "args_detail": probe_args_detail,
                    "result_summary": probe_res_summary,
                    "result_detail": _compact_prescan_detail({"optics": probe_optics, "pose": actual_pose, "analysis": analysis}),
                    "thumbnail_url": thumb_url,
                },
            )
            ps["updated_at"] = _now_iso()
            data["prescan_setup"] = ps
            save_session(session_id, data)

        await _broadcast_prescan_setup(session_id, ps)
        return probe_entry, analysis, ps
    except Exception as exc:
        error_or_estop = True
        probe_dur_ms = int(max(0.0, (time.monotonic() - t_probe_start) * 1000))
        err_detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        try:
            async with hub.session_lock(session_id):
                d_err = load_session(session_id)
                ps_err = _normalize_prescan_setup_state(d_err.get("prescan_setup"))
                ps_err["live_optics"] = None
                ps_err["latest_activity"] = ""
                append_prescan_chat_event(
                    ps_err,
                    {
                        "id": probe_ev_id,
                        "type": "mcp_call",
                        "server": "OrbitScan MCP",
                        "tool": "probe_prescan_view",
                        "status": "error",
                        "ok": False,
                        "duration_ms": probe_dur_ms,
                        "args_summary": probe_args_summary,
                        "result_summary": f"Error: {_strip_ctrl_chars(err_detail, max_len=160)}",
                    },
                )
                ps_err["updated_at"] = _now_iso()
                d_err["prescan_setup"] = ps_err
                save_session(session_id, d_err)
            await _broadcast_prescan_setup(session_id, ps_err)
        except Exception:
            pass
        raise
    finally:
        if error_or_estop or not keep_optics or getattr(hub.rig, "_stop_requested", False):
            await _reset_prescan_optics(session_id)
        if lease_acquired and lease_mgr is not None:
            try:
                await asyncio.shield(lease_mgr.release("prescan", session_id=session_id))
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Internal calibration request & plan lock helpers
# ---------------------------------------------------------------------------


async def _transition_to_awaiting_part_removal(
    session_id: str,
    *,
    reason: str,
    allow_override: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    _require_ctx("session_dir")(session_id)

    clean_reason = _strip_ctrl_chars(reason, max_len=500) or DEFAULT_CALIBRATION_REASON
    cal_req: Dict[str, Any] = {
        "id": f"pcal_{uuid.uuid4().hex[:8]}",
        "reason": clean_reason,
        "allow_override": bool(allow_override),
        "requested_at": _now_iso(),
        "acknowledged_at": None,
        "action": None,
        "user_note": "",
    }

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        part_name = _strip_ctrl_chars(data.get("name") or session_id, max_len=100) or session_id
        ps = _normalize_prescan_setup_state(data.get("prescan_setup"))
        ps["status"] = "awaiting_part_removal"
        ps["phase"] = "awaiting_part_removal"
        ps["message"] = clean_reason
        ps["latest_activity"] = "Waiting for calibration decision…"
        ps["calibration_request"] = cal_req
        append_prescan_chat_event(
            ps,
            {
                "id": f"ps_cal_req:{cal_req['id']}",
                "type": "mcp_call",
                "server": "OrbitScan MCP",
                "tool": "request_part_removal_calibration",
                "status": "ok",
                "ok": True,
                "args_summary": clean_reason[:80],
                "result_summary": "Calibration requested",
            },
        )
        cal_actions: List[Dict[str, str]] = [
            {"id": "prescan_part_removed", "label": "Part Removed — Calibrate", "cls": "emerald"}
        ]
        if allow_override:
            cal_actions.append({"id": "prescan_override_skip", "label": "Skip & Keep Part (Override)", "cls": "amber"})
        cal_actions.append({"id": "prescan_cancel", "label": "Cancel", "cls": "ghost"})
        append_prescan_chat_event(
            ps,
            {
                "id": f"ps_cal_msg:{cal_req['id']}",
                "type": "assistant",
                "sender": "Pre-Scan Agent",
                "tone": "warn",
                "text": clean_reason,
                "actions": cal_actions,
            },
        )
        try:
            from backend import chat_stream

            gate_id = f"prescan_cal:{cal_req['id']}"
            chat_stream.append_project_chat_event(
                data,
                {
                    "id": f"gate:{gate_id}",
                    "source": "prescan",
                    "run_id": str(ps.get("run_id") or "") or None,
                    "sender": "Pre-Scan Agent",
                    "type": "gate",
                    "stage": "awaiting_part_removal",
                    "status": "pending",
                    "text": clean_reason,
                    "tone": "warn",
                    "gate": {
                        "gate_id": gate_id,
                        "gate_kind": "prescan_calibration",
                        "status": "pending",
                        "blocking": True,
                        "title": "Scale Calibration Needed",
                        "detail": clean_reason,
                        "inspect_target": None,
                        "actions": cal_actions,
                        "meta": {"cal_request_id": cal_req["id"], "allow_override": bool(allow_override)},
                    },
                },
            )
        except Exception:
            pass
        ps["updated_at"] = _now_iso()
        data["prescan_setup"] = ps
        save_session(session_id, data)

    notif_res: Dict[str, Any] = {"ok": False, "skipped": "unavailable"}
    try:
        notif_res = await notifier.notify_event(
            "prescan_calibration_requested",
            session_id,
            title=f"Scale Calibration Needed: {part_name}",
            body=clean_reason[:360],
            dedupe_key=f"{session_id}:prescan_cal:{cal_req['id']}",
        )
    except Exception as exc:
        logger.warning("prescan_calibration_requested notification failed for session=%s: %s", session_id, exc)
        notif_res = {"ok": False, "error": str(exc)[:160]}

    await _broadcast_prescan_setup(session_id, ps, session_data=data)
    return cal_req, ps, notif_res


async def _lock_plan_and_maybe_launch(
    session_id: str,
    plan: Dict[str, Any],
    *,
    start_queued_scan: bool = False,
    ack_action: Optional[str] = None,
    user_note: str = "",
) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[Dict[str, Any]]]:
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")

    pending_payload: Optional[Dict[str, Any]] = None
    scale_ref_carry: Optional[Dict[str, Any]] = None
    scale_val_carry: Optional[float] = None

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        ps = _normalize_prescan_setup_state(data.get("prescan_setup"))
        if isinstance(ps.get("pending_scan_payload"), dict) and start_queued_scan:
            pending_payload = dict(ps["pending_scan_payload"])
            ps["pending_scan_payload"] = None

        ap = dict(data.get("auto_pipeline") or {})
        ap["prescan_optics_plan"] = dict(plan)
        data["auto_pipeline"] = ap

        ps["applied_plan"] = dict(plan)
        ps["calibration_overridden"] = bool(plan.get("calibration_overridden", False))
        if ack_action and isinstance(ps.get("calibration_request"), dict):
            cal_req = dict(ps["calibration_request"])
            cal_req["action"] = ack_action
            cal_req["acknowledged_at"] = _now_iso()
            cal_req["user_note"] = user_note
            ps["calibration_request"] = cal_req

        ps["status"] = "completed" if pending_payload is not None else "ready"
        ps["phase"] = ps["status"]
        ps["live_optics"] = dict(plan)
        ps["latest_activity"] = ""
        ps["message"] = (
            f"Locked optics ({plan['zoom_factor']:.2f}×) — starting Auto-Scan."
            if pending_payload is not None
            else f"Locked optics ({plan['zoom_factor']:.2f}×) ready for Auto-Scan."
        )
        ps["agent_summary"] = ps["message"]
        optics_bits = [
            f"{plan['zoom_factor']:.2f}×",
            f"focus={plan['focus_mode']}" if plan["focus_mode"] == "auto" else f"focus={float(plan['focus_position']):.2f}",
            "torch ON" if plan.get("torch") else ("auto-torch" if plan.get("auto_torch") else "torch OFF"),
        ]
        if abs(float(plan.get("ev_bias") or 0.0)) >= 0.05:
            optics_bits.append(f"EV {float(plan['ev_bias']):+.1f}")
        apply_summary = " · ".join(optics_bits) + (" · starting scan" if pending_payload is not None else " · applied to camera")
        apply_ts_ms = int(time.time() * 1000)
        run_tag = str(ps.get("run_id") or "manual")
        append_prescan_chat_event(
            ps,
            {
                "id": f"ps_apply:{run_tag}:{apply_ts_ms}",
                "type": "mcp_call",
                "server": "OrbitScan MCP",
                "tool": "apply_prescan_optics",
                "status": "ok",
                "ok": True,
                "args_summary": " · ".join(optics_bits),
                "args_detail": _compact_prescan_detail(plan),
                "result_summary": apply_summary,
            },
        )
        msg_lines = [ps["message"], f"**Applied:** {apply_summary}"]
        if plan.get("notes"):
            msg_lines.append(str(plan["notes"]))
        append_prescan_chat_event(
            ps,
            {
                "id": f"ps_apply_msg:{run_tag}:{apply_ts_ms}",
                "type": "assistant",
                "sender": "Pre-Scan Agent",
                "tone": "ok",
                "text": "\n\n".join(msg_lines),
            },
        )
        ps["error"] = None
        ps["updated_at"] = _now_iso()
        data["prescan_setup"] = ps

        if isinstance(data.get("prescan_scale_reference"), dict):
            scale_ref_carry = dict(data["prescan_scale_reference"])
        if data.get("calibration_scale_mm_per_unit") is not None:
            scale_val_carry = data.get("calibration_scale_mm_per_unit")
        save_session(session_id, data)

    # Always push locked optics straight to the live phone & Studio UI even when no scan is queued.
    try:
        await _apply_prescan_optics(
            session_id,
            zoom_factor=plan["zoom_factor"],
            focus_mode=plan["focus_mode"],
            focus_position=plan["focus_position"],
            torch=bool(plan.get("torch", False)),
            ev_bias=float(plan.get("ev_bias", 0.0)),
            source="ai_prescan_locked",
        )
    except Exception as exc:
        logger.warning("Failed to push locked pre-scan optics to phone for %s: %s", session_id, exc)

    await _broadcast_prescan_setup(session_id, ps, session_data=data)

    scan_result: Optional[Dict[str, Any]] = None
    if pending_payload is not None:
        starter = _CTX.get("start_auto_scan")
        if callable(starter):
            launch_payload = dict(pending_payload)
            launch_payload["skip_prescan_setup"] = True
            if scale_ref_carry is not None and "prescan_scale_reference" not in launch_payload:
                launch_payload["prescan_scale_reference"] = scale_ref_carry
            if scale_val_carry is not None and "calibration_scale_mm_per_unit" not in launch_payload:
                launch_payload["calibration_scale_mm_per_unit"] = scale_val_carry
            scan_result = await starter(session_id, launch_payload)
    return plan, ps, scan_result


# ---------------------------------------------------------------------------
# AI-driven pre-scan launch & cancellation (delegates to backend.prescan_agent)
# ---------------------------------------------------------------------------


async def start_prescan_setup_then_scan(
    session_id: str,
    scan_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Start the configured real AI agent for pre-scan setup, then launch Auto-Scan.

    Fail-closed with zero silent deterministic fallback:
    - Harnesses (`t3_code`, `claude_code`, `opencode`) require local agent execution consent.
    - Cloud providers requiring an API key fail with HTTP 400 when no key is configured.
    - `external_agent` writes `mcp.json` + `prescan_prompt.md` and pauses in `awaiting_agent`.
    """
    from backend import prescan_agent
    from backend.cad_adapters import is_cad_code_exec_enabled

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    sdir = Path(_require_ctx("session_dir")(session_id))
    scans_dir = Path(_require_ctx("get_scans_dir")())

    payload_copy = dict(scan_payload or {})
    manual_arm = bool(payload_copy.get("manual_arm", False))
    _check_hardware_interlocks(hub, manual_arm=manual_arm)

    session_snap = load_session(session_id)
    ai_cfg = prescan_agent.resolve_prescan_ai_config(session_snap, scans_dir=scans_dir)
    provider_id = str(ai_cfg["provider_id"])
    model = str(ai_cfg["model"])
    kind = str(ai_cfg["kind"])

    run_id = f"ps_{uuid.uuid4().hex[:8]}"

    async def _fail_closed(detail: str, status_code: int) -> None:
        async with hub.session_lock(session_id):
            d_fail = load_session(session_id)
            ps_fail = _default_prescan_setup()
            ps_fail["run_id"] = run_id
            ps_fail["status"] = "failed"
            ps_fail["phase"] = "failed"
            ps_fail["ai_provider"] = provider_id
            ps_fail["ai_model"] = model
            ps_fail["error"] = detail
            ps_fail["message"] = detail
            append_prescan_chat_event(
                ps_fail,
                {
                    "id": f"ps:{run_id}:fail_closed",
                    "type": "assistant",
                    "sender": "Pre-Scan Agent",
                    "tone": "warn",
                    "text": detail,
                },
            )
            ps_fail["updated_at"] = _now_iso()
            d_fail["prescan_setup"] = ps_fail
            save_session(session_id, d_fail)
        await _broadcast_prescan_setup(session_id, ps_fail, session_data=d_fail)
        raise HTTPException(status_code=status_code, detail=detail)

    if kind == "harness" and not is_cad_code_exec_enabled():
        await _fail_closed(
            f"AI Pre-Scan Setup is configured to use '{provider_id}' ({model}), but local agent "
            "execution is turned off. Enable 1-Click Local Agent Execution in Settings (or set "
            "ORBITSCAN_ALLOW_CAD_CODE_EXEC=1), or switch to a Cloud/Local API provider or External MCP Agent.",
            409,
        )

    if ai_cfg.get("requires_api_key") and not ai_cfg.get("api_key"):
        await _fail_closed(
            f"AI Pre-Scan Setup requires an API key for '{provider_id}' ({model}). "
            "Add your API key in AI Agent Settings or switch providers (no deterministic fallback used).",
            400,
        )

    if provider_id == "external_agent":
        prompt_text = prescan_agent.build_prescan_agent_prompt(
            session_id,
            session_snap,
            payload_copy,
            is_cli_harness=True,
        )
        await asyncio.to_thread(prescan_agent.write_prescan_mcp_bundle, session_id, sdir, prompt_text)
        async with hub.session_lock(session_id):
            data = load_session(session_id)
            ps = _default_prescan_setup()
            ps["run_id"] = run_id
            ps["status"] = "awaiting_agent"
            ps["phase"] = "awaiting_agent"
            ps["ai_provider"] = provider_id
            ps["ai_model"] = model
            ps["latest_activity"] = "Waiting for External MCP Agent…"
            ps["message"] = (
                "Waiting for your External MCP Agent to inspect probe views and apply optics "
                f"(MCP bundle ready in scans/{session_id}/prescan_probes/mcp.json)."
            )
            append_prescan_chat_event(
                ps,
                {
                    "id": f"ps:{run_id}:start",
                    "type": "milestone",
                    "stage": "prescan",
                    "label": f"Pre-Scan Setup · {provider_id} ({model})",
                },
            )
            append_prescan_chat_event(
                ps,
                {
                    "id": f"ps:{run_id}:kickoff",
                    "type": "assistant",
                    "sender": "Pre-Scan Agent",
                    "text": ps["message"],
                },
            )
            ps["pending_scan_payload"] = payload_copy
            ps["updated_at"] = _now_iso()
            data["prescan_setup"] = ps
            save_session(session_id, data)
        await _broadcast_prescan_setup(session_id, ps, session_data=data)
        return {
            "ok": True,
            "status": "prescan_setup",
            "session_id": session_id,
            "manual_arm": manual_arm,
            "ai_provider": provider_id,
            "ai_model": model,
            "message": ps["message"],
            "prescan_setup": ps,
        }

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        ps = _default_prescan_setup()
        ps["run_id"] = run_id
        ps["status"] = "probing"
        ps["phase"] = "ai_agent_running"
        ps["ai_provider"] = provider_id
        ps["ai_model"] = model
        ps["latest_activity"] = f"Starting {provider_id} ({model})…"
        ps["message"] = f"AI Pre-Scan Setup running via {provider_id} ({model})…"
        append_prescan_chat_event(
            ps,
            {
                "id": f"ps:{run_id}:start",
                "type": "milestone",
                "stage": "prescan",
                "label": f"Pre-Scan Setup · {provider_id} ({model})",
            },
        )
        append_prescan_chat_event(
            ps,
            {
                "id": f"ps:{run_id}:kickoff",
                "type": "assistant",
                "sender": "Pre-Scan Agent",
                "text": ps["message"],
            },
        )
        ps["pending_scan_payload"] = payload_copy
        ps["updated_at"] = _now_iso()
        data["prescan_setup"] = ps
        save_session(session_id, data)

    await _broadcast_prescan_setup(session_id, ps, session_data=data)

    tasks = _get_setup_tasks(hub)
    task = asyncio.create_task(prescan_agent.run_prescan_ai_agent(session_id, payload_copy, ai_cfg))
    tasks[session_id] = task

    return {
        "ok": True,
        "status": "prescan_setup",
        "session_id": session_id,
        "manual_arm": manual_arm,
        "ai_provider": provider_id,
        "ai_model": model,
        "message": ps["message"],
        "prescan_setup": ps,
    }


async def cancel_prescan_setup_if_active(session_id: str) -> bool:
    """Cancel any running pre-scan setup task for `session_id` (used by E-stop / stop_auto_scan)."""
    hub = _CTX.get("get_hub")
    if not callable(hub):
        return False
    hub_inst = hub()
    tasks = _get_setup_tasks(hub_inst)
    task = tasks.pop(session_id, None)
    if task is not None and not task.done():
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass
        await _reset_prescan_optics(session_id)
        return True
    return False


# ---------------------------------------------------------------------------
# FastAPI Routes (7 endpoints)
# ---------------------------------------------------------------------------


@router.get("/api/sessions/{session_id}/prescan-setup/status")
async def get_prescan_setup_status(session_id: str) -> Dict[str, Any]:
    """Return current pre-scan setup state machine, stored probes, plans, and hardware readiness."""
    hub = _require_ctx("get_hub")()
    data = _require_ctx("load_session")(session_id)
    ps = _normalize_prescan_setup_state(data.get("prescan_setup"))
    tasks = _get_setup_tasks(hub)
    task = tasks.get(session_id)
    task_running = bool(task is not None and not task.done())
    from backend import prescan_agent

    devices = hub.connected_devices(session_id) if callable(getattr(hub, "connected_devices", None)) else []
    rig_cal = _resolve_rig_calibration(data)
    scans_dir = Path(_require_ctx("get_scans_dir")())
    try:
        ai_cfg = prescan_agent.resolve_prescan_ai_config(data, scans_dir=scans_dir)
        ai_provider = str(ai_cfg["provider_id"])
        ai_model = str(ai_cfg["model"])
    except Exception:
        ai_provider = ps.get("ai_provider")
        ai_model = ps.get("ai_model")

    return {
        "ok": True,
        "session_id": session_id,
        "status": ps["status"],
        "active": bool(task_running or ps["status"] in ("probing", "calibrating", "awaiting_agent")),
        "ai_provider": ai_provider,
        "ai_model": ai_model,
        "camera_capabilities": prescan_agent._format_camera_caps(hub, session_id),
        "pending_user_messages": [
            m for m in (ps.get("pending_user_messages") or [])
            if isinstance(m, dict) and m.get("delivered") is not True
        ],
        "prescan_setup": ps,
        "prescan_optics_plan": (data.get("auto_pipeline") or {}).get("prescan_optics_plan"),
        "rig_connected": bool(getattr(hub.rig, "connected", False)),
        "arm_homed": bool(getattr(hub.rig, "arm_homed", False)),
        "stop_requested": bool(getattr(hub.rig, "_stop_requested", False)),
        "phone_connected": len(devices) > 0,
        "has_rig_calibration": rig_cal is not None,
        "has_prescan_scale_reference": bool(
            isinstance(data.get("prescan_scale_reference"), dict)
            or data.get("calibration_scale_mm_per_unit") is not None
        ),
    }


@router.post("/api/sessions/{session_id}/prescan-setup/probe")
async def capture_prescan_probe(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Optionally move rig, apply continuous optics, capture 1 probe into `prescan_probes/`, analyze & persist."""
    body = payload if isinstance(payload, dict) else {}
    hub = _require_ctx("get_hub")()
    _require_ctx("load_session")(session_id)

    manual_arm = _parse_strict_bool(body.get("manual_arm"), "manual_arm") if body.get("manual_arm") is not None else False
    turntable_deg = (
        _parse_turntable_deg(body.get("turntable_deg"))
        if body.get("turntable_deg") is not None
        else None
    )
    arm_deg = (
        _parse_arm_deg(body.get("arm_deg"))
        if body.get("arm_deg") is not None
        else None
    )
    if manual_arm and arm_deg is not None:
        raise HTTPException(status_code=400, detail="arm_deg cannot be specified when manual_arm=true")

    zoom_factor = _parse_zoom_factor(body.get("zoom_factor"), "zoom_factor", default=1.0)
    focus_mode, focus_position = _parse_focus_settings(body.get("focus_mode"), body.get("focus_position"))
    torch = _parse_strict_bool(body.get("torch"), "torch") if body.get("torch") is not None else False
    ev_bias = (
        round(_parse_strict_float(body.get("ev_bias"), "ev_bias", low=EV_BIAS_MIN, high=EV_BIAS_MAX), 3)
        if body.get("ev_bias") is not None
        else 0.0
    )
    keep_optics = (
        _parse_strict_bool(body.get("keep_optics"), "keep_optics")
        if body.get("keep_optics") is not None
        else False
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
    include_cv_metrics = (
        _parse_strict_bool(body.get("include_cv_metrics"), "include_cv_metrics")
        if body.get("include_cv_metrics") is not None
        else True
    )
    raw_purpose = body.get("purpose", "probe")
    if not isinstance(raw_purpose, str):
        raise HTTPException(status_code=400, detail="purpose must be a string")
    purpose = _strip_ctrl_chars(raw_purpose, max_len=64) or "probe"

    _check_hardware_interlocks(hub, manual_arm=manual_arm, allow_own_prescan_session=session_id)

    probe_entry, analysis, ps = await _capture_and_analyze_probe(
        session_id,
        turntable_deg=turntable_deg,
        arm_deg=arm_deg,
        zoom_factor=zoom_factor,
        focus_mode=focus_mode,
        focus_position=focus_position,
        torch=torch,
        ev_bias=ev_bias,
        keep_optics=keep_optics,
        settle_ms=settle_ms,
        upload_timeout_s=upload_timeout_s,
        purpose=purpose,
        manual_arm=manual_arm,
        record_focus_sample=(focus_mode == "manual" and purpose in ("focus", "focus_sweep")),
        include_cv_metrics=include_cv_metrics,
    )

    return {
        "ok": True,
        "session_id": session_id,
        "probe": probe_entry,
        "analysis": analysis,
        "prescan_setup": ps,
    }


@router.post("/api/sessions/{session_id}/prescan-setup/analyze")
async def analyze_prescan_setup(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Run `build_prescan_setup_plan` over stored probes/focus samples + calibration and persist `recommended_plan`."""
    body = payload if isinstance(payload, dict) else {}
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")

    target_fill = (
        _parse_strict_float(body.get("target_fill"), "target_fill", low=0.2, high=0.95)
        if body.get("target_fill") is not None
        else 0.72
    )

    data = load_session(session_id)
    ps = _normalize_prescan_setup_state(data.get("prescan_setup"))
    probes = body.get("probes") if isinstance(body.get("probes"), list) else list(ps.get("probes") or [])
    if body.get("probe_ids") is not None:
        if not isinstance(body["probe_ids"], list) or not all(isinstance(x, str) for x in body["probe_ids"]):
            raise HTTPException(status_code=400, detail="probe_ids must be a list of strings")
        allowed_ids = {x.strip() for x in body["probe_ids"] if x.strip()}
        if allowed_ids:
            probes = [
                p for p in probes
                if isinstance(p, dict) and str(p.get("id") or p.get("probe_id") or "") in allowed_ids
            ]
    camera_caps = body.get("camera_capabilities")
    if camera_caps is not None and not isinstance(camera_caps, dict):
        raise HTTPException(status_code=400, detail="camera_capabilities must be an object")

    focus_samples = (
        body.get("focus_samples")
        if isinstance(body.get("focus_samples"), list)
        else list(ps.get("focus_samples") or [])
    )
    rig_cal = _resolve_rig_calibration(data)
    flat_probes = _flatten_probes_for_optics(probes)

    analyze_kwargs: Dict[str, Any] = {
        "probes": flat_probes,
        "focus_samples": focus_samples,
        "rig_calibration": rig_cal,
        "session_data": data,
        "target_fill": target_fill,
    }
    if camera_caps is not None:
        analyze_kwargs["camera_capabilities"] = camera_caps

    raw_plan = await asyncio.to_thread(
        _invoke_optics,
        "build_prescan_setup_plan",
        analyze_kwargs,
    )
    recommended_plan = _normalize_plan_dict(raw_plan, strict=False)

    async with hub.session_lock(session_id):
        latest = load_session(session_id)
        ps_latest = _normalize_prescan_setup_state(latest.get("prescan_setup"))
        ps_latest["recommended_plan"] = recommended_plan
        an_bits = [
            f"zoom {recommended_plan['zoom_factor']:.2f}×",
            f"focus={recommended_plan['focus_mode']}" if recommended_plan["focus_mode"] == "auto" else f"focus={float(recommended_plan['focus_position']):.2f}",
            "torch ON" if recommended_plan.get("torch") else "torch OFF",
        ]
        if recommended_plan.get("calibration_needed"):
            an_bits.append("cal needed")
        append_prescan_chat_event(
            ps_latest,
            {
                "id": f"ps_analyze:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                "type": "mcp_call",
                "server": "OrbitScan MCP",
                "tool": "run_prescan_optics_analysis",
                "status": "ok",
                "ok": True,
                "args_summary": f"{len(flat_probes)} probe{'s' if len(flat_probes) != 1 else ''}",
                "result_summary": " · ".join(an_bits),
                "result_detail": _compact_prescan_detail(recommended_plan),
            },
        )
        ps_latest["updated_at"] = _now_iso()
        latest["prescan_setup"] = ps_latest
        save_session(session_id, latest)

    await _broadcast_prescan_setup(session_id, ps_latest)
    return {
        "ok": True,
        "session_id": session_id,
        "recommended_plan": recommended_plan,
        "prescan_setup": ps_latest,
    }


@router.post("/api/sessions/{session_id}/prescan-setup/request-calibration")
async def request_prescan_calibration(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Pause pre-scan setup in `awaiting_part_removal`, broadcast WS event, and fire notification."""
    body = payload if isinstance(payload, dict) else {}

    raw_reason = body.get("reason")
    if raw_reason is None:
        clean_reason = DEFAULT_CALIBRATION_REASON
    else:
        if not isinstance(raw_reason, str):
            raise HTTPException(status_code=400, detail="reason must be a non-empty string")
        clean_reason = _strip_ctrl_chars(raw_reason, max_len=500)
        if not clean_reason:
            raise HTTPException(status_code=400, detail="reason must be a non-empty string")

    allow_override = (
        _parse_strict_bool(body.get("allow_override"), "allow_override")
        if body.get("allow_override") is not None
        else True
    )

    raw_planned = body.get("planned_optics")
    if raw_planned is not None:
        if not isinstance(raw_planned, dict):
            raise HTTPException(status_code=400, detail="planned_optics must be an object")
        validated_planned = _normalize_plan_dict(raw_planned, strict=True)
        hub = _require_ctx("get_hub")()
        load_session = _require_ctx("load_session")
        save_session = _require_ctx("save_session")
        async with hub.session_lock(session_id):
            d_plan = load_session(session_id)
            ps_plan = _normalize_prescan_setup_state(d_plan.get("prescan_setup"))
            ps_plan["recommended_plan"] = validated_planned
            ps_plan["updated_at"] = _now_iso()
            d_plan["prescan_setup"] = ps_plan
            save_session(session_id, d_plan)

    cal_req, ps, notif_res = await _transition_to_awaiting_part_removal(
        session_id,
        reason=clean_reason,
        allow_override=allow_override,
    )
    return {
        "ok": True,
        "session_id": session_id,
        "calibration_request": cal_req,
        "prescan_setup": ps,
        "notification": notif_res,
    }


@router.post("/api/sessions/{session_id}/prescan-setup/calibration-ack")
async def acknowledge_prescan_calibration(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Handle user calibration acknowledgement: `part_removed`, `override_skip`, or `part_replaced`."""
    body = payload if isinstance(payload, dict) else {}
    raw_action = body.get("action")
    if not isinstance(raw_action, str) or raw_action.strip().lower() not in VALID_CALIBRATION_ACK_ACTIONS:
        raise HTTPException(
            status_code=400,
            detail="action must be one of: part_removed, override_skip, part_replaced",
        )
    action = raw_action.strip().lower()

    raw_note = body.get("user_note", "")
    if raw_note is not None and not isinstance(raw_note, str):
        raise HTTPException(status_code=400, detail="user_note must be a string")
    user_note = _strip_ctrl_chars(raw_note or "", max_len=300)

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    data = load_session(session_id)
    ps = _normalize_prescan_setup_state(data.get("prescan_setup"))

    if action == "part_removed":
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
        probe_count = (
            _parse_strict_int(body.get("probe_count"), "probe_count", low=1, high=3)
            if body.get("probe_count") is not None
            else 1
        )
        pending = ps.get("pending_scan_payload") if isinstance(ps.get("pending_scan_payload"), dict) else {}
        manual_arm = bool(pending.get("manual_arm", False))
        _check_hardware_interlocks(hub, manual_arm=manual_arm)

        async with hub.session_lock(session_id):
            d_cal = load_session(session_id)
            ps_cal = _normalize_prescan_setup_state(d_cal.get("prescan_setup"))
            ps_cal["status"] = "calibrating"
            ps_cal["phase"] = "calibrating"
            ps_cal["message"] = "Capturing 1.00× empty-platter mat scale calibration…"
            ps_cal["latest_activity"] = "Calibrating empty platter at 1.00×…"
            usr_txt = "Part removed — calibrate empty platter" + (f": {user_note}" if user_note else "")
            append_prescan_chat_event(
                ps_cal,
                {
                    "id": f"ps_ack_rem:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                    "type": "user",
                    "sender": "You",
                    "text": usr_txt,
                    "delivery_tag": "Calibration confirmed",
                },
            )
            ps_cal["updated_at"] = _now_iso()
            d_cal["prescan_setup"] = ps_cal
            save_session(session_id, d_cal)
        await _broadcast_prescan_setup(session_id, ps_cal)

        cal_probes: List[Dict[str, Any]] = []
        cal_scales: List[float] = []
        max_markers = 0
        for p_idx in range(probe_count):
            tt_target = float(p_idx * 90) if (probe_count > 1 and not manual_arm) else None
            probe_entry, analysis, _ = await _capture_and_analyze_probe(
                session_id,
                turntable_deg=tt_target,
                arm_deg=None,
                zoom_factor=1.0,
                focus_mode="auto",
                focus_position="auto",
                torch=False,
                ev_bias=0.0,
                keep_optics=False,
                settle_ms=settle_ms,
                upload_timeout_s=upload_timeout_s,
                purpose="calibration_1x",
                manual_arm=manual_arm,
            )
            cal_probes.append(probe_entry)
            dm = analysis.get("detected_markers")
            if isinstance(dm, int) and not isinstance(dm, bool):
                max_markers = max(max_markers, dm)
            sc = analysis.get("scale_mm_per_unit")
            if isinstance(sc, (int, float)) and not isinstance(sc, bool) and math.isfinite(float(sc)) and float(sc) > 0.0:
                cal_scales.append(float(sc))

        scale_mm_per_unit = round(sum(cal_scales) / len(cal_scales), 6) if cal_scales else 1.0
        scale_ref: Dict[str, Any] = {
            "source": "prescan_mat",
            "scale_mm_per_unit": scale_mm_per_unit,
            "mat_preset": str(data.get("mat_preset") or "standard"),
            "detected_markers": max_markers,
            "captured_at": _now_iso(),
            "frame_ids": [str(p["id"]) for p in cal_probes],
            "notes": user_note or "Empty-platter 1.00x pre-scan calibration",
        }

        async with hub.session_lock(session_id):
            d_done = load_session(session_id)
            d_done["prescan_scale_reference"] = dict(scale_ref)
            d_done["calibration_scale_mm_per_unit"] = scale_mm_per_unit
            ps_done = _normalize_prescan_setup_state(d_done.get("prescan_setup"))
            if isinstance(ps_done.get("calibration_request"), dict):
                cr = dict(ps_done["calibration_request"])
                cr["action"] = "part_removed"
                cr["acknowledged_at"] = _now_iso()
                cr["user_note"] = user_note
                ps_done["calibration_request"] = cr
            ps_done["status"] = "awaiting_part_replace"
            ps_done["phase"] = "awaiting_part_replace"
            ps_done["message"] = "Scale calibrated — place the part back on the platter and click Start Scan."
            ps_done["latest_activity"] = "Waiting for part replacement…"
            append_prescan_chat_event(
                ps_done,
                {
                    "id": f"ps_cal_done:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                    "type": "assistant",
                    "sender": "Pre-Scan Agent",
                    "tone": "ok",
                    "text": ps_done["message"],
                    "actions": [
                        {"id": "prescan_part_replaced", "label": "Part Placed Back — Start Scan", "cls": "primary"},
                        {"id": "prescan_cancel", "label": "Cancel", "cls": "ghost"},
                    ],
                },
            )
            try:
                from backend import chat_stream

                cal_req_obj = ps_done.get("calibration_request") if isinstance(ps_done.get("calibration_request"), dict) else {}
                cal_id = str(cal_req_obj.get("id") or uuid.uuid4().hex[:8])
                chat_stream.resolve_project_gate(
                    d_done,
                    f"prescan_cal:{cal_id}",
                    action_id="prescan_part_removed",
                    resolved_label="Part Removed — Calibrated",
                )
                rep_gate_id = f"prescan_replace:{cal_id}"
                chat_stream.append_project_chat_event(
                    d_done,
                    {
                        "id": f"gate:{rep_gate_id}",
                        "source": "prescan",
                        "run_id": str(ps_done.get("run_id") or "") or None,
                        "sender": "Pre-Scan Agent",
                        "type": "gate",
                        "stage": "awaiting_part_replace",
                        "status": "pending",
                        "text": ps_done["message"],
                        "tone": "ok",
                        "gate": {
                            "gate_id": rep_gate_id,
                            "gate_kind": "prescan_calibration",
                            "status": "pending",
                            "blocking": True,
                            "title": "Place Part Back to Start Scan",
                            "detail": ps_done["message"],
                            "inspect_target": None,
                            "actions": [
                                {"id": "prescan_part_replaced", "label": "Part Placed Back — Start Scan", "cls": "primary"},
                                {"id": "prescan_cancel", "label": "Cancel", "cls": "ghost"},
                            ],
                            "meta": {"cal_request_id": cal_id},
                        },
                    },
                )
            except Exception:
                pass
            ps_done["updated_at"] = _now_iso()
            d_done["prescan_setup"] = ps_done
            save_session(session_id, d_done)

        await _broadcast_prescan_setup(session_id, ps_done, session_data=d_done)
        return {
            "ok": True,
            "session_id": session_id,
            "action": "part_removed",
            "prescan_scale_reference": scale_ref,
            "calibration_scale_mm_per_unit": scale_mm_per_unit,
            "calibration_probes": cal_probes,
            "prescan_setup": ps_done,
        }

    if action == "override_skip":
        cal_req = ps.get("calibration_request")
        if isinstance(cal_req, dict) and cal_req.get("allow_override") is False:
            raise HTTPException(
                status_code=400,
                detail="Calibration override is disabled for this request.",
            )
        async with hub.session_lock(session_id):
            d_ov = load_session(session_id)
            ps_ov = _normalize_prescan_setup_state(d_ov.get("prescan_setup"))
            append_prescan_chat_event(
                ps_ov,
                {
                    "id": f"ps_ack_ov:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                    "type": "user",
                    "sender": "You",
                    "text": "Skipped empty-platter calibration (override)" + (f": {user_note}" if user_note else ""),
                    "delivery_tag": "Override applied",
                },
            )
            ps_ov["updated_at"] = _now_iso()
            try:
                from backend import chat_stream

                cal_req_obj = ps_ov.get("calibration_request") if isinstance(ps_ov.get("calibration_request"), dict) else {}
                if cal_req_obj.get("id"):
                    chat_stream.resolve_project_gate(
                        d_ov,
                        f"prescan_cal:{cal_req_obj['id']}",
                        action_id="prescan_override_skip",
                        resolved_label="Override Skipped Calibration",
                    )
            except Exception:
                pass
            d_ov["prescan_setup"] = ps_ov
            save_session(session_id, d_ov)
        base_plan = (
            ps.get("applied_plan")
            or ps.get("recommended_plan")
            or (data.get("auto_pipeline") or {}).get("prescan_optics_plan")
            or {}
        )
        locked_plan = _normalize_plan_dict({**base_plan, "calibration_overridden": True}, strict=False)
        plan, ps_out, scan_res = await _lock_plan_and_maybe_launch(
            session_id,
            locked_plan,
            start_queued_scan=True,
            ack_action="override_skip",
            user_note=user_note,
        )
        return {
            "ok": True,
            "session_id": session_id,
            "action": "override_skip",
            "calibration_overridden": True,
            "applied_plan": plan,
            "scan_started": scan_res is not None,
            "auto_scan": scan_res,
            "prescan_setup": ps_out,
        }

    # action == "part_replaced"
    async with hub.session_lock(session_id):
        d_rp = load_session(session_id)
        ps_rp = _normalize_prescan_setup_state(d_rp.get("prescan_setup"))
        append_prescan_chat_event(
            ps_rp,
            {
                "id": f"ps_ack_rep:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                "type": "user",
                "sender": "You",
                "text": "Part placed back on turntable — start scan" + (f": {user_note}" if user_note else ""),
                "delivery_tag": "Starting scan",
            },
        )
        ps_rp["updated_at"] = _now_iso()
        try:
            from backend import chat_stream

            cal_req_obj = ps_rp.get("calibration_request") if isinstance(ps_rp.get("calibration_request"), dict) else {}
            if cal_req_obj.get("id"):
                chat_stream.resolve_project_gate(
                    d_rp,
                    f"prescan_replace:{cal_req_obj['id']}",
                    action_id="prescan_part_replaced",
                    resolved_label="Part Placed Back — Starting Scan",
                )
        except Exception:
            pass
        d_rp["prescan_setup"] = ps_rp
        save_session(session_id, d_rp)
    base_plan = (
        ps.get("applied_plan")
        or ps.get("recommended_plan")
        or (data.get("auto_pipeline") or {}).get("prescan_optics_plan")
        or {}
    )
    locked_plan = _normalize_plan_dict({**base_plan, "calibration_overridden": False}, strict=False)
    plan, ps_out, scan_res = await _lock_plan_and_maybe_launch(
        session_id,
        locked_plan,
        start_queued_scan=True,
        ack_action="part_replaced",
        user_note=user_note,
    )
    return {
        "ok": True,
        "session_id": session_id,
        "action": "part_replaced",
        "applied_plan": plan,
        "scan_started": scan_res is not None,
        "auto_scan": scan_res,
        "prescan_setup": ps_out,
    }


@router.post("/api/sessions/{session_id}/prescan-setup/apply")
async def apply_prescan_setup_plan(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Strictly validate & lock optics plan into `auto_pipeline.prescan_optics_plan`, optionally launching scan."""
    body = payload if isinstance(payload, dict) else {}
    data = _require_ctx("load_session")(session_id)
    ps = _normalize_prescan_setup_state(data.get("prescan_setup"))

    start_queued_scan = (
        _parse_strict_bool(body.get("start_queued_scan"), "start_queued_scan")
        if body.get("start_queued_scan") is not None
        else False
    )

    rec_base = ps.get("recommended_plan") if isinstance(ps.get("recommended_plan"), dict) else {}
    merged_input: Dict[str, Any] = {**rec_base}
    for key in (
        "zoom_factor",
        "focus_mode",
        "focus_position",
        "focus_bracket_count",
        "focus_bracket_positions",
        "torch",
        "auto_torch",
        "ev_bias",
        "capture_profile",
        "calibration_overridden",
        "notes",
    ):
        if key in body:
            merged_input[key] = body[key]

    # When focus_mode changes explicitly to 'auto' and focus_position wasn't supplied, clear inherited manual float
    if body.get("focus_mode") == "auto" and "focus_position" not in body:
        merged_input["focus_position"] = "auto"

    validated_plan = _normalize_plan_dict(merged_input, strict=True)
    plan, ps_out, scan_res = await _lock_plan_and_maybe_launch(
        session_id,
        validated_plan,
        start_queued_scan=start_queued_scan,
    )

    return {
        "ok": True,
        "session_id": session_id,
        "applied_plan": plan,
        "scan_started": scan_res is not None,
        "auto_scan": scan_res,
        "prescan_setup": ps_out,
    }


@router.post("/api/sessions/{session_id}/prescan-setup/cancel")
async def cancel_prescan_setup(session_id: str) -> Dict[str, Any]:
    """Cancel any running pre-scan setup task, reset phone optics, clear queued scan, set status='cancelled'."""
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    _require_ctx("load_session")(session_id)

    tasks = _get_setup_tasks(hub)
    task = tasks.pop(session_id, None)
    was_running = False
    if task is not None and not task.done():
        was_running = True
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass

    await _reset_prescan_optics(session_id)

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        ps = _normalize_prescan_setup_state(data.get("prescan_setup"))
        ps["status"] = "cancelled"
        ps["phase"] = "cancelled"
        ps["pending_scan_payload"] = None
        ps["live_optics"] = None
        ps["latest_activity"] = ""
        ps["message"] = "AI pre-scan setup cancelled."
        append_prescan_chat_event(
            ps,
            {
                "id": f"ps_cancel:{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
                "type": "assistant",
                "sender": "Pre-Scan Agent",
                "tone": "warn",
                "text": "AI pre-scan setup cancelled. Camera optics reset to 1.0× default.",
            },
        )
        ps["updated_at"] = _now_iso()
        try:
            from backend import chat_stream

            chat_stream.expire_project_gates(data, gate_kind="prescan_calibration", source="prescan")
        except Exception:
            pass
        data["prescan_setup"] = ps
        save_session(session_id, data)

    await _broadcast_prescan_setup(session_id, ps, session_data=data)
    return {
        "ok": True,
        "session_id": session_id,
        "status": "cancelled",
        "was_running": was_running,
        "prescan_setup": ps,
    }


@router.post("/api/sessions/{session_id}/prescan-setup/reply")
async def reply_to_prescan_setup(
    session_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    """Send a live user steering message or reply to the active AI Pre-Scan Setup agent."""
    from backend.cad_agent.providers import _find_t3_bin, _t3_subprocess_env

    body = payload if isinstance(payload, dict) else {}
    raw_msg = body.get("message")
    if not isinstance(raw_msg, str):
        raise HTTPException(status_code=400, detail="message must be a non-empty string")
    clean_msg = raw_msg.replace("\x00", "").strip()
    if not clean_msg or len(clean_msg) > 3000:
        raise HTTPException(status_code=400, detail="message must be 1 to 3000 characters")

    raw_cid = str(body.get("client_message_id") or "").strip()
    ev_id = raw_cid if _CLIENT_MSG_ID_RE.match(raw_cid) else f"ps_usr_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    sdir = Path(_require_ctx("session_dir")(session_id))
    data = load_session(session_id)
    ps_snap = _normalize_prescan_setup_state(data.get("prescan_setup"))
    if str(ps_snap.get("status") or "").lower() not in ACTIVE_PRESCAN_REPLY_STATUSES:
        raise HTTPException(
            status_code=409,
            detail="AI Pre-Scan Setup is not currently active for this session.",
        )

    thread_id = str(ps_snap.get("agent_thread_id") or "").strip()
    queue_entry: Optional[Dict[str, Any]] = None
    if thread_id:
        t3_bin = _find_t3_bin()
        if not t3_bin:
            raise HTTPException(status_code=400, detail="T3 Code CLI ('t3') not found.")
        root_dir = Path(__file__).resolve().parent.parent
        proc = await asyncio.to_thread(
            _run_cmd,
            [t3_bin, "thread", "send", "--", thread_id, clean_msg],
            cwd=str(root_dir),
            env=_t3_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            err_txt = _strip_ctrl_chars(proc.stderr or proc.stdout or f"exit {proc.returncode}", max_len=240)
            raise HTTPException(status_code=500, detail=f"Failed to send reply to T3 thread: {err_txt}")
        delivery_mode = "live_thread"
        delivery_tag = "Sent to live thread (next turn)"
    else:
        queue_entry = {
            "id": ev_id,
            "text": clean_msg,
            "ts": round(time.time(), 3),
            "delivered": False,
        }
        try:
            probes_dir = _resolve_prescan_probes_dir(sdir, create=True)
            um_path = _reject_symlink_chain(probes_dir / "user_messages.md", probes_dir, "prescan user_messages.md")
            existing = um_path.read_text(encoding="utf-8") if um_path.is_file() else "# Live Operator Steering Messages\n\n"
            block = f"## {_now_iso()}\n{clean_msg}\n\n"
            await asyncio.to_thread(_atomic_write_text_safe, um_path, probes_dir, existing + block, "prescan user_messages.md")
        except Exception as exc:
            logger.debug("Could not write prescan user_messages.md for %s: %s", session_id, exc)
        delivery_mode = "queued_next_round"
        delivery_tag = "Queued for agent (next turn)"

    async with hub.session_lock(session_id):
        latest = load_session(session_id)
        ps_out = _normalize_prescan_setup_state(latest.get("prescan_setup"))
        if queue_entry is not None:
            pending_list = list(ps_out.get("pending_user_messages") or [])
            pending_list.append(queue_entry)
            ps_out["pending_user_messages"] = pending_list[-50:]
        append_prescan_chat_event(
            ps_out,
            {
                "id": ev_id,
                "type": "user",
                "sender": "You",
                "text": clean_msg,
                "delivery_mode": delivery_mode,
                "delivery_tag": delivery_tag,
            },
        )
        ps_out["updated_at"] = _now_iso()
        latest["prescan_setup"] = ps_out
        save_session(session_id, latest)

    await _broadcast_prescan_setup(session_id, ps_out)
    return {
        "ok": True,
        "session_id": session_id,
        "delivery_mode": delivery_mode,
        "delivery_tag": delivery_tag,
        "prescan_setup": ps_out,
    }
