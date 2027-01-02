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
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple, Union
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


def _default_prescan_setup() -> Dict[str, Any]:
    return {
        "status": "idle",
        "phase": "idle",
        "message": "",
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
) -> None:
    hub = _require_ctx("get_hub")()
    exact_zoom = _clamp_zoom_continuous(float(zoom_factor))
    await hub.broadcast(session_id, {"type": "set_zoom", "zoom": exact_zoom}, roles={"single"})
    await hub.broadcast(
        session_id,
        {"type": "set_focus", "focus_position": "auto" if focus_mode == "auto" else focus_position},
        roles={"single"},
    )
    await hub.broadcast(session_id, {"type": "set_torch", "enabled": bool(torch)}, roles={"single"})
    await hub.broadcast(
        session_id,
        {"type": "set_exposure_bias", "ev_bias": round(float(ev_bias), 3)},
        roles={"single"},
    )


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
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """Capture 1 probe into `prescan_probes/`, analyze via `prescan_optics`, and persist metadata."""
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

    error_or_estop = False
    try:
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
        )

        await _sleep_with_estop(hub, settle_ms / 1000.0)

        if getattr(hub.rig, "_stop_requested", False):
            error_or_estop = True
            raise HTTPException(status_code=409, detail="Rig emergency stop requested before shutter.")

        pair_id = f"prescan_{uuid.uuid4().hex[:8]}"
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

        probe_entry: Dict[str, Any] = {
            "id": rec["id"],
            "pair_id": pair_id,
            "purpose": purpose,
            "filename": rec["filename"],
            "saved_path": rec["saved_path"],
            "meta_path": rec.get("meta_path"),
            "pose": actual_pose,
            "optics": optics_dict,
            "analysis": analysis,
            "captured_at": rec.get("uploaded_at") or _now_iso(),
        }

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
            ps["updated_at"] = _now_iso()
            data["prescan_setup"] = ps
            save_session(session_id, data)

        await _broadcast_prescan_setup(session_id, ps)
        return probe_entry, analysis, ps
    except Exception:
        error_or_estop = True
        raise
    finally:
        if error_or_estop or not keep_optics or getattr(hub.rig, "_stop_requested", False):
            await _reset_prescan_optics(session_id)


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
        ps["calibration_request"] = cal_req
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
        ps["message"] = (
            f"Locked optics ({plan['zoom_factor']:.2f}×) — starting Auto-Scan."
            if pending_payload is not None
            else f"Locked optics ({plan['zoom_factor']:.2f}×) ready for Auto-Scan."
        )
        ps["error"] = None
        ps["updated_at"] = _now_iso()
        data["prescan_setup"] = ps

        if isinstance(data.get("prescan_scale_reference"), dict):
            scale_ref_carry = dict(data["prescan_scale_reference"])
        if data.get("calibration_scale_mm_per_unit") is not None:
            scale_val_carry = data.get("calibration_scale_mm_per_unit")
        save_session(session_id, data)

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
# Built-in Automated 3-Phase Orchestrator
# ---------------------------------------------------------------------------


def _extract_recommended_zoom(raw: Dict[str, Any], default: float = 1.0) -> float:
    for key in ("recommended_zoom", "zoom_factor"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            return _clamp_zoom_continuous(float(val))
    return _clamp_zoom_continuous(default)


async def _run_prescan_setup_orchestrator(session_id: str, scan_payload: Dict[str, Any]) -> None:
    """Automated 3-phase pre-scan framing, lighting, focus, and calibration check."""
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    manual_arm = bool(scan_payload.get("manual_arm", False))
    settle_ms = int(scan_payload.get("prescan_settle_ms", min(250, int(scan_payload.get("settle_ms", 200)))))
    settle_ms = max(SETTLE_MS_MIN, min(SETTLE_MS_MAX, settle_ms))
    upload_timeout_s = float(scan_payload.get("upload_timeout_s", DEFAULT_UPLOAD_TIMEOUT_S))
    upload_timeout_s = max(UPLOAD_TIMEOUT_MIN_S, min(UPLOAD_TIMEOUT_MAX_S, upload_timeout_s))

    async def _set_phase(phase: str, message: str, *, status: str = "probing") -> None:
        async with hub.session_lock(session_id):
            d = load_session(session_id)
            ps_cur = _normalize_prescan_setup_state(d.get("prescan_setup"))
            ps_cur["status"] = status
            ps_cur["phase"] = phase
            ps_cur["message"] = message
            ps_cur["updated_at"] = _now_iso()
            d["prescan_setup"] = ps_cur
            save_session(session_id, d)
        await _broadcast_prescan_setup(session_id, ps_cur)

    try:
        # ---- Phase 1: Strategic 1.0x framing discovery ----
        if manual_arm:
            phase1_poses: List[Tuple[Optional[float], Optional[float]]] = [(None, None)]
        else:
            raw_angles = scan_payload.get("elevation_angles")
            if isinstance(raw_angles, list) and raw_angles:
                angles = [_clamp_arm_deg(float(a)) for a in raw_angles if not isinstance(a, bool)]
            else:
                angles = [20.0, 50.0]
            min_elev = min(angles) if angles else 20.0
            max_elev = max(angles) if angles else 50.0
            phase1_poses = [
                (0.0, min_elev),
                (90.0, min_elev),
                (0.0, max_elev),
            ]

        phase1_probes: List[Dict[str, Any]] = []
        for idx, (tt_deg, arm_deg) in enumerate(phase1_poses, start=1):
            await _set_phase(
                "phase1_framing",
                f"AI Pre-Scan Setup: probing framing ({idx}/{len(phase1_poses)}) at 1.00×…",
            )
            probe_entry, _, _ = await _capture_and_analyze_probe(
                session_id,
                turntable_deg=tt_deg,
                arm_deg=arm_deg,
                zoom_factor=1.0,
                focus_mode="auto",
                focus_position="auto",
                torch=False,
                ev_bias=0.0,
                keep_optics=True,
                settle_ms=settle_ms,
                upload_timeout_s=upload_timeout_s,
                purpose="framing_1x",
                manual_arm=manual_arm,
            )
            phase1_probes.append(probe_entry)

        flat_phase1 = _flatten_probes_for_optics(phase1_probes)
        zoom_rec = await asyncio.to_thread(
            _invoke_optics,
            "recommend_best_zoom",
            {
                "probes": flat_phase1,
                "probe_analyses": flat_phase1,
                "min_zoom": ZOOM_MIN,
                "max_zoom": ZOOM_MAX,
            },
        )
        cur_zoom = _extract_recommended_zoom(zoom_rec, default=1.0)

        # ---- Phase 2: Fine continuous framing verification, lighting/torch, 3-point focus ----
        await _set_phase(
            "phase2_verify_zoom",
            f"Verifying continuous framing at {cur_zoom:.2f}×…",
        )
        verify_probe, verify_analysis, _ = await _capture_and_analyze_probe(
            session_id,
            turntable_deg=None,
            arm_deg=None,
            zoom_factor=cur_zoom,
            focus_mode="auto",
            focus_position="auto",
            torch=False,
            ev_bias=0.0,
            keep_optics=True,
            settle_ms=settle_ms,
            upload_timeout_s=upload_timeout_s,
            purpose="framing_verify",
            manual_arm=manual_arm,
        )

        # Step down in fine continuous increments (-0.10 or -0.05) if any edge is clipped
        step_attempts = 0
        while _is_probe_edge_clipped(verify_analysis) and cur_zoom > 1.0 and step_attempts < 6:
            step_attempts += 1
            step_delta = 0.10 if cur_zoom >= 1.25 else 0.05
            cur_zoom = _clamp_zoom_continuous(max(1.0, cur_zoom - step_delta))
            await _set_phase(
                "phase2_verify_zoom",
                f"Edge clipped — stepping zoom down finely to {cur_zoom:.2f}×…",
            )
            verify_probe, verify_analysis, _ = await _capture_and_analyze_probe(
                session_id,
                turntable_deg=None,
                arm_deg=None,
                zoom_factor=cur_zoom,
                focus_mode="auto",
                focus_position="auto",
                torch=False,
                ev_bias=0.0,
                keep_optics=True,
                settle_ms=settle_ms,
                upload_timeout_s=upload_timeout_s,
                purpose="framing_backoff",
                manual_arm=manual_arm,
            )

        # Test torch if dark/shadowed without glare blowout
        chosen_torch = False
        chosen_ev_bias = 0.0
        base_luma = float(verify_analysis.get("mean_luma") or 128.0)
        if verify_analysis.get("shadow_clipped_pct") is not None:
            base_shadow = float(verify_analysis.get("shadow_clipped_pct") or 0.0) / 100.0
        else:
            base_shadow = float(verify_analysis.get("shadow_frac") or 0.0)
        if verify_analysis.get("torch_recommended") is True or base_luma < 85.0 or base_shadow > 0.30:
            await _set_phase("phase2_lighting", f"Part looks dark — testing torch at {cur_zoom:.2f}×…")
            _, torch_analysis, _ = await _capture_and_analyze_probe(
                session_id,
                turntable_deg=None,
                arm_deg=None,
                zoom_factor=cur_zoom,
                focus_mode="auto",
                focus_position="auto",
                torch=True,
                ev_bias=0.0,
                keep_optics=True,
                settle_ms=settle_ms,
                upload_timeout_s=upload_timeout_s,
                purpose="lighting_torch",
                manual_arm=manual_arm,
            )
            optics_mod = _load_prescan_optics()
            if callable(getattr(optics_mod, "select_torch_setting", None)):
                torch_sel = await asyncio.to_thread(
                    _invoke_optics,
                    "select_torch_setting",
                    {"probes": [verify_analysis, torch_analysis]},
                )
                if isinstance(torch_sel.get("torch"), bool):
                    chosen_torch = torch_sel["torch"]
                ev_val = torch_sel.get("ev_bias")
                if isinstance(ev_val, (int, float)) and not isinstance(ev_val, bool) and math.isfinite(float(ev_val)):
                    chosen_ev_bias = round(max(EV_BIAS_MIN, min(EV_BIAS_MAX, float(ev_val))), 3)
            else:
                torch_clip_pct = float(
                    torch_analysis["highlight_clipped_pct"]
                    if torch_analysis.get("highlight_clipped_pct") is not None
                    else float(torch_analysis.get("highlight_clip_frac") or 0.0) * 100.0
                )
                specular_pct = float(torch_analysis.get("specular_glare_pct") or 0.0)
                torch_luma = float(torch_analysis.get("mean_luma") or base_luma)
                if torch_clip_pct < 8.0 and specular_pct < 4.0 and torch_luma >= base_luma + 5.0:
                    chosen_torch = True

        # Quick 3-point focus check
        focus_targets = [0.35, 0.55, 0.75]
        focus_samples: List[Dict[str, Any]] = []
        for f_idx, f_pos in enumerate(focus_targets, start=1):
            await _set_phase(
                "phase2_focus",
                f"Checking focus sharpness ({f_idx}/{len(focus_targets)} @ {f_pos:.2f})…",
            )
            f_probe, f_analysis, _ = await _capture_and_analyze_probe(
                session_id,
                turntable_deg=None,
                arm_deg=None,
                zoom_factor=cur_zoom,
                focus_mode="manual",
                focus_position=f_pos,
                torch=chosen_torch,
                ev_bias=chosen_ev_bias,
                keep_optics=True,
                settle_ms=settle_ms,
                upload_timeout_s=upload_timeout_s,
                purpose="focus_sweep",
                manual_arm=manual_arm,
                record_focus_sample=True,
            )
            sharp_val = f_analysis.get("roi_sharpness", f_analysis.get("sharpness"))
            focus_samples.append(
                {
                    "probe_id": f_probe["id"],
                    "focus_position": f_pos,
                    "roi_sharpness": sharp_val,
                    "edge_p95_sharpness": f_analysis.get("edge_p95_sharpness"),
                    "sharpness": sharp_val,
                    "zoom_factor": cur_zoom,
                    "analysis": f_analysis,
                }
            )

        focus_eval = await asyncio.to_thread(
            _invoke_optics,
            "evaluate_focus_sweep",
            {
                "focus_samples": focus_samples,
                "samples": focus_samples,
                "recommended_zoom": cur_zoom,
                "zoom_factor": cur_zoom,
            },
        )

        # ---- Phase 3: Build plan + Assess calibration need ----
        await _set_phase("phase3_plan", "Finalizing optimal optics plan & checking scale calibration…")
        session_snap = load_session(session_id)
        ps_snap = _normalize_prescan_setup_state(session_snap.get("prescan_setup"))
        all_probes = list(ps_snap.get("probes") or [])
        flat_all_probes = _flatten_probes_for_optics(all_probes)
        rig_cal = _resolve_rig_calibration(session_snap)

        built_plan = await asyncio.to_thread(
            _invoke_optics,
            "build_prescan_setup_plan",
            {
                "probes": flat_all_probes,
                "focus_samples": focus_samples,
                "rig_calibration": rig_cal,
                "session_data": session_snap,
                "zoom_factor": cur_zoom,
                "torch": chosen_torch,
                "focus_eval": focus_eval,
            },
        )
        if verify_analysis.get("aruco_markers_visible") is not None:
            aruco_vis = int(verify_analysis.get("aruco_markers_visible") or 0)
        else:
            aruco_candidates = [
                int(fp.get("aruco_markers_visible") or 0)
                for fp in flat_all_probes
                if fp.get("aruco_markers_visible") is not None
                and abs(float(fp.get("zoom_factor") or 0.0) - cur_zoom) <= 0.15
            ]
            aruco_vis = max(aruco_candidates) if aruco_candidates else 0
        cal_need = await asyncio.to_thread(
            _invoke_optics,
            "assess_calibration_need",
            {
                "probes": flat_all_probes,
                "recommended_zoom": cur_zoom,
                "aruco_visible_at_zoom": aruco_vis,
                "zoom_factor": cur_zoom,
                "rig_calibration": rig_cal,
                "session_data": session_snap,
            },
        )

        # Keep verified continuous zoom, lighting, and focus sweep results
        merged_plan_raw = {
            **built_plan,
            "zoom_factor": cur_zoom,
            "torch": chosen_torch,
            "auto_torch": not chosen_torch,
            "ev_bias": chosen_ev_bias,
        }
        if focus_eval.get("focus_mode") in ("auto", "manual"):
            merged_plan_raw["focus_mode"] = focus_eval["focus_mode"]
        if focus_eval.get("best_focus_position") is not None:
            merged_plan_raw["focus_position"] = focus_eval["best_focus_position"]
        elif focus_eval.get("focus_position") is not None:
            merged_plan_raw["focus_position"] = focus_eval["focus_position"]
        if focus_eval.get("focus_bracket_count") is not None:
            merged_plan_raw["focus_bracket_count"] = focus_eval["focus_bracket_count"]
        if focus_eval.get("focus_bracket_positions") is not None:
            merged_plan_raw["focus_bracket_positions"] = focus_eval["focus_bracket_positions"]

        cal_needed = bool(
            cal_need.get(
                "needs_part_removal_calibration",
                cal_need.get(
                    "calibration_needed",
                    cal_need.get(
                        "needs_calibration",
                        built_plan.get(
                            "needs_part_removal_calibration",
                            built_plan.get("calibration_needed", False),
                        ),
                    ),
                ),
            )
        )
        cal_reason = str(
            cal_need.get("reason")
            or built_plan.get("calibration_reason")
            or DEFAULT_CALIBRATION_REASON
        )
        allow_override = bool(cal_need.get("allow_override", True))

        merged_plan_raw["calibration_needed"] = cal_needed
        merged_plan_raw["needs_part_removal_calibration"] = cal_needed
        merged_plan_raw["calibration_reason"] = cal_reason
        recommended_plan = _normalize_plan_dict(merged_plan_raw, strict=False)

        async with hub.session_lock(session_id):
            d = load_session(session_id)
            ps_cur = _normalize_prescan_setup_state(d.get("prescan_setup"))
            ps_cur["recommended_plan"] = recommended_plan
            ps_cur["updated_at"] = _now_iso()
            d["prescan_setup"] = ps_cur
            save_session(session_id, d)

        if cal_needed:
            # Pause cleanly for user part-removal calibration OR override
            await _reset_prescan_optics(session_id)
            await _transition_to_awaiting_part_removal(
                session_id,
                reason=cal_reason,
                allow_override=allow_override,
            )
            return

        # No calibration needed — lock plan & launch queued Auto-Scan automatically!
        await _lock_plan_and_maybe_launch(
            session_id,
            recommended_plan,
            start_queued_scan=True,
        )

    except asyncio.CancelledError:
        await _reset_prescan_optics(session_id)
        try:
            async with hub.session_lock(session_id):
                d = load_session(session_id)
                ps_cur = _normalize_prescan_setup_state(d.get("prescan_setup"))
                ps_cur["status"] = "cancelled"
                ps_cur["phase"] = "cancelled"
                ps_cur["pending_scan_payload"] = None
                ps_cur["message"] = "AI pre-scan setup cancelled."
                ps_cur["updated_at"] = _now_iso()
                d["prescan_setup"] = ps_cur
                save_session(session_id, d)
            await _broadcast_prescan_setup(session_id, ps_cur)
        except Exception:
            pass
        raise
    except HTTPException as exc:
        await _reset_prescan_optics(session_id)
        is_estop = bool(getattr(hub.rig, "_stop_requested", False))
        term_status = "cancelled" if is_estop else "failed"
        try:
            async with hub.session_lock(session_id):
                d = load_session(session_id)
                ps_cur = _normalize_prescan_setup_state(d.get("prescan_setup"))
                ps_cur["status"] = term_status
                ps_cur["phase"] = term_status
                ps_cur["pending_scan_payload"] = None
                ps_cur["error"] = None if is_estop else str(exc.detail)
                ps_cur["message"] = (
                    "AI pre-scan setup halted by Emergency Stop."
                    if is_estop
                    else f"AI pre-scan setup failed: {exc.detail}"
                )
                ps_cur["updated_at"] = _now_iso()
                d["prescan_setup"] = ps_cur
                save_session(session_id, d)
            await _broadcast_prescan_setup(session_id, ps_cur)
        except Exception:
            pass
    except Exception as exc:
        is_estop = bool(getattr(hub.rig, "_stop_requested", False))
        if not is_estop:
            logger.exception("Pre-scan setup orchestrator failed for session %s: %s", session_id, exc)
        await _reset_prescan_optics(session_id)
        term_status = "cancelled" if is_estop else "failed"
        try:
            async with hub.session_lock(session_id):
                d = load_session(session_id)
                ps_cur = _normalize_prescan_setup_state(d.get("prescan_setup"))
                ps_cur["status"] = term_status
                ps_cur["phase"] = term_status
                ps_cur["pending_scan_payload"] = None
                ps_cur["error"] = None if is_estop else str(exc)
                ps_cur["message"] = (
                    "AI pre-scan setup halted by Emergency Stop."
                    if is_estop
                    else f"AI pre-scan setup failed: {exc}"
                )
                ps_cur["updated_at"] = _now_iso()
                d["prescan_setup"] = ps_cur
                save_session(session_id, d)
            await _broadcast_prescan_setup(session_id, ps_cur)
        except Exception:
            pass
    finally:
        tasks = _get_setup_tasks(hub)
        cur_task = asyncio.current_task()
        if tasks.get(session_id) is cur_task:
            tasks.pop(session_id, None)


async def start_prescan_setup_then_scan(
    session_id: str,
    scan_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Start the tracked cancellable AI Pre-Scan Setup orchestrator, then auto-launch Auto-Scan."""
    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    _require_ctx("session_dir")(session_id)

    payload_copy = dict(scan_payload or {})
    manual_arm = bool(payload_copy.get("manual_arm", False))
    _check_hardware_interlocks(hub, manual_arm=manual_arm)

    async with hub.session_lock(session_id):
        data = load_session(session_id)
        ps = _default_prescan_setup()
        ps["status"] = "probing"
        ps["phase"] = "phase1_framing"
        ps["message"] = "AI Pre-Scan Setup starting — probing part framing at 1.00×…"
        ps["pending_scan_payload"] = payload_copy
        ps["updated_at"] = _now_iso()
        data["prescan_setup"] = ps
        save_session(session_id, data)

    await _broadcast_prescan_setup(session_id, ps, session_data=data)

    tasks = _get_setup_tasks(hub)
    task = asyncio.create_task(_run_prescan_setup_orchestrator(session_id, payload_copy))
    tasks[session_id] = task

    return {
        "ok": True,
        "status": "prescan_setup",
        "session_id": session_id,
        "manual_arm": manual_arm,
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
    devices = hub.connected_devices(session_id) if callable(getattr(hub, "connected_devices", None)) else []
    rig_cal = _resolve_rig_calibration(data)

    return {
        "ok": True,
        "session_id": session_id,
        "status": ps["status"],
        "active": bool(task_running or ps["status"] in ("probing", "calibrating")),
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
    raw_purpose = body.get("purpose", "probe")
    if not isinstance(raw_purpose, str):
        raise HTTPException(status_code=400, detail="purpose must be a string")
    purpose = _strip_ctrl_chars(raw_purpose, max_len=64) or "probe"

    _check_hardware_interlocks(hub, manual_arm=manual_arm)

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
        ps["message"] = "AI pre-scan setup cancelled."
        ps["updated_at"] = _now_iso()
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
