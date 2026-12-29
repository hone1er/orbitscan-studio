# SPDX-License-Identifier: AGPL-3.0-or-later
"""Calibrated millimeter 3D coordinate grid projection onto session photos and multi-view DLT+LM triangulation."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping, Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.optimize import least_squares

from meshkit.io_utils import load_trimesh, to_json_safe
from meshkit.photo_reproject import (
    _camera_angles_deg,
    _clip_line_2d_liang_barsky,
    _ensure_heif_opener,
    _extract_k_and_dist_from_mapping,
    _extract_rt_from_mapping,
    _project_cam_points_2d,
    _rescale_k_if_needed,
    _select_diverse_views,
    _semantic_view_label,
)

__all__ = [
    "project_3d_grid_on_photos",
    "triangulate_photo_feature",
]

_MAX_JSON_BYTES = 16 * 1024 * 1024
_MAX_VIEWS_LIMIT = 12
_NEAR_PLANE_MM = 1.0
_PANEL_W = 960
_PANEL_H = 720
_BANNER_H = 38
_SHEET_HEADER_H = 44
_PANEL_PAD = 10
_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"})
_HEIC_EXTS = frozenset({".heic", ".heif"})
_FALLBACK_EXTS = (".jpg", ".jpeg", ".png", ".JPG", ".JPEG", ".PNG")
_PLANE_AXES: dict[str, tuple[int, int, int, str, str, str]] = {
    "xy": (0, 1, 2, "X", "Y", "Z"),
    "xz": (0, 2, 1, "X", "Z", "Y"),
    "yz": (1, 2, 0, "Y", "Z", "X"),
}
_AXIS_COLORS: dict[str, tuple[int, int, int]] = {
    "X": (255, 82, 82),
    "Y": (74, 236, 118),
    "Z": (82, 168, 255),
}


# ---------------------------------------------------------------------------
# Security & filesystem hygiene helpers
# ---------------------------------------------------------------------------


def _reject_symlink(path: Path, label: str = "path") -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path.name}")


def _reject_symlink_ancestors(path: Path, label: str = "path") -> None:
    """Reject symlinked parent and non-root ancestor directories prior to mkdir/resolve."""
    for anc in path.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        _reject_symlink(anc, label=f"{label} ancestor")


def _ensure_within_dir(root_dir: Path, target_path: Path, label: str = "path") -> Path:
    """Verify `target_path` does not traverse symlinks and resolves inside `root_dir`."""
    _reject_symlink(root_dir, label=f"{label} root")
    resolved_root = root_dir.resolve()
    _reject_symlink(target_path, label=label)
    resolved_target = target_path.resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"{label} escapes containment root '{root_dir.name}'") from exc
    return resolved_target


def _validate_child_path(root_dir: Path, raw_rel: str, label: str) -> Path:
    """Validate a relative path under `root_dir`, rejecting traversal and symlinks along every segment."""
    rel_str = str(raw_rel).strip()
    if not rel_str or "\x00" in rel_str or "\\" in rel_str or rel_str.startswith("/"):
        raise ValueError(f"Unsafe relative path for {label}: {rel_str!r}")
    rel = Path(rel_str)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise ValueError(f"Path traversal refused for {label}: {rel_str!r}")
    cur = root_dir
    for part in rel.parts:
        cur = cur / part
        _reject_symlink(cur, f"{label} component '{part}'")
    _ensure_within_dir(root_dir, cur, label=label)
    return cur


def _load_json_capped(path: Path, *, root_dir: Path | None = None, label: str = "json") -> dict[str, Any]:
    _reject_symlink(path, label=label)
    _reject_symlink_ancestors(path, label=label)
    resolved = _ensure_within_dir(root_dir, path, label=label) if root_dir is not None else path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"JSON file not found: {path.name}")
    st = resolved.stat()
    if st.st_size > _MAX_JSON_BYTES:
        raise ValueError(f"{label} exceeds maximum allowed size ({_MAX_JSON_BYTES // (1024 * 1024)} MiB)")
    data = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{label} must contain a JSON object.")
    return data


def _atomic_save_png(img: Image.Image, target: Path) -> Path:
    """Atomically save a PIL image as PNG to `target` with pre-resolve symlink checks."""
    _reject_symlink(target, label="out_png")
    _reject_symlink_ancestors(target, label="out_png")
    target.parent.mkdir(parents=True, exist_ok=True)
    parent_res = target.parent.resolve()
    target_res = (parent_res / target.name).resolve()
    try:
        target_res.relative_to(parent_res)
    except ValueError as exc:
        raise ValueError(f"out_png escapes parent directory: {target.name}") from exc
    _reject_symlink(target_res, label="out_png")

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=parent_res,
            prefix=f".{target.name}.",
            suffix=".tmp.png",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
        _reject_symlink(tmp_path, label="temp png")
        img.save(tmp_path, format="PNG")
        os.replace(tmp_path, target_res)
        tmp_path = None
        return target_res
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Transform & photo fallback helpers
# ---------------------------------------------------------------------------


def _parse_4x4(raw: Any, label: str = "canonical_transform_4x4") -> np.ndarray:
    arr = np.asarray(raw, dtype=np.float64)
    if arr.shape != (4, 4) or not np.all(np.isfinite(arr)):
        raise ValueError(f"{label} must be a finite 4x4 matrix.")
    if abs(float(np.linalg.det(arr))) < 1e-12:
        raise ValueError(f"{label} is singular and cannot be inverted.")
    return arr


def _resolve_canonical_transforms(
    canonical_transform_4x4: Sequence[Sequence[float]] | Mapping[str, Any] | None,
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Resolve `(T_world_to_can, T_can_to_world)` from a 4x4 matrix or transform dictionary."""
    if canonical_transform_4x4 is None:
        return None, None
    if isinstance(canonical_transform_4x4, Mapping):
        t_w2c: np.ndarray | None = None
        t_c2w: np.ndarray | None = None
        for key in ("scan_raw_to_canonical_4x4", "canonical_transform_4x4", "T_part_to_can", "world_to_canonical_4x4"):
            if canonical_transform_4x4.get(key) is not None:
                t_w2c = _parse_4x4(canonical_transform_4x4[key], label=key)
                break
        for key in ("canonical_to_scan_raw_4x4", "T_can_to_part", "canonical_to_world_4x4"):
            if canonical_transform_4x4.get(key) is not None:
                t_c2w = _parse_4x4(canonical_transform_4x4[key], label=key)
                break
        if t_w2c is None and t_c2w is None:
            raise ValueError(
                "canonical_transform_4x4 dict must contain one of "
                "'scan_raw_to_canonical_4x4', 'canonical_transform_4x4', or 'canonical_to_scan_raw_4x4'."
            )
        if t_w2c is None and t_c2w is not None:
            t_w2c = np.linalg.inv(t_c2w)
        if t_c2w is None and t_w2c is not None:
            t_c2w = np.linalg.inv(t_w2c)
        return t_w2c, t_c2w

    t_w2c = _parse_4x4(canonical_transform_4x4, label="canonical_transform_4x4")
    return t_w2c, np.linalg.inv(t_w2c)


def _resolve_heic_recon_fallback(
    photo_path: Path,
    *,
    session_dir: Path | None = None,
    enforce_session_containment: bool = False,
) -> tuple[Path, bool]:
    """Resolve `.heic`/`.heif` photo paths to `recon_input/<stem>.{jpg,jpeg,png}` with symlink checks."""
    _reject_symlink(photo_path, label="photo_path")
    _reject_symlink_ancestors(photo_path, label="photo_path")

    if photo_path.suffix.lower() not in _HEIC_EXTS:
        if enforce_session_containment and session_dir is not None:
            _ensure_within_dir(session_dir, photo_path, label="photo_path")
        return photo_path, False

    candidate_dirs: list[Path] = []
    if session_dir is not None:
        _reject_symlink(session_dir, label="session_dir")
        candidate_dirs.append(session_dir / "recon_input")
    if photo_path.parent.name == "frames":
        candidate_dirs.append(photo_path.parent.parent / "recon_input")
    candidate_dirs.append(photo_path.parent / "recon_input")

    seen_dirs: set[str] = set()
    stem = photo_path.stem
    for rdir in candidate_dirs:
        key = str(rdir)
        if key in seen_dirs:
            continue
        seen_dirs.add(key)
        if not rdir.exists() and not rdir.is_symlink():
            continue
        _reject_symlink(rdir, label="recon_input")
        if enforce_session_containment and session_dir is not None:
            _ensure_within_dir(session_dir, rdir, label="recon_input")
        if not rdir.is_dir():
            continue
        for ext in _FALLBACK_EXTS:
            cand = rdir / f"{stem}{ext}"
            if not cand.exists() and not cand.is_symlink():
                continue
            _reject_symlink(cand, label="recon_input fallback photo")
            if enforce_session_containment and session_dir is not None:
                _ensure_within_dir(session_dir, cand, label="recon_input fallback photo")
            if cand.is_file():
                return cand, True

    return photo_path, False


def _resolve_views_explicit(
    photo_entries: Sequence[Mapping[str, Any]],
    cad_center_world: np.ndarray,
    max_views: int,
    session_dir: Path | None,
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    for idx, raw in enumerate(photo_entries):
        if not isinstance(raw, Mapping):
            raise ValueError(f"photo_entries[{idx}] must be a dict, got {type(raw).__name__}")
        raw_path = raw.get("photo_path") or raw.get("path") or raw.get("image_path")
        if not raw_path:
            raise ValueError(f"photo_entries[{idx}] is missing 'photo_path'.")
        p_orig = Path(str(raw_path)).expanduser()
        p, fallback_used = _resolve_heic_recon_fallback(
            p_orig,
            session_dir=session_dir,
            enforce_session_containment=False,
        )
        if not p.is_file():
            raise FileNotFoundError(f"Photo not found: {p_orig.name}")

        rt = _extract_rt_from_mapping(raw)
        if rt is None and isinstance(raw.get("camera_pose"), Mapping):
            rt = _extract_rt_from_mapping(raw["camera_pose"])
        if rt is None:
            raise ValueError(f"photo_entries[{idx}] has no valid camera pose (T_world_to_cam or R/t).")
        R, t = rt

        K, dist, ref_dims = _extract_k_and_dist_from_mapping(raw)
        if K is None and isinstance(raw.get("camera_calibration"), Mapping):
            K, dist_c, ref_dims = _extract_k_and_dist_from_mapping(raw["camera_calibration"])
            dist = dist if dist is not None else dist_c
        if K is None and isinstance(raw.get("camera_pose"), Mapping):
            K, dist_p, ref_dims = _extract_k_and_dist_from_mapping(raw["camera_pose"])
            dist = dist if dist is not None else dist_p
        if K is None:
            raise ValueError(f"photo_entries[{idx}] has no valid 3x3 intrinsic matrix K.")

        az, el, u_dir = _camera_angles_deg(R, t, cad_center_world)
        label = str(raw.get("label") or "").strip() or f"{_semantic_view_label(az, el)} ({p.stem})"
        resolved.append(
            {
                "photo_path": p,
                "original_photo_path": p_orig,
                "fallback_used": fallback_used,
                "K": K,
                "ref_dims": ref_dims,
                "R": R,
                "t": t,
                "dist_coeffs": dist,
                "label": label,
                "pose_source": "photo_entries",
                "azimuth_deg": az,
                "elevation_deg": el,
                "view_dir": u_dir,
                "quality_score": float(raw.get("quality_score", 100.0) or 100.0),
            }
        )
    return resolved[:max_views]


def _resolve_views_from_session(
    session_dir: Path,
    cad_center_world: np.ndarray,
    max_views: int,
) -> list[dict[str, Any]]:
    _reject_symlink(session_dir, label="session_dir")
    _reject_symlink_ancestors(session_dir, label="session_dir")
    if not session_dir.is_dir():
        raise FileNotFoundError(f"session_dir not found: {session_dir.name}")

    session_json_path = session_dir / "session.json"
    session_data = _load_json_capped(session_json_path, root_dir=session_dir, label="session.json")

    frames_dir = session_dir / "frames"
    if frames_dir.exists() or frames_dir.is_symlink():
        _reject_symlink(frames_dir, label="session frames dir")
        _ensure_within_dir(session_dir, frames_dir, label="session frames dir")

    # Session-level fallback intrinsics & distortion
    sess_k: np.ndarray | None = None
    sess_dist: np.ndarray | None = None
    sess_ref_dims: Any = None
    sess_cal_sources: list[Mapping[str, Any]] = []
    for key in ("camera_calibration", "camera_intrinsics"):
        if isinstance(session_data.get(key), Mapping):
            sess_cal_sources.append(session_data[key])
    rig_cal = session_data.get("rig_calibration")
    if isinstance(rig_cal, Mapping) and isinstance(rig_cal.get("solved_intrinsics"), Mapping):
        sess_cal_sources.append(rig_cal["solved_intrinsics"])
    for src in sess_cal_sources:
        k_c, d_c, r_c = _extract_k_and_dist_from_mapping(src)
        if sess_k is None and k_c is not None:
            sess_k, sess_ref_dims = k_c, r_c
        if sess_dist is None and d_c is not None:
            sess_dist = d_c

    raw_frames = session_data.get("frames")
    if not isinstance(raw_frames, list):
        raise ValueError("session.json has no 'frames' list.")

    candidates: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    allowed_exts = _PHOTO_EXTS | _HEIC_EXTS

    for frame in raw_frames:
        if not isinstance(frame, Mapping):
            continue

        photo_orig: Path | None = None
        if isinstance(frame.get("filename"), str) and frame["filename"].strip():
            fname = frame["filename"].strip()
            if frames_dir.is_dir():
                cand = _validate_child_path(frames_dir, fname, "frame.filename")
                if cand.suffix.lower() in allowed_exts and (cand.is_file() or cand.suffix.lower() in _HEIC_EXTS):
                    photo_orig = cand
        if photo_orig is None and isinstance(frame.get("image_path"), str) and frame["image_path"].strip():
            cand = _validate_child_path(session_dir, frame["image_path"].strip(), "frame.image_path")
            if cand.suffix.lower() in allowed_exts and (cand.is_file() or cand.suffix.lower() in _HEIC_EXTS):
                photo_orig = cand
        if photo_orig is None:
            continue

        photo_path, fallback_used = _resolve_heic_recon_fallback(
            photo_orig,
            session_dir=session_dir,
            enforce_session_containment=True,
        )
        if not photo_path.is_file():
            continue

        p_key = str(photo_path.resolve())
        if p_key in seen_paths:
            continue

        pose_sources: list[tuple[str, Mapping[str, Any]]] = []
        if isinstance(frame.get("camera_pose"), Mapping):
            pose_sources.append(("session.camera_pose", frame["camera_pose"]))
        pose_sources.append(("session.frame", frame))
        if isinstance(frame.get("aruco_pose"), Mapping):
            pose_sources.append(("session.aruco_pose", frame["aruco_pose"]))
        analysis = frame.get("analysis") if isinstance(frame.get("analysis"), Mapping) else {}
        if isinstance(analysis.get("pose"), Mapping):
            pose_sources.append(("session.analysis.pose", analysis["pose"]))

        rt: tuple[np.ndarray, np.ndarray] | None = None
        pose_source = "session_json"
        for src_name, p_dict in pose_sources:
            rt = _extract_rt_from_mapping(p_dict)
            if rt is not None:
                pose_source = src_name
                break
        if rt is None:
            continue
        R, t = rt

        K: np.ndarray | None = None
        dist: np.ndarray | None = None
        ref_dims: Any = None
        k_sources: list[Mapping[str, Any]] = []
        for k_field in ("camera_calibration", "camera_pose", "camera_meta"):
            if isinstance(frame.get(k_field), Mapping):
                k_sources.append(frame[k_field])
        k_sources.append(frame)
        if isinstance(analysis.get("pose"), Mapping):
            k_sources.append(analysis["pose"])

        for k_src in k_sources:
            k_c, d_c, r_c = _extract_k_and_dist_from_mapping(k_src)
            if K is None and k_c is not None:
                K, ref_dims = k_c, r_c
            if dist is None and d_c is not None:
                dist = d_c
        if K is None:
            K = sess_k
            ref_dims = sess_ref_dims
        if dist is None:
            dist = sess_dist
        if K is None:
            continue

        az, el, u_dir = _camera_angles_deg(R, t, cad_center_world)
        rejected = analysis.get("verdict") == "reject"
        q_score = float(analysis.get("quality_score") or frame.get("quality_score") or 50.0)
        seen_paths.add(p_key)
        candidates.append(
            {
                "photo_path": photo_path,
                "original_photo_path": photo_orig,
                "fallback_used": fallback_used,
                "K": K,
                "ref_dims": ref_dims,
                "R": R,
                "t": t,
                "dist_coeffs": dist,
                "label": str(frame.get("label") or "").strip() or _semantic_view_label(az, el),
                "pose_source": pose_source,
                "azimuth_deg": az,
                "elevation_deg": el,
                "view_dir": u_dir,
                "rejected": rejected,
                "quality_score": q_score,
            }
        )

    if not candidates:
        raise ValueError(f"No calibrated frames with both intrinsics K and 6-DoF pose found in {session_json_path.name}")

    non_rejected = [c for c in candidates if not c.get("rejected")]
    pool = non_rejected if len(non_rejected) >= min(max_views, 2) else candidates
    return _select_diverse_views(pool, max_views=max_views)


# ---------------------------------------------------------------------------
# Grid construction & drawing
# ---------------------------------------------------------------------------


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for candidate in (
        "/System/Library/Fonts/SFNSMono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _parse_probe_points(points_3d: Sequence[Any] | None) -> list[dict[str, Any]]:
    if not points_3d:
        return []
    parsed: list[dict[str, Any]] = []
    for idx, item in enumerate(points_3d):
        if isinstance(item, Mapping):
            raw_xyz = item.get("xyz_mm")
            if raw_xyz is None:
                raw_xyz = item.get("xyz")
            if raw_xyz is None:
                raw_xyz = item.get("point")
            if raw_xyz is None:
                raise ValueError(f"points_3d[{idx}] is missing 'xyz_mm'.")
            arr = np.asarray(raw_xyz, dtype=np.float64).reshape(-1)
            if arr.size != 3 or not np.all(np.isfinite(arr)):
                raise ValueError(f"points_3d[{idx}].xyz_mm must be 3 finite numbers.")
            label = str(item.get("label") or f"P{idx + 1}").strip()
            parsed.append({"label": label, "xyz_mm": arr})
        else:
            arr = np.asarray(item, dtype=np.float64).reshape(-1)
            if arr.size != 3 or not np.all(np.isfinite(arr)):
                raise ValueError(f"points_3d[{idx}] must be a 3D coordinate or dict with 'xyz_mm'.")
            parsed.append({"label": f"P{idx + 1}", "xyz_mm": arr})
    return parsed


def _build_plane_grid_geometry(
    bounds_min: np.ndarray,
    bounds_max: np.ndarray,
    plane: str,
    plane_offset_mm: float,
    grid_step_mm: float,
    probes: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Construct subdivided 3D grid line segments and tick anchor points on the chosen plane."""
    ax_u, ax_v, ax_n, lbl_u, lbl_v, lbl_n = _PLANE_AXES[plane]
    step = float(grid_step_mm)
    major_step = 50.0 if step <= 25.0 else (5.0 * step)

    u_lo = float(bounds_min[ax_u])
    u_hi = float(bounds_max[ax_u])
    v_lo = float(bounds_min[ax_v])
    v_hi = float(bounds_max[ax_v])
    for p in probes:
        xyz = p["xyz_mm"]
        u_lo = min(u_lo, float(xyz[ax_u]))
        u_hi = max(u_hi, float(xyz[ax_u]))
        v_lo = min(v_lo, float(xyz[ax_v]))
        v_hi = max(v_hi, float(xyz[ax_v]))

    pad = max(step, 10.0)
    u_min = math.floor((u_lo - pad) / step) * step
    u_max = math.ceil((u_hi + pad) / step) * step
    v_min = math.floor((v_lo - pad) / step) * step
    v_max = math.ceil((v_hi + pad) / step) * step

    # Keep line count bounded on huge scans
    max_lines = 160
    eff_step = step
    while ((u_max - u_min) / eff_step > max_lines) or ((v_max - v_min) / eff_step > max_lines):
        eff_step *= 2.0
    if eff_step > major_step:
        major_step = eff_step * 5.0

    u_vals = np.arange(u_min, u_max + 0.5 * eff_step, eff_step, dtype=np.float64)
    v_vals = np.arange(v_min, v_max + 0.5 * eff_step, eff_step, dtype=np.float64)

    def _pt3(u: float, v: float) -> np.ndarray:
        pt = np.zeros(3, dtype=np.float64)
        pt[ax_u] = u
        pt[ax_v] = v
        pt[ax_n] = float(plane_offset_mm)
        return pt

    def _is_zero(val: float) -> bool:
        return abs(val) <= 1e-6 * max(1.0, eff_step)

    def _is_major(val: float) -> bool:
        q = val / major_step
        return abs(q - round(q)) <= 1e-4

    minor_a: list[np.ndarray] = []
    minor_b: list[np.ndarray] = []
    major_a: list[np.ndarray] = []
    major_b: list[np.ndarray] = []
    axis_u_a: list[np.ndarray] = []
    axis_u_b: list[np.ndarray] = []
    axis_v_a: list[np.ndarray] = []
    axis_v_b: list[np.ndarray] = []

    sub_step = max(eff_step, (max(u_max - u_min, v_max - v_min)) / 40.0)
    u_nodes = np.linspace(u_min, u_max, max(2, int(math.ceil((u_max - u_min) / sub_step)) + 1))
    v_nodes = np.linspace(v_min, v_max, max(2, int(math.ceil((v_max - v_min) / sub_step)) + 1))

    # Lines of constant U (running along V)
    for u in u_vals:
        is_ax = _is_zero(float(u))
        is_maj = _is_major(float(u))
        for k in range(len(v_nodes) - 1):
            p0 = _pt3(float(u), float(v_nodes[k]))
            p1 = _pt3(float(u), float(v_nodes[k + 1]))
            if is_ax:
                axis_v_a.append(p0)
                axis_v_b.append(p1)
            elif is_maj:
                major_a.append(p0)
                major_b.append(p1)
            else:
                minor_a.append(p0)
                minor_b.append(p1)

    # Lines of constant V (running along U)
    for v in v_vals:
        is_ax = _is_zero(float(v))
        is_maj = _is_major(float(v))
        for k in range(len(u_nodes) - 1):
            p0 = _pt3(float(u_nodes[k]), float(v))
            p1 = _pt3(float(u_nodes[k + 1]), float(v))
            if is_ax:
                axis_u_a.append(p0)
                axis_u_b.append(p1)
            elif is_maj:
                major_a.append(p0)
                major_b.append(p1)
            else:
                minor_a.append(p0)
                minor_b.append(p1)

    # Tick labels along major grid lines on the borders + axis endpoint labels
    tick_labels: list[dict[str, Any]] = []
    for u in u_vals:
        if _is_major(float(u)) or _is_zero(float(u)):
            tick_labels.append({"text": f"{lbl_u}={int(round(u))}", "xyz": _pt3(float(u), float(v_min)), "kind": "tick"})
    for v in v_vals:
        if _is_major(float(v)) or _is_zero(float(v)):
            tick_labels.append({"text": f"{lbl_v}={int(round(v))}", "xyz": _pt3(float(u_min), float(v)), "kind": "tick"})

    # Origin & positive axis tips
    if u_min <= 0.0 <= u_max:
        tick_labels.append({"text": f"+{lbl_v}", "xyz": _pt3(0.0, float(v_max)), "kind": f"axis_{lbl_v}"})
    if v_min <= 0.0 <= v_max:
        tick_labels.append({"text": f"+{lbl_u}", "xyz": _pt3(float(u_max), 0.0), "kind": f"axis_{lbl_u}"})

    def _stack(items: list[np.ndarray]) -> np.ndarray:
        return np.vstack(items) if items else np.empty((0, 3), dtype=np.float64)

    return {
        "minor_a": _stack(minor_a),
        "minor_b": _stack(minor_b),
        "major_a": _stack(major_a),
        "major_b": _stack(major_b),
        "axis_u_a": _stack(axis_u_a),
        "axis_u_b": _stack(axis_u_b),
        "axis_v_a": _stack(axis_v_a),
        "axis_v_b": _stack(axis_v_b),
        "lbl_u": lbl_u,
        "lbl_v": lbl_v,
        "lbl_n": lbl_n,
        "eff_step_mm": eff_step,
        "major_step_mm": major_step,
        "u_bounds_mm": [float(u_min), float(u_max)],
        "v_bounds_mm": [float(v_min), float(v_max)],
        "tick_labels": tick_labels,
    }


def _transform_points(pts: np.ndarray, T: np.ndarray | None) -> np.ndarray:
    if T is None or len(pts) == 0:
        return pts
    return (pts @ T[:3, :3].T) + T[:3, 3]


def _project_segments_3d_to_2d(
    pts_a_world: np.ndarray,
    pts_b_world: np.ndarray,
    R: np.ndarray,
    t: np.ndarray,
    K: np.ndarray,
    dist: np.ndarray | None,
    img_w: int,
    img_h: int,
) -> np.ndarray:
    if len(pts_a_world) == 0:
        return np.empty((0, 4), dtype=np.float64)

    p0 = (pts_a_world @ R.T) + t[None, :]
    p1 = (pts_b_world @ R.T) + t[None, :]
    z0 = p0[:, 2]
    z1 = p1[:, 2]

    both_in = (z0 > _NEAR_PLANE_MM) & (z1 > _NEAR_PLANE_MM)
    straddle = (z0 > _NEAR_PLANE_MM) ^ (z1 > _NEAR_PLANE_MM)

    seg_a_parts: list[np.ndarray] = []
    seg_b_parts: list[np.ndarray] = []
    if np.any(both_in):
        seg_a_parts.append(p0[both_in])
        seg_b_parts.append(p1[both_in])
    if np.any(straddle):
        a_s = p0[straddle].copy()
        b_s = p1[straddle].copy()
        za = a_s[:, 2]
        zb = b_s[:, 2]
        alpha = (_NEAR_PLANE_MM - za) / np.where(np.abs(zb - za) > 1e-15, zb - za, 1.0)
        p_clip = a_s + alpha[:, None] * (b_s - a_s)
        p_clip[:, 2] = _NEAR_PLANE_MM
        a_behind = za <= _NEAR_PLANE_MM
        a_s[a_behind] = p_clip[a_behind]
        b_s[~a_behind] = p_clip[~a_behind]
        seg_a_parts.append(a_s)
        seg_b_parts.append(b_s)

    if not seg_a_parts:
        return np.empty((0, 4), dtype=np.float64)

    seg_a = np.vstack(seg_a_parts)
    seg_b = np.vstack(seg_b_parts)
    uv_a = _project_cam_points_2d(seg_a, K, dist)
    uv_b = _project_cam_points_2d(seg_b, K, dist)

    xmax = float(img_w - 1)
    ymax = float(img_h - 1)
    clipped: list[tuple[float, float, float, float]] = []
    for (x0, y0), (x1, y1) in zip(uv_a, uv_b, strict=True):
        if not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(x1) and math.isfinite(y1)):
            continue
        if (x0 < 0.0 and x1 < 0.0) or (x0 > xmax and x1 > xmax) or (y0 < 0.0 and y1 < 0.0) or (y0 > ymax and y1 > ymax):
            continue
        seg = _clip_line_2d_liang_barsky(float(x0), float(y0), float(x1), float(y1), 0.0, 0.0, xmax, ymax)
        if seg is not None:
            clipped.append(seg)
    return np.asarray(clipped, dtype=np.float64) if clipped else np.empty((0, 4), dtype=np.float64)


def _draw_pill_text(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
    fg: tuple[int, int, int],
    bg: tuple[int, int, int] = (14, 18, 24),
    border: tuple[int, int, int] | None = None,
) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 4, 2
    rect = [x - pad_x, y - pad_y, x + tw + pad_x, y + th + pad_y]
    draw.rectangle(rect, fill=bg, outline=border)
    draw.text((x, y), text, fill=fg, font=font)


def _render_grid_panel(
    photo_rgb: np.ndarray,
    minor_segs: np.ndarray,
    major_segs: np.ndarray,
    axis_u_segs: np.ndarray,
    axis_v_segs: np.ndarray,
    lbl_u: str,
    lbl_v: str,
    projected_ticks: list[dict[str, Any]],
    projected_probes: list[dict[str, Any]],
    tile_w: int,
    tile_h: int,
) -> Image.Image:
    img_h, img_w = photo_rgb.shape[:2]
    scale = min(float(tile_w) / float(img_w), float(tile_h) / float(img_h))
    nw = max(1, int(round(img_w * scale)))
    nh = max(1, int(round(img_h * scale)))
    ox = (tile_w - nw) // 2
    oy = (tile_h - nh) // 2

    canvas = np.full((tile_h, tile_w, 3), 24, dtype=np.uint8)
    resized = cv2.resize(photo_rgb, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC)
    canvas[oy : oy + nh, ox : ox + nw] = resized

    def _draw_segs(
        target_rgb: np.ndarray,
        segs: np.ndarray,
        color: tuple[int, int, int],
        thickness: int,
        alpha: float,
    ) -> np.ndarray:
        if len(segs) == 0:
            return target_rgb
        ov = target_rgb.copy()
        scaled = np.empty_like(segs, dtype=np.float64)
        scaled[:, 0] = segs[:, 0] * scale + ox
        scaled[:, 1] = segs[:, 1] * scale + oy
        scaled[:, 2] = segs[:, 2] * scale + ox
        scaled[:, 3] = segs[:, 3] * scale + oy
        pts = np.rint(scaled).astype(np.int32)
        for x0, y0, x1, y1 in pts:
            cv2.line(ov, (int(x0), int(y0)), (int(x1), int(y1)), color, thickness, cv2.LINE_AA)
        if alpha >= 0.999:
            return ov
        return cv2.addWeighted(ov, alpha, target_rgb, 1.0 - alpha, 0.0)

    canvas = _draw_segs(canvas, minor_segs, (110, 210, 235), thickness=1, alpha=0.45)
    canvas = _draw_segs(canvas, major_segs, (0, 235, 255), thickness=2, alpha=0.80)
    canvas = _draw_segs(canvas, axis_u_segs, _AXIS_COLORS[lbl_u], thickness=2, alpha=0.92)
    canvas = _draw_segs(canvas, axis_v_segs, _AXIS_COLORS[lbl_v], thickness=2, alpha=0.92)

    # Draw probe crosshairs with crisp anti-aliased OpenCV primitives
    for pr in projected_probes:
        if not pr["in_frame"]:
            continue
        px = int(round(pr["uv_px"][0] * scale + ox))
        py = int(round(pr["uv_px"][1] * scale + oy))
        cv2.circle(canvas, (px, py), 9, (12, 14, 18), 3, cv2.LINE_AA)
        cv2.circle(canvas, (px, py), 9, (255, 215, 0), 2, cv2.LINE_AA)
        cv2.line(canvas, (px - 13, py), (px + 13, py), (255, 95, 210), 2, cv2.LINE_AA)
        cv2.line(canvas, (px, py - 13), (px, py + 13), (255, 95, 210), 2, cv2.LINE_AA)

    pil_panel = Image.fromarray(canvas, mode="RGB")
    draw = ImageDraw.Draw(pil_panel)
    font_tick = _load_font(12)
    font_probe = _load_font(14)

    # Place tick labels avoiding tight overlap
    placed_boxes: list[tuple[int, int, int, int]] = []
    for tk in projected_ticks:
        tx = int(round(tk["uv_px"][0] * scale + ox))
        ty = int(round(tk["uv_px"][1] * scale + oy))
        if tx < 4 or tx > tile_w - 50 or ty < 4 or ty > tile_h - 18:
            continue
        box = (tx - 2, ty - 2, tx + 52, ty + 16)
        if any(not (box[2] < b[0] or box[0] > b[2] or box[3] < b[1] or box[1] > b[3]) for b in placed_boxes):
            continue
        placed_boxes.append(box)
        kind = tk["kind"]
        fg = (210, 245, 255)
        if kind.startswith("axis_"):
            fg = _AXIS_COLORS.get(kind.split("_", 1)[1], (255, 255, 255))
        _draw_pill_text(draw, tx, ty, tk["text"], font_tick, fg=fg)

    # Always draw named probe point pills on top
    for pr in projected_probes:
        if not pr["in_frame"]:
            continue
        px = int(round(pr["uv_px"][0] * scale + ox))
        py = int(round(pr["uv_px"][1] * scale + oy))
        lx = max(6, min(tile_w - 170, px + 12))
        ly = max(6, min(tile_h - 24, py - 18))
        xyz = pr["xyz_mm"]
        tag = f"{pr['label']} ({xyz[0]:.1f},{xyz[1]:.1f},{xyz[2]:.1f})"
        _draw_pill_text(draw, lx, ly, tag, font_probe, fg=(255, 232, 92), border=(255, 215, 0))

    return pil_panel


def project_3d_grid_on_photos(
    mesh_path: str | Path,
    out_png: str | Path,
    *,
    session_dir: str | Path | None = None,
    photo_entries: Sequence[dict[str, Any]] | None = None,
    canonical_transform_4x4: Sequence[Sequence[float]] | Mapping[str, Any] | None = None,
    grid_step_mm: float = 10.0,
    plane: str = "xy",
    plane_offset_mm: float = 0.0,
    points_3d: Sequence[Any] | None = None,
    max_views: int = 4,
) -> dict[str, Any]:
    """Render a labeled millimeter coordinate grid and optional named 3D probe points onto calibrated photos."""
    plane_key = str(plane).strip().lower()
    if plane_key not in _PLANE_AXES:
        raise ValueError(f"Invalid plane '{plane}'; expected one of 'xy', 'xz', 'yz'.")
    step = float(grid_step_mm)
    if not math.isfinite(step) or step <= 0.0:
        raise ValueError(f"grid_step_mm must be a positive finite number, got {grid_step_mm}")
    offset_mm = float(plane_offset_mm)
    if not math.isfinite(offset_mm):
        raise ValueError(f"plane_offset_mm must be finite, got {plane_offset_mm}")
    if int(max_views) < 1 or int(max_views) > _MAX_VIEWS_LIMIT:
        raise ValueError(f"max_views must be between 1 and {_MAX_VIEWS_LIMIT}, got {max_views}")

    m_path = Path(mesh_path).expanduser()
    out_png_path = Path(out_png).expanduser()
    sess_path = Path(session_dir).expanduser() if session_dir is not None else None

    # Pre-resolve symlink checks on all caller paths before resolve/mkdir/open
    _reject_symlink(m_path, label="mesh_path")
    _reject_symlink_ancestors(m_path, label="mesh_path")
    _reject_symlink(out_png_path, label="out_png")
    _reject_symlink_ancestors(out_png_path, label="out_png")
    if sess_path is not None:
        _reject_symlink(sess_path, label="session_dir")
        _reject_symlink_ancestors(sess_path, label="session_dir")

    if not m_path.resolve().is_file():
        raise FileNotFoundError(f"Mesh not found: {m_path.name}")

    mesh = load_trimesh(m_path.resolve(), process=False, merge_vertices=True)
    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise ValueError(f"Mesh contains no geometry: {m_path.name}")

    _, T_can_to_world = _resolve_canonical_transforms(canonical_transform_4x4)
    probes = _parse_probe_points(points_3d)

    grid = _build_plane_grid_geometry(
        bounds_min=np.asarray(mesh.bounds[0], dtype=np.float64),
        bounds_max=np.asarray(mesh.bounds[1], dtype=np.float64),
        plane=plane_key,
        plane_offset_mm=offset_mm,
        grid_step_mm=step,
        probes=probes,
    )

    verts_world = _transform_points(np.asarray(mesh.vertices, dtype=np.float64), T_can_to_world)
    cad_center_world = np.mean(verts_world, axis=0)

    if photo_entries is not None and len(photo_entries) > 0:
        views_cfg = _resolve_views_explicit(photo_entries, cad_center_world, max_views=int(max_views), session_dir=sess_path)
    elif sess_path is not None:
        views_cfg = _resolve_views_from_session(sess_path, cad_center_world, max_views=int(max_views))
    else:
        raise ValueError("Provide either photo_entries or session_dir with calibrated views.")

    if not views_cfg:
        raise ValueError("No calibrated photo views could be resolved.")

    minor_a_w = _transform_points(grid["minor_a"], T_can_to_world)
    minor_b_w = _transform_points(grid["minor_b"], T_can_to_world)
    major_a_w = _transform_points(grid["major_a"], T_can_to_world)
    major_b_w = _transform_points(grid["major_b"], T_can_to_world)
    axis_u_a_w = _transform_points(grid["axis_u_a"], T_can_to_world)
    axis_u_b_w = _transform_points(grid["axis_u_b"], T_can_to_world)
    axis_v_a_w = _transform_points(grid["axis_v_a"], T_can_to_world)
    axis_v_b_w = _transform_points(grid["axis_v_b"], T_can_to_world)

    tick_pts_can = np.vstack([tk["xyz"] for tk in grid["tick_labels"]]) if grid["tick_labels"] else np.empty((0, 3), dtype=np.float64)
    tick_pts_w = _transform_points(tick_pts_can, T_can_to_world)

    probe_pts_can = np.vstack([pr["xyz_mm"] for pr in probes]) if probes else np.empty((0, 3), dtype=np.float64)
    probe_pts_w = _transform_points(probe_pts_can, T_can_to_world)

    panels: list[tuple[Image.Image, dict[str, Any]]] = []
    view_reports: list[dict[str, Any]] = []

    for idx, cfg in enumerate(views_cfg):
        photo_p: Path = cfg["photo_path"]
        _reject_symlink(photo_p, label=f"view[{idx}].photo_path")
        if photo_p.suffix.lower() in _HEIC_EXTS and not _ensure_heif_opener():
            raise ValueError(f"HEIF photo requires pillow_heif (or a recon_input JPEG): {photo_p.name}")
        with Image.open(photo_p) as im:
            photo_rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
        img_h, img_w = photo_rgb.shape[:2]
        if img_w <= 0 or img_h <= 0:
            raise ValueError(f"Invalid image dimensions for {photo_p.name}")

        K = _rescale_k_if_needed(cfg["K"], cfg.get("ref_dims"), img_w, img_h)
        R: np.ndarray = cfg["R"]
        t: np.ndarray = cfg["t"]
        dist: np.ndarray | None = cfg.get("dist_coeffs")

        minor_segs = _project_segments_3d_to_2d(minor_a_w, minor_b_w, R, t, K, dist, img_w, img_h)
        major_segs = _project_segments_3d_to_2d(major_a_w, major_b_w, R, t, K, dist, img_w, img_h)
        axis_u_segs = _project_segments_3d_to_2d(axis_u_a_w, axis_u_b_w, R, t, K, dist, img_w, img_h)
        axis_v_segs = _project_segments_3d_to_2d(axis_v_a_w, axis_v_b_w, R, t, K, dist, img_w, img_h)

        # Project tick anchors
        projected_ticks: list[dict[str, Any]] = []
        if len(tick_pts_w) > 0:
            t_cam = (tick_pts_w @ R.T) + t[None, :]
            in_front = t_cam[:, 2] > _NEAR_PLANE_MM
            if np.any(in_front):
                uv_t = _project_cam_points_2d(t_cam[in_front], K, dist)
                front_indices = np.flatnonzero(in_front)
                for local_i, global_i in enumerate(front_indices):
                    u_px, v_px = float(uv_t[local_i, 0]), float(uv_t[local_i, 1])
                    if 0.0 <= u_px < float(img_w) and 0.0 <= v_px < float(img_h):
                        tk = grid["tick_labels"][int(global_i)]
                        projected_ticks.append({"text": tk["text"], "kind": tk["kind"], "uv_px": [u_px, v_px]})

        # Project named 3D probe points
        projected_probes: list[dict[str, Any]] = []
        if len(probe_pts_w) > 0:
            p_cam = (probe_pts_w @ R.T) + t[None, :]
            for pi, pr in enumerate(probes):
                z_c = float(p_cam[pi, 2])
                if z_c > _NEAR_PLANE_MM:
                    uv_p = _project_cam_points_2d(p_cam[pi : pi + 1], K, dist)[0]
                    u_px, v_px = float(uv_p[0]), float(uv_p[1])
                    in_frame = bool(
                        math.isfinite(u_px)
                        and math.isfinite(v_px)
                        and 0.0 <= u_px < float(img_w)
                        and 0.0 <= v_px < float(img_h)
                    )
                    projected_probes.append(
                        {
                            "label": pr["label"],
                            "xyz_mm": [round(float(c), 3) for c in pr["xyz_mm"].tolist()],
                            "uv_px": [round(u_px, 2), round(v_px, 2)],
                            "depth_mm": round(z_c, 2),
                            "in_frame": in_frame,
                        }
                    )
                else:
                    projected_probes.append(
                        {
                            "label": pr["label"],
                            "xyz_mm": [round(float(c), 3) for c in pr["xyz_mm"].tolist()],
                            "uv_px": None,
                            "depth_mm": round(z_c, 2),
                            "in_frame": False,
                        }
                    )

        panel = _render_grid_panel(
            photo_rgb=photo_rgb,
            minor_segs=minor_segs,
            major_segs=major_segs,
            axis_u_segs=axis_u_segs,
            axis_v_segs=axis_v_segs,
            lbl_u=grid["lbl_u"],
            lbl_v=grid["lbl_v"],
            projected_ticks=projected_ticks,
            projected_probes=projected_probes,
            tile_w=_PANEL_W,
            tile_h=_PANEL_H,
        )

        segs_total = int(len(minor_segs) + len(major_segs) + len(axis_u_segs) + len(axis_v_segs))
        view_meta = {
            "index": idx + 1,
            "label": str(cfg["label"]),
            "photo_path": str(photo_p),
            "fallback_used": bool(cfg.get("fallback_used")),
            "image_size": [int(img_w), int(img_h)],
            "pose_source": str(cfg["pose_source"]),
            "azimuth_deg": round(float(cfg["azimuth_deg"]), 2),
            "elevation_deg": round(float(cfg["elevation_deg"]), 2),
            "grid_segments_drawn": segs_total,
            "ticks_drawn": int(len(projected_ticks)),
            "projected_points": projected_probes,
        }
        view_reports.append(view_meta)
        panels.append((panel, view_meta))

    # Compose contact sheet
    n_views = len(panels)
    n_cols = 1 if n_views == 1 else (2 if n_views <= 4 else 3)
    n_rows = int(math.ceil(n_views / n_cols))
    sheet_w = n_cols * _PANEL_W + (n_cols + 1) * _PANEL_PAD
    sheet_h = _SHEET_HEADER_H + n_rows * (_PANEL_H + _BANNER_H) + (n_rows + 1) * _PANEL_PAD
    sheet = Image.new("RGB", (sheet_w, sheet_h), (16, 18, 22))
    draw = ImageDraw.Draw(sheet)
    font_hdr = _load_font(18)
    font_tile = _load_font(15)

    header_txt = (
        f"3D Coordinate Grid Overlay  |  Plane: {plane_key.upper()} @ {grid['lbl_n']}={offset_mm:g} mm  |  "
        f"Minor: {grid['eff_step_mm']:g} mm  Major: {grid['major_step_mm']:g} mm  |  Probes: {len(probes)}"
    )
    draw.rectangle([0, 0, sheet_w, _SHEET_HEADER_H], fill=(24, 28, 36))
    draw.text((14, 12), header_txt, fill=(112, 235, 255), font=font_hdr)

    for idx, (panel, meta) in enumerate(panels):
        r = idx // n_cols
        c = idx % n_cols
        x = _PANEL_PAD + c * (_PANEL_W + _PANEL_PAD)
        y = _SHEET_HEADER_H + _PANEL_PAD + r * (_PANEL_H + _BANNER_H + _PANEL_PAD)
        draw.rectangle([x, y, x + _PANEL_W, y + _BANNER_H], fill=(28, 32, 42))
        fb_tag = " [HEIC->recon_input]" if meta["fallback_used"] else ""
        banner_txt = (
            f"#{meta['index']} {meta['label']}{fb_tag}  (az={meta['azimuth_deg']:.0f} el={meta['elevation_deg']:.0f})  |  "
            f"segs={meta['grid_segments_drawn']}"
        )
        draw.text((x + 10, y + 10), banner_txt[:115], fill=(224, 242, 254), font=font_tile)
        sheet.paste(panel, (x, y + _BANNER_H))

    saved_path = _atomic_save_png(sheet, out_png_path)

    return to_json_safe(
        {
            "ok": True,
            "out_png": str(saved_path),
            "views_rendered": n_views,
            "plane": plane_key,
            "plane_offset_mm": offset_mm,
            "grid_step_mm": float(grid["eff_step_mm"]),
            "major_step_mm": float(grid["major_step_mm"]),
            "grid_bounds_mm": {
                grid["lbl_u"]: grid["u_bounds_mm"],
                grid["lbl_v"]: grid["v_bounds_mm"],
                grid["lbl_n"]: offset_mm,
            },
            "points_3d_count": len(probes),
            "views": view_reports,
        }
    )


# ---------------------------------------------------------------------------
# Multi-view DLT + nonlinear least-squares 3D triangulation
# ---------------------------------------------------------------------------


def _undistort_pixel_to_normalized(
    uv_px: np.ndarray,
    K: np.ndarray,
    dist_coeffs: np.ndarray | None,
) -> np.ndarray:
    """Return undistorted normalized camera ray `(x_n, y_n)` for pixel `(u, v)`."""
    has_dist = dist_coeffs is not None and bool(np.any(np.abs(dist_coeffs) > 1e-12))
    if has_dist:
        pts = np.ascontiguousarray(uv_px, dtype=np.float64).reshape(1, 1, 2)
        und = cv2.undistortPoints(
            pts,
            np.ascontiguousarray(K, dtype=np.float64),
            np.ascontiguousarray(dist_coeffs, dtype=np.float64),
        )
        return und.reshape(2).astype(np.float64)
    k_inv = np.linalg.inv(K)
    ray = k_inv @ np.array([float(uv_px[0]), float(uv_px[1]), 1.0], dtype=np.float64)
    return ray[:2] / ray[2]


def _ray_midpoint_triangulate(parsed_obs: Sequence[dict[str, Any]]) -> np.ndarray:
    """Closed-form ray midpoint intersection minimizing sum of squared distances to rays."""
    A = np.zeros((3, 3), dtype=np.float64)
    b = np.zeros(3, dtype=np.float64)
    I3 = np.eye(3, dtype=np.float64)
    for obs in parsed_obs:
        R = obs["R"]
        t = obs["t"]
        xn, yn = obs["norm_xy"]
        c_w = -(R.T @ t)
        d_cam = np.array([xn, yn, 1.0], dtype=np.float64)
        d_cam /= max(float(np.linalg.norm(d_cam)), 1e-12)
        d_w = R.T @ d_cam
        proj = I3 - np.outer(d_w, d_w)
        A += proj
        b += proj @ c_w
    X, *_ = np.linalg.lstsq(A, b, rcond=None)
    return np.asarray(X, dtype=np.float64).reshape(3)


def triangulate_photo_feature(
    observations: Sequence[Mapping[str, Any]],
    *,
    canonical_transform_4x4: Sequence[Sequence[float]] | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Triangulate a 3D feature point from `>= 2` calibrated photo observations via DLT + LM refinement.

    Each observation requires:
    - `K`: 3x3 intrinsic matrix (or `camera_matrix`/`fx`,`fy`,`cx`,`cy`)
    - `R` & `t` OR `T_world_to_cam` / `T_cam_to_world` / `rvec`+`tvec`
    - `uv_px`: `[u, v]` pixel coordinate in that photo
    - optional `dist_coeffs`: OpenCV distortion vector
    """
    if not isinstance(observations, Sequence) or isinstance(observations, (str, bytes)) or len(observations) < 2:
        raise ValueError("triangulate_photo_feature requires at least 2 calibrated observations.")

    parsed: list[dict[str, Any]] = []
    for idx, obs in enumerate(observations):
        if not isinstance(obs, Mapping):
            raise ValueError(f"observations[{idx}] must be a dict, got {type(obs).__name__}")
        K, dist, _ = _extract_k_and_dist_from_mapping(obs)
        if K is None:
            raise ValueError(f"observations[{idx}] is missing a valid 3x3 intrinsic matrix 'K'.")
        rt = _extract_rt_from_mapping(obs)
        if rt is None and isinstance(obs.get("camera_pose"), Mapping):
            rt = _extract_rt_from_mapping(obs["camera_pose"])
        if rt is None:
            raise ValueError(f"observations[{idx}] is missing a valid pose ('R'/'t' or 'T_world_to_cam').")
        R, t = rt

        raw_uv = obs.get("uv_px")
        if raw_uv is None:
            raw_uv = obs.get("uv")
        if raw_uv is None:
            raise ValueError(f"observations[{idx}] is missing 'uv_px'.")
        uv = np.asarray(raw_uv, dtype=np.float64).reshape(-1)
        if uv.size != 2 or not np.all(np.isfinite(uv)):
            raise ValueError(f"observations[{idx}].uv_px must be 2 finite pixel coordinates.")

        norm_xy = _undistort_pixel_to_normalized(uv, K, dist)
        parsed.append(
            {
                "K": K,
                "R": R,
                "t": t,
                "dist_coeffs": dist,
                "uv_px": uv,
                "norm_xy": norm_xy,
            }
        )

    # 1) Linear DLT on undistorted normalized camera coordinates
    rows: list[np.ndarray] = []
    for obs in parsed:
        P = np.hstack([obs["R"], obs["t"].reshape(3, 1)])  # 3x4 normalized projection matrix
        xn, yn = float(obs["norm_xy"][0]), float(obs["norm_xy"][1])
        rows.append(xn * P[2, :] - P[0, :])
        rows.append(yn * P[2, :] - P[1, :])
    A = np.vstack(rows)
    _, _, vh = np.linalg.svd(A)
    X_h = vh[-1]
    if abs(float(X_h[3])) > 1e-12:
        X_init = (X_h[:3] / X_h[3]).astype(np.float64)
    else:
        X_init = _ray_midpoint_triangulate(parsed)

    # Verify cheirality of DLT init; fall back to ray midpoint if behind cameras
    depths_init = [float((obs["R"] @ X_init + obs["t"])[2]) for obs in parsed]
    if not all(d > 1e-3 for d in depths_init):
        X_mid = _ray_midpoint_triangulate(parsed)
        depths_mid = [float((obs["R"] @ X_mid + obs["t"])[2]) for obs in parsed]
        if sum(d > 1e-3 for d in depths_mid) >= sum(d > 1e-3 for d in depths_init):
            X_init = X_mid

    # 2) Nonlinear least-squares refinement directly minimizing pixel reprojection error (including distortion)
    def _residuals(x_vec: np.ndarray) -> np.ndarray:
        res = np.empty(2 * len(parsed), dtype=np.float64)
        for i, obs in enumerate(parsed):
            p_cam = (obs["R"] @ x_vec) + obs["t"]
            z = float(p_cam[2])
            if z <= 1e-6:
                res[2 * i] = 1e4
                res[2 * i + 1] = 1e4
            else:
                uv_hat = _project_cam_points_2d(p_cam.reshape(1, 3), obs["K"], obs["dist_coeffs"])[0]
                res[2 * i] = float(uv_hat[0] - obs["uv_px"][0])
                res[2 * i + 1] = float(uv_hat[1] - obs["uv_px"][1])
        return res

    opt = least_squares(_residuals, X_init, method="lm", xtol=1e-12, ftol=1e-12, gtol=1e-12)
    X_world = np.asarray(opt.x, dtype=np.float64).reshape(3)

    # 3) Compute per-view reprojection errors, RMS, cheirality, and ray convergence angle
    per_view_err: list[float] = []
    all_in_front = True
    ray_dirs: list[np.ndarray] = []
    for obs in parsed:
        p_cam = (obs["R"] @ X_world) + obs["t"]
        if float(p_cam[2]) <= 1e-6:
            all_in_front = False
            per_view_err.append(float("inf"))
        else:
            uv_hat = _project_cam_points_2d(p_cam.reshape(1, 3), obs["K"], obs["dist_coeffs"])[0]
            err = float(np.linalg.norm(uv_hat - obs["uv_px"]))
            per_view_err.append(err)
        cam_center = -(obs["R"].T @ obs["t"])
        vec = X_world - cam_center
        norm = float(np.linalg.norm(vec))
        if norm > 1e-12:
            ray_dirs.append(vec / norm)

    finite_errs = [e for e in per_view_err if math.isfinite(e)]
    reproj_rms_px = float(math.sqrt(float(np.mean(np.square(finite_errs))))) if finite_errs else float("inf")

    max_conv_deg = 0.0
    for i in range(len(ray_dirs)):
        for j in range(i + 1, len(ray_dirs)):
            dot = float(np.clip(np.dot(ray_dirs[i], ray_dirs[j]), -1.0, 1.0))
            ang = float(math.degrees(math.acos(dot)))
            if ang > max_conv_deg:
                max_conv_deg = ang

    # 4) Optional transform into canonical CAD frame
    T_world_to_can, _ = _resolve_canonical_transforms(canonical_transform_4x4)
    if T_world_to_can is not None:
        X_out = (T_world_to_can[:3, :3] @ X_world) + T_world_to_can[:3, 3]
    else:
        X_out = X_world.copy()

    ok = bool(
        all_in_front
        and np.all(np.isfinite(X_out))
        and math.isfinite(reproj_rms_px)
        and max_conv_deg >= 0.5
    )

    return to_json_safe(
        {
            "ok": ok,
            "xyz_mm": [round(float(c), 6) for c in X_out.tolist()],
            "xyz_world_mm": [round(float(c), 6) for c in X_world.tolist()],
            "reprojection_rms_px": round(reproj_rms_px, 6) if math.isfinite(reproj_rms_px) else None,
            "per_view_error_px": [round(e, 6) if math.isfinite(e) else None for e in per_view_err],
            "ray_convergence_deg": round(max_conv_deg, 4),
            "all_views_in_front": all_in_front,
            "num_views": len(parsed),
            "canonical_frame_applied": T_world_to_can is not None,
        }
    )
