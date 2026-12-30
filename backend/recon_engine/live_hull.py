# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded capture-time incremental Visual Hull streaming manager (Project HyperMesh).

Lazily imports `tools.hypermesh_ml.visual_hull_preview.IncrementalVisualHullSession`
so Studio stays fully functional before or without the ML visual-hull module.
Protects 16 GB Apple Silicon hosts by capping grid resolution (`96` on `<= 16 GB`,
`128` on `>= 24 GB`), bounding worker concurrency (`<= 2` on `<= 16 GB`), evicting
idle/finished sessions, and deferring background carving whenever available RAM
drops below `3.0 GB`.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
from pathlib import Path
import time
from typing import Any, Callable, Dict, Optional, Tuple

import cv2
import numpy as np

from backend.recon_engine.ingest_pipeline import (
    _MIN_PRESTAGE_AVAILABLE_RAM_GB,
    get_host_resources,
    recommended_live_hull_grid_res,
    recommended_prestage_workers,
)
from backend.recon_engine.stream_transport import (
    LiveMeshBroadcaster,
    write_live_mesh_osmb,
    write_live_mesh_osmb_bytes,
)
from backend.security import ensure_within_dir

logger = logging.getLogger(__name__)

DEFAULT_LIVE_HULL_BOUNDS_MM: Tuple[Tuple[float, float, float], Tuple[float, float, float]] = (
    (-160.0, -160.0, 0.0),
    (160.0, 160.0, 260.0),
)

_MAX_DEPTH_SIDECAR_BYTES = 32 * 1024 * 1024
_AUTO_MASK_MAX_DIM = 320


def live_hull_config_for_preset(mat_preset: Optional[str]) -> Dict[str, Any]:
    """Return calibrated workspace bounds and mat radii (mm) for a given calibration mat preset."""
    key = str(mat_preset or "standard").strip().lower()
    if key == "xl_450":
        return {
            "bounds_mm": ((-210.0, -210.0, 0.0), (210.0, 210.0, 260.0)),
            "inner_r": 198.0,
            "outer_r": 230.0,
            "max_h": 260.0,
        }
    if key == "macro":
        return {
            "bounds_mm": ((-65.0, -65.0, 0.0), (65.0, 65.0, 130.0)),
            "inner_r": 46.0,
            "outer_r": 62.0,
            "max_h": 130.0,
        }
    return {
        "bounds_mm": ((-110.0, -110.0, 0.0), (110.0, 110.0, 200.0)),
        "inner_r": 82.0,
        "outer_r": 104.0,
        "max_h": 200.0,
    }


def _load_incremental_hull_cls() -> Optional[Any]:
    """Lazy-import `IncrementalVisualHullSession`; return None gracefully if unavailable."""
    try:
        from tools.hypermesh_ml.visual_hull_preview import IncrementalVisualHullSession  # type: ignore[attr-defined]
        return IncrementalVisualHullSession
    except (ImportError, AttributeError):
        return None


def extract_calibrated_pose_for_hull(
    frame_record: Dict[str, Any],
    *,
    mask_shape: Optional[Tuple[int, int]] = None,
) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Extract world-to-camera `(K, R, t)` in millimeters from a frame's analysis/pose record."""
    if not isinstance(frame_record, dict):
        return None
    analysis = frame_record.get("analysis") if isinstance(frame_record.get("analysis"), dict) else {}
    pose = analysis.get("pose") if isinstance(analysis.get("pose"), dict) else {}
    if not pose or pose.get("pose_valid") is False:
        return None

    r_mat: Optional[np.ndarray] = None
    t_vec: Optional[np.ndarray] = None

    if pose.get("T_mat_to_cam") is not None:
        t_mat = np.asarray(pose["T_mat_to_cam"], dtype=np.float64)
        if t_mat.shape == (4, 4) and np.all(np.isfinite(t_mat)):
            r_mat = t_mat[:3, :3]
            t_vec = t_mat[:3, 3]
    elif pose.get("R") is not None and (pose.get("t") is not None or pose.get("tvec_mm") is not None):
        r_cand = np.asarray(pose["R"], dtype=np.float64).reshape(3, 3)
        t_cand = np.asarray(pose.get("t") if pose.get("t") is not None else pose["tvec_mm"], dtype=np.float64).reshape(3)
        if np.all(np.isfinite(r_cand)) and np.all(np.isfinite(t_cand)):
            r_mat = r_cand
            t_vec = t_cand
    elif pose.get("rvec") is not None and (pose.get("tvec_mm") is not None or pose.get("tvec") is not None):
        rvec = np.asarray(pose["rvec"], dtype=np.float64).reshape(3, 1)
        t_cand = np.asarray(
            pose["tvec_mm"] if pose.get("tvec_mm") is not None else pose["tvec"],
            dtype=np.float64,
        ).reshape(3)
        if np.all(np.isfinite(rvec)) and np.all(np.isfinite(t_cand)):
            r_mat, _ = cv2.Rodrigues(rvec)
            t_vec = t_cand

    if r_mat is None or t_vec is None:
        return None

    k_mat: Optional[np.ndarray] = None
    if pose.get("K") is not None:
        k_cand = np.asarray(pose["K"], dtype=np.float64)
        if k_cand.shape == (3, 3) and np.all(np.isfinite(k_cand)):
            k_mat = k_cand.copy()
            if mask_shape is not None:
                mh, mw = int(mask_shape[0]), int(mask_shape[1])
                src_w, src_h = 0, 0
                raw_size = pose.get("image_size")
                if isinstance(raw_size, (list, tuple)) and len(raw_size) >= 2:
                    try:
                        src_w, src_h = int(raw_size[0]), int(raw_size[1])
                    except (TypeError, ValueError):
                        src_w, src_h = 0, 0
                if src_w <= 0 or src_h <= 0:
                    try:
                        src_w = int(pose.get("image_width") or analysis.get("width") or 0)
                        src_h = int(pose.get("image_height") or analysis.get("height") or 0)
                    except (TypeError, ValueError):
                        src_w, src_h = 0, 0
                if src_w > 0 and src_h > 0 and mw > 0 and mh > 0 and (mw != src_w or mh != src_h):
                    sx = float(mw) / float(src_w)
                    sy = float(mh) / float(src_h)
                    k_mat[0, :] *= sx
                    k_mat[1, :] *= sy
    if k_mat is None:
        h, w = mask_shape if mask_shape is not None else (
            int(pose.get("image_height") or 1080),
            int(pose.get("image_width") or 1440),
        )
        h = max(16, int(h))
        w = max(16, int(w))
        fx = float(pose.get("fx") or max(w, h) * 0.85)
        fy = float(pose.get("fy") or fx)
        cx = float(pose.get("cx") if pose.get("cx") is not None else (w * 0.5))
        cy = float(pose.get("cy") if pose.get("cy") is not None else (h * 0.5))
        k_mat = np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=np.float64)

    return k_mat, r_mat, t_vec


def _safe_contained_mask_path(session_dir: Path, candidate: Path) -> Optional[Path]:
    """Reject symlinks BEFORE resolving and enforce strict containment inside `session_dir`."""
    if session_dir.is_symlink() or candidate.is_symlink():
        return None
    try:
        resolved = ensure_within_dir(session_dir, candidate)
    except ValueError:
        return None
    if resolved.is_symlink() or not resolved.is_file():
        return None
    return resolved


def _load_foreground_mask(
    frame_record: Dict[str, Any],
    *,
    session_dir: Path,
    frame_path: Optional[Path] = None,
    explicit_mask: Optional[np.ndarray] = None,
) -> Optional[np.ndarray]:
    """Load a binary foreground mask from an explicit array, contained frame metadata, or sidecar `*_mask.png`."""
    if explicit_mask is not None:
        arr = np.asarray(explicit_mask)
        if arr.ndim == 2 and arr.size > 0:
            return (arr > 0).astype(np.uint8)
        return None

    mask_path: Optional[Path] = None
    raw_mp = frame_record.get("foreground_mask_path") or (
        (frame_record.get("analysis") or {}).get("foreground_mask_path")
    )
    if isinstance(raw_mp, str) and raw_mp.strip():
        raw_path = Path(raw_mp)
        cand = raw_path if raw_path.is_absolute() else (session_dir / raw_path)
        mask_path = _safe_contained_mask_path(session_dir, cand)
    if mask_path is None and frame_path is not None:
        sidecar = frame_path.with_name(f"{frame_path.stem}_mask.png")
        mask_path = _safe_contained_mask_path(session_dir, sidecar)
    if mask_path is None:
        return None
    img = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
    if img is None or img.size == 0:
        return None
    return (img > 127).astype(np.uint8)


def _orient_array_exif(arr: np.ndarray, ori: int) -> np.ndarray:
    if ori == 2:
        return np.fliplr(arr)
    if ori == 3:
        return np.rot90(arr, 2)
    if ori == 4:
        return np.flipud(arr)
    if ori == 5:
        return np.transpose(arr, (1, 0) + tuple(range(2, arr.ndim)))
    if ori == 6:
        return np.rot90(arr, -1)
    if ori == 7:
        return np.flipud(np.rot90(arr, 1))
    if ori == 8:
        return np.rot90(arr, 1)
    return arr


def _project_circle_mask(
    h: int,
    w: int,
    k_mat: np.ndarray,
    r_mat: np.ndarray,
    t_vec: np.ndarray,
    radius: float,
    z_values: Tuple[float, ...],
    *,
    segs: int = 48,
) -> np.ndarray:
    angles = np.linspace(0.0, 2.0 * math.pi, segs, endpoint=False, dtype=np.float64)
    pts_list = []
    for z_val in z_values:
        ring = np.stack(
            (radius * np.cos(angles), radius * np.sin(angles), np.full_like(angles, z_val)),
            axis=1,
        )
        pts_list.append(ring)
    pts_w = np.vstack(pts_list)
    pts_c = (pts_w @ r_mat.T) + t_vec[None, :]
    valid = pts_c[:, 2] > 1.0
    out = np.zeros((h, w), dtype=np.uint8)
    if int(np.sum(valid)) < 3:
        return out
    pts_v = pts_c[valid]
    proj = pts_v @ k_mat.T
    uv = proj[:, :2] / proj[:, 2:3]
    uv = np.clip(uv, -float(w * 2), float(w * 3))
    uv_i = np.rint(uv).astype(np.int32).reshape(-1, 1, 2)
    hull = cv2.convexHull(uv_i)
    cv2.fillConvexPoly(out, hull, 255)
    return out


def _postprocess_live_mask(raw_fg: np.ndarray, *, close_k: int = 5, dilate_k: int = 3) -> Optional[np.ndarray]:
    mask = (raw_fg > 0).astype(np.uint8) * 255
    if close_k >= 3:
        kern_c = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (close_k, close_k))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kern_c)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    filled = np.zeros_like(mask)
    cv2.drawContours(filled, contours, -1, 255, thickness=-1)
    if dilate_k >= 3:
        kern_d = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dilate_k, dilate_k))
        filled = cv2.dilate(filled, kern_d, iterations=1)
    fg_frac = float(np.count_nonzero(filled)) / float(max(1, filled.size))
    if not (0.008 <= fg_frac <= 0.90):
        return None
    return (filled > 127).astype(np.uint8)


def _extract_depth_sidecar_mask(
    frame_record: Dict[str, Any],
    *,
    session_dir: Path,
    frame_path: Path,
    mat_cfg: Dict[str, Any],
) -> Optional[np.ndarray]:
    depth_bin = _safe_contained_mask_path(session_dir, frame_path.with_name(f"{frame_path.stem}_depth.bin"))
    depth_json = _safe_contained_mask_path(session_dir, frame_path.with_name(f"{frame_path.stem}_depth.json"))
    if depth_bin is None or depth_json is None:
        return None
    try:
        if depth_json.stat().st_size > 128 * 1024 or depth_bin.stat().st_size > _MAX_DEPTH_SIDECAR_BYTES:
            return None
        meta = json.loads(depth_json.read_text(encoding="utf-8"))
        dw = int(meta.get("width") or 0)
        dh = int(meta.get("height") or 0)
        if dw < 8 or dh < 8 or depth_bin.stat().st_size != dw * dh * 4:
            return None
        z_m = np.fromfile(str(depth_bin), dtype="<f4")
        if z_m.size != dw * dh:
            return None
        ori_raw = meta.get("orientation")
        ori = int(ori_raw) if isinstance(ori_raw, (int, np.integer)) and not isinstance(ori_raw, bool) and 1 <= int(ori_raw) <= 8 else 1
        z_mm = _orient_array_exif(z_m.reshape(dh, dw).astype(np.float64) * 1000.0, ori)
    except Exception:
        return None

    eff_h, eff_w = z_mm.shape
    pose = extract_calibrated_pose_for_hull(frame_record, mask_shape=(eff_h, eff_w))
    if pose is None:
        return None
    k_mat, r_mat, t_vec = pose
    try:
        k_inv = np.linalg.inv(k_mat)
    except np.linalg.LinAlgError:
        return None

    uu, vv = np.meshgrid(np.arange(eff_w, dtype=np.float64), np.arange(eff_h, dtype=np.float64))
    rays_px = np.stack((uu, vv, np.ones_like(uu)), axis=-1).reshape(-1, 3)
    d_world = (rays_px @ k_inv.T) @ r_mat
    cam_c = -(r_mat.T @ t_vec)

    z_flat = z_mm.reshape(-1)
    finite_z = np.isfinite(z_flat) & (z_flat > 10.0) & (z_flat < 5000.0)
    if not np.any(finite_z):
        return None

    p_world = cam_c[None, :] + (z_flat[:, None] * d_world)
    r_world = np.hypot(p_world[:, 0], p_world[:, 1])
    inner_r = float(mat_cfg["inner_r"])
    max_h = float(mat_cfg["max_h"])

    dz = d_world[:, 2]
    plane_valid = dz < -1e-4
    z_plane_cam = np.where(plane_valid, -cam_c[2] / np.where(plane_valid, dz, -1.0), np.inf)
    above_plane = (~plane_valid) | ((z_plane_cam - z_flat) >= 8.0)

    fg_flat = (
        finite_z
        & (r_world <= inner_r * 1.05)
        & (p_world[:, 2] >= 5.0)
        & (p_world[:, 2] <= max_h + 20.0)
        & above_plane
    )
    return _postprocess_live_mask(fg_flat.reshape(eff_h, eff_w).astype(np.uint8), close_k=3, dilate_k=3)


def _extract_auto_grabcut_mask(
    frame_record: Dict[str, Any],
    *,
    session_dir: Path,
    frame_path: Optional[Path],
    thumb_path: Optional[Path],
    mat_cfg: Dict[str, Any],
) -> Optional[np.ndarray]:
    img_path: Optional[Path] = None
    if thumb_path is not None:
        img_path = _safe_contained_mask_path(session_dir, thumb_path)
    if img_path is None and frame_path is not None:
        img_path = _safe_contained_mask_path(session_dir, frame_path)
    if img_path is None:
        return None

    bgr = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
    if bgr is None or bgr.size == 0:
        return None
    ih, iw = bgr.shape[:2]
    scale = min(1.0, float(_AUTO_MASK_MAX_DIM) / float(max(ih, iw)))
    if scale < 1.0:
        bgr = cv2.resize(
            bgr,
            (max(16, int(round(iw * scale))), max(16, int(round(ih * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    h, w = bgr.shape[:2]
    pose = extract_calibrated_pose_for_hull(frame_record, mask_shape=(h, w))
    if pose is None:
        return None
    k_mat, r_mat, t_vec = pose

    inner_r = float(mat_cfg["inner_r"])
    outer_r = float(mat_cfg["outer_r"])
    max_h = float(mat_cfg["max_h"])

    cyl_mask = _project_circle_mask(h, w, k_mat, r_mat, t_vec, inner_r * 1.04, (0.0, max_h))
    if int(np.count_nonzero(cyl_mask)) < 24:
        return None
    platter_mask = _project_circle_mask(h, w, k_mat, r_mat, t_vec, inner_r, (0.0,))
    core_mask = _project_circle_mask(h, w, k_mat, r_mat, t_vec, inner_r * 0.72, (0.0,))
    ring_outer = _project_circle_mask(h, w, k_mat, r_mat, t_vec, outer_r * 1.06, (0.0,))
    ring_inner = _project_circle_mask(h, w, k_mat, r_mat, t_vec, inner_r * 0.92, (0.0,))
    marker_ring = (ring_outer > 0) & (ring_inner == 0)

    ann_outer = _project_circle_mask(h, w, k_mat, r_mat, t_vec, inner_r * 0.98, (0.0,))
    ann_inner = _project_circle_mask(h, w, k_mat, r_mat, t_vec, inner_r * 0.85, (0.0,))
    annulus_mask = (ann_outer > 0) & (ann_inner == 0)

    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    l_chan = lab[:, :, 0]
    gx = cv2.Sobel(l_chan, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(l_chan, cv2.CV_32F, 0, 1, ksize=3)
    grad = cv2.magnitude(gx, gy)

    ann_samples = lab[annulus_mask & (l_chan <= 175.0)]
    if len(ann_samples) < 12:
        ann_samples = lab[annulus_mask]
    has_platter_ref = len(ann_samples) >= 8
    if has_platter_ref:
        platter_med = np.median(ann_samples, axis=0)
        dist_lab = np.linalg.norm(lab - platter_med[None, None, :], axis=2)
    else:
        dist_lab = np.zeros((h, w), dtype=np.float32)

    gc_mask = np.full((h, w), cv2.GC_BGD, dtype=np.uint8)
    inside_cyl = cyl_mask > 0
    # A tall part can cover any of the platter, so nothing over it starts as certain background.
    # A missed pixel cuts a hole in the hull for good; an extra one is trimmed by the next views.
    gc_mask[inside_cyl] = cv2.GC_PR_FGD
    if has_platter_ref:
        bare_platter = inside_cyl & (platter_mask > 0) & (dist_lab < 18.0) & (grad < 28.0)
        gc_mask[bare_platter] = cv2.GC_PR_BGD
        gc_mask[inside_cyl & annulus_mask & (dist_lab < 22.0) & (grad < 32.0)] = cv2.GC_PR_BGD
        gc_mask[inside_cyl & (core_mask > 0) & ((dist_lab >= 24.0) | (grad >= 34.0))] = cv2.GC_FGD
    else:
        gc_mask[inside_cyl & (core_mask > 0) & (grad >= 32.0)] = cv2.GC_FGD
    # Clear bright white ArUco marker ring pixels that belong to the mat border
    gc_mask[marker_ring & (l_chan > 175.0)] = cv2.GC_BGD

    has_bg = bool(np.any((gc_mask == cv2.GC_BGD) | (gc_mask == cv2.GC_PR_BGD)))
    has_fg = bool(np.any((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)))
    if has_bg and has_fg:
        try:
            bgd_model = np.zeros((1, 65), np.float64)
            fgd_model = np.zeros((1, 65), np.float64)
            cv2.grabCut(bgr, gc_mask, None, bgd_model, fgd_model, 2, cv2.GC_INIT_WITH_MASK)
            raw_fg = ((gc_mask == cv2.GC_FGD) | (gc_mask == cv2.GC_PR_FGD)) & inside_cyl
            cleaned = _postprocess_live_mask(raw_fg.astype(np.uint8), close_k=5, dilate_k=3)
            if cleaned is not None:
                return cleaned
        except cv2.error:
            pass

    # Fallback: contrasting/textured pixels inside the projected 3D cylinder (excluding bright marker ring)
    if has_platter_ref:
        fallback_fg = inside_cyl & (~(marker_ring & (l_chan > 175.0))) & ((dist_lab >= 24.0) | (grad >= 34.0))
    else:
        fallback_fg = inside_cyl & (~(marker_ring & (l_chan > 175.0))) & (grad >= 34.0)
    return _postprocess_live_mask(fallback_fg.astype(np.uint8), close_k=5, dilate_k=3)


def _extract_live_foreground_mask(
    frame_record: Dict[str, Any],
    *,
    session_dir: Path,
    frame_path: Optional[Path] = None,
    thumb_path: Optional[Path] = None,
    mat_preset: Optional[str] = None,
) -> Optional[np.ndarray]:
    mat_cfg = live_hull_config_for_preset(mat_preset)
    if frame_path is not None:
        depth_mask = _extract_depth_sidecar_mask(
            frame_record,
            session_dir=session_dir,
            frame_path=frame_path,
            mat_cfg=mat_cfg,
        )
        if depth_mask is not None:
            return depth_mask
    return _extract_auto_grabcut_mask(
        frame_record,
        session_dir=session_dir,
        frame_path=frame_path,
        thumb_path=thumb_path,
        mat_cfg=mat_cfg,
    )
def _extract_mesh_tuple(raw_res: Any) -> Optional[Tuple[np.ndarray, np.ndarray, Optional[np.ndarray]]]:
    """Normalize mesh result from `IncrementalVisualHullSession` (`VisualHullResult`, dict, or tuple)."""
    if raw_res is None:
        return None
    if hasattr(raw_res, "vertices") and hasattr(raw_res, "faces"):
        verts = np.asarray(raw_res.vertices, dtype=np.float32)
        faces = np.asarray(raw_res.faces, dtype=np.uint32)
        bounds = getattr(raw_res, "bounds_mm", None)
        if bounds is not None:
            bounds = np.asarray(bounds, dtype=np.float32)
        return verts, faces, bounds
    if isinstance(raw_res, dict) and "vertices" in raw_res and "faces" in raw_res:
        verts = np.asarray(raw_res["vertices"], dtype=np.float32)
        faces = np.asarray(raw_res["faces"], dtype=np.uint32)
        bounds = raw_res.get("bounds_mm")
        return verts, faces, (np.asarray(bounds, dtype=np.float32) if bounds is not None else None)
    if isinstance(raw_res, tuple) and len(raw_res) >= 2:
        verts = np.asarray(raw_res[0], dtype=np.float32)
        faces = np.asarray(raw_res[1], dtype=np.uint32)
        bounds = np.asarray(raw_res[2], dtype=np.float32) if len(raw_res) >= 3 and raw_res[2] is not None else None
        return verts, faces, bounds
    return None


class LiveVisualHullManager:
    """Bounded per-session capture-time Visual Hull carver and live `OSMB` publisher.

    - Caps `grid_res=96` on `<= 16 GB` hosts, `128` on `>= 24 GB`.
    - Caps worker concurrency `<= 2` on `<= 16 GB` hosts.
    - Defers background carving when available RAM `< 3.0 GB`.
    - Publishes every `publish_every_n` valid views (default 3) via `stream_transport`
      (`stage="hull"`) so `#viewer3d` visibly materializes while the rig spins.
    - Evicts sessions on cancel, completion, clear-frames, or idle timeout.
    """

    def __init__(
        self,
        *,
        publish_every_n: int = 3,
        max_workers: Optional[int] = None,
        max_sessions: int = 4,
        idle_ttl_s: float = 600.0,
        host_ram_gb: Optional[float] = None,
        min_available_ram_gb: float = _MIN_PRESTAGE_AVAILABLE_RAM_GB,
        ram_probe_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        hull_cls_loader: Optional[Callable[[], Optional[Any]]] = None,
        default_bounds_mm: Tuple[Tuple[float, float, float], Tuple[float, float, float]] = DEFAULT_LIVE_HULL_BOUNDS_MM,
    ) -> None:
        self.publish_every_n = max(1, int(publish_every_n))
        self.host_ram_gb = host_ram_gb
        eff_workers = int(max_workers) if max_workers is not None else recommended_prestage_workers(host_ram_gb)
        self.max_workers = max(1, eff_workers)
        self.max_sessions = max(1, int(max_sessions))
        self.idle_ttl_s = max(10.0, float(idle_ttl_s))
        self.min_available_ram_gb = max(0.0, float(min_available_ram_gb))
        self.default_bounds_mm = default_bounds_mm
        self._ram_probe_fn = ram_probe_fn or get_host_resources
        self._hull_cls_loader = hull_cls_loader or _load_incremental_hull_cls
        self._sem = asyncio.Semaphore(self.max_workers)
        self._sessions: Dict[str, Dict[str, Any]] = {}
        self._tasks: Dict[str, set[asyncio.Task[Any]]] = {}
        self.deferred_low_ram_count: int = 0

    def grid_res_for_host(self) -> int:
        if self.host_ram_gb is not None:
            return recommended_live_hull_grid_res(self.host_ram_gb)
        try:
            info = self._ram_probe_fn() or {}
            total_mb = float(info.get("ram_total_mb") or 0.0)
            if total_mb > 0:
                return recommended_live_hull_grid_res(total_mb / 1024.0)
        except Exception:
            pass
        return recommended_live_hull_grid_res(None)

    def _has_sufficient_ram(self) -> bool:
        if self.min_available_ram_gb <= 0:
            return True
        try:
            info = self._ram_probe_fn() or {}
            avail_mb = float(info.get("ram_available_mb") or 0.0)
            total_mb = float(info.get("ram_total_mb") or 0.0)
            if total_mb > 0 and avail_mb > 0 and avail_mb < (self.min_available_ram_gb * 1024.0):
                return False
        except Exception:
            pass
        return True

    def evict_idle(self, now: Optional[float] = None) -> int:
        ts = time.monotonic() if now is None else float(now)
        stale = [
            sid
            for sid, st in list(self._sessions.items())
            if (ts - float(st.get("last_used") or 0.0)) > self.idle_ttl_s
        ]
        for sid in stale:
            self.evict(sid)
        return len(stale)

    def evict(self, session_id: str) -> bool:
        """Evict a session's in-memory visual hull grid and cancel queued carving tasks."""
        existed = session_id in self._sessions
        st = self._sessions.pop(session_id, None)
        if isinstance(st, dict):
            hull = st.get("hull")
            if hull is not None and hasattr(hull, "close"):
                try:
                    hull.close()
                except Exception:
                    pass
        tasks = self._tasks.pop(session_id, None)
        if tasks:
            for t in list(tasks):
                if not t.done():
                    t.cancel()
        return existed

    def active_session_ids(self) -> list[str]:
        return list(self._sessions.keys())

    def _get_or_create_session(
        self,
        session_id: str,
        hull_cls: Any,
        *,
        mat_preset: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = time.monotonic()
        self.evict_idle(now)
        existing = self._sessions.get(session_id)
        if existing is not None:
            existing["last_used"] = now
            return existing
        while len(self._sessions) >= self.max_sessions:
            oldest_sid = min(self._sessions.items(), key=lambda kv: float(kv[1].get("last_used") or 0.0))[0]
            self.evict(oldest_sid)

        bounds_mm = (
            live_hull_config_for_preset(mat_preset)["bounds_mm"]
            if mat_preset is not None
            else self.default_bounds_mm
        )
        grid_res = self.grid_res_for_host()
        try:
            sig = inspect.signature(hull_cls)
            init_kw: Dict[str, Any] = {}
            if "bounds_mm" in sig.parameters:
                init_kw["bounds_mm"] = bounds_mm
            if "grid_res" in sig.parameters:
                init_kw["grid_res"] = grid_res
            hull = hull_cls(**init_kw)
        except (TypeError, ValueError):
            hull = hull_cls(bounds_mm, grid_res=grid_res)

        entry = {
            "hull": hull,
            "grid_res": grid_res,
            "count": 0,
            "seq": 0,
            "last_used": now,
        }
        self._sessions[session_id] = entry
        return entry

    def _carve_and_maybe_publish_sync(
        self,
        session_id: str,
        session_dir: Path,
        frame_record: Dict[str, Any],
        *,
        frame_path: Optional[Path] = None,
        thumb_path: Optional[Path] = None,
        mat_preset: Optional[str] = None,
        explicit_mask: Optional[np.ndarray] = None,
        coverage_pct: float = 0.0,
    ) -> Optional[Any]:
        hull_cls = self._hull_cls_loader()
        if hull_cls is None:
            return None
        if not self._has_sufficient_ram():
            self.deferred_low_ram_count += 1
            logger.debug(
                "Deferring live visual hull carving for %s (available RAM < %.1f GB)",
                session_id,
                self.min_available_ram_gb,
            )
            return None

        mask = _load_foreground_mask(
            frame_record,
            session_dir=session_dir,
            frame_path=frame_path,
            explicit_mask=explicit_mask,
        )
        if mask is None:
            mask = _extract_live_foreground_mask(
                frame_record,
                session_dir=session_dir,
                frame_path=frame_path,
                thumb_path=thumb_path,
                mat_preset=mat_preset,
            )
        if mask is None:
            return None
        pose = extract_calibrated_pose_for_hull(frame_record, mask_shape=mask.shape[:2])
        if pose is None:
            return None
        k_mat, r_mat, t_vec = pose
        view_id = str(frame_record.get("id") or "")
        rig_pose = frame_record.get("rig_pose") if isinstance(frame_record.get("rig_pose"), dict) else {}

        entry = self._get_or_create_session(session_id, hull_cls, mat_preset=mat_preset)
        hull = entry["hull"]
        add_fn = getattr(hull, "add_view", None) or getattr(hull, "integrate_view", None)
        if add_fn is None:
            return None

        try:
            sig = inspect.signature(add_fn)
            params = sig.parameters
            opt_kw: Dict[str, Any] = {}
            if "view_id" in params:
                opt_kw["view_id"] = view_id
            if "arm_deg" in params and rig_pose.get("arm_deg") is not None:
                opt_kw["arm_deg"] = float(rig_pose["arm_deg"])
            if "turntable_deg" in params and rig_pose.get("turntable_deg") is not None:
                opt_kw["turntable_deg"] = float(rig_pose["turntable_deg"])
            if {"mask", "K", "R", "t"}.issubset(params.keys()):
                add_fn(mask=mask, K=k_mat, R=r_mat, t=t_vec, **opt_kw)
            else:
                add_fn(mask, k_mat, r_mat, t_vec, **opt_kw)
        except Exception as exc:
            logger.debug("Live hull add_view skipped for %s/%s: %s", session_id, view_id, exc)
            return None

        entry["count"] = int(entry["count"]) + 1
        entry["last_used"] = time.monotonic()
        if (entry["count"] % self.publish_every_n) != 0:
            return None

        extract_fn = getattr(hull, "extract_mesh", None) or getattr(hull, "extract_osmb", None) or getattr(hull, "carve", None)
        if extract_fn is None:
            return None
        raw_res = extract_fn()
        if isinstance(raw_res, (bytes, bytearray)):
            try:
                next_seq = int(entry["seq"]) + 1
                meta = write_live_mesh_osmb_bytes(
                    session_dir,
                    bytes(raw_res),
                    session_id=session_id,
                    seq=next_seq,
                    stage="hull",
                    coverage_pct=coverage_pct,
                    frames_integrated=entry["count"],
                )
                entry["seq"] = next_seq
                return meta
            except ValueError as exc:
                logger.debug("Live hull OSMB bytes rejected for %s: %s", session_id, exc)
                return None

        mesh_tuple = _extract_mesh_tuple(raw_res)
        if mesh_tuple is None:
            return None
        verts, faces, bounds = mesh_tuple
        if len(verts) < 3 or len(faces) < 1:
            return None

        entry["seq"] = int(entry["seq"]) + 1
        meta = write_live_mesh_osmb(
            session_dir,
            verts,
            faces,
            orig_bounds=bounds,
            session_id=session_id,
            seq=entry["seq"],
            stage="hull",
            coverage_pct=coverage_pct,
            frames_integrated=entry["count"],
        )
        return meta

    async def ingest_frame_now(
        self,
        session_id: str,
        session_dir: Path,
        frame_record: Dict[str, Any],
        *,
        frame_path: Optional[Path] = None,
        thumb_path: Optional[Path] = None,
        mat_preset: Optional[str] = None,
        explicit_mask: Optional[np.ndarray] = None,
        coverage_pct: float = 0.0,
        broadcaster: Optional[LiveMeshBroadcaster] = None,
    ) -> Optional[Any]:
        """Run bounded visual-hull update and emit `live_mesh_updated` (`stage='hull'`) when due."""
        async with self._sem:
            meta = await asyncio.to_thread(
                self._carve_and_maybe_publish_sync,
                session_id,
                session_dir,
                frame_record,
                frame_path=frame_path,
                thumb_path=thumb_path,
                mat_preset=mat_preset,
                explicit_mask=explicit_mask,
                coverage_pct=coverage_pct,
            )
        if meta is not None and broadcaster is not None:
            broadcaster.emit(meta)
        return meta

    def schedule_frame(
        self,
        session_id: str,
        session_dir: Path,
        frame_record: Dict[str, Any],
        *,
        frame_path: Optional[Path] = None,
        thumb_path: Optional[Path] = None,
        mat_preset: Optional[str] = None,
        explicit_mask: Optional[np.ndarray] = None,
        coverage_pct: float = 0.0,
        broadcaster: Optional[LiveMeshBroadcaster] = None,
    ) -> Optional[asyncio.Task[Any]]:
        """Non-blocking capture-time live hull scheduling with RAM pressure deferral."""
        if self._hull_cls_loader() is None:
            return None
        if not self._has_sufficient_ram():
            self.deferred_low_ram_count += 1
            return None
        pending = self._tasks.setdefault(session_id, set())
        if len(pending) >= 16:
            return None

        async def _run() -> None:
            try:
                await self.ingest_frame_now(
                    session_id,
                    session_dir,
                    frame_record,
                    frame_path=frame_path,
                    thumb_path=thumb_path,
                    mat_preset=mat_preset,
                    explicit_mask=explicit_mask,
                    coverage_pct=coverage_pct,
                    broadcaster=broadcaster,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Live hull task skipped for %s: %s", session_id, exc)

        task = asyncio.create_task(_run())
        pending.add(task)
        task.add_done_callback(lambda t: pending.discard(t))
        return task

    async def drain(self, session_id: str, *, timeout: float = 5.0) -> int:
        pending = list(self._tasks.get(session_id) or ())
        if not pending:
            return 0
        try:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        return len(pending)
