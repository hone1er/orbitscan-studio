# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic pre-scan optics, framing, focus-sweep, torch, and calibration CV engine.

Pure OpenCV + NumPy computer-vision and optics analysis module (zero FastAPI imports)
for AI-Assisted Mesh Scan Setup. Reuses `backend.vision_pipeline` and
`backend.calibration_mat` ArUco layout helpers where appropriate.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np

from backend.calibration_mat import PRESETS, PresetName
from backend.vision_pipeline import (
    _cached_mat_layout,
    _detect_markers_with_polarity,
    _get_aruco_detector,
)

DEFAULT_AVAILABLE_ZOOMS: Tuple[float, ...] = (0.5, 1.0, 1.5, 2.0, 3.0)
DEFAULT_MIN_ZOOM: float = 0.5
DEFAULT_MAX_ZOOM: float = 5.0
MIN_SUPPORTED_ZOOM: float = 0.5
MAX_SUPPORTED_ZOOM: float = 8.0

_IPHONE_FOCAL_LENGTHS_35MM: Dict[float, float] = {
    0.5: 13.0,
    1.0: 24.0,
    1.5: 35.0,
    2.0: 48.0,
    3.0: 77.0,
    4.0: 96.0,
    5.0: 120.0,
}


def _finite_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        out = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def _default_focal_length_mm(zoom: float) -> float:
    rounded = round(float(zoom), 2)
    if rounded in _IPHONE_FOCAL_LENGTHS_35MM:
        return _IPHONE_FOCAL_LENGTHS_35MM[rounded]
    return round(24.0 * rounded, 1)


def _floor_to_step(val: float, step: float) -> float:
    s = max(1e-4, float(step))
    return round(math.floor((float(val) / s) + 1e-9) * s, 4)


def _normalize_zoom_list(raw_zooms: Any) -> List[float]:
    if not isinstance(raw_zooms, (list, tuple)):
        return []
    cleaned: List[float] = []
    for item in raw_zooms:
        fv = _finite_float(item)
        if fv is None or fv <= 0.0:
            continue
        clamped = round(max(MIN_SUPPORTED_ZOOM, min(MAX_SUPPORTED_ZOOM, fv)), 2)
        cleaned.append(clamped)
    return sorted(set(cleaned))


def normalize_camera_capabilities(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Normalize reported iPhone camera zoom steps, continuous bounds, and hardware capabilities."""
    data = raw if isinstance(raw, dict) else {}

    raw_zooms = data.get("available_zooms")
    if raw_zooms is None:
        raw_zooms = data.get("zoom_stops")
    custom_zooms = _normalize_zoom_list(raw_zooms)
    has_custom_zooms = len(custom_zooms) > 0

    raw_min = _finite_float(data.get("min_zoom"))
    if raw_min is None:
        raw_min = _finite_float(data.get("min_zoom_factor"))
    raw_max = _finite_float(data.get("max_zoom"))
    if raw_max is None:
        raw_max = _finite_float(data.get("max_zoom_factor"))

    if raw_min is not None:
        min_zoom = round(max(MIN_SUPPORTED_ZOOM, min(MAX_SUPPORTED_ZOOM, raw_min)), 2)
    elif has_custom_zooms:
        min_zoom = min(custom_zooms)
    else:
        min_zoom = DEFAULT_MIN_ZOOM

    if raw_max is not None:
        max_zoom = round(max(MIN_SUPPORTED_ZOOM, min(MAX_SUPPORTED_ZOOM, raw_max)), 2)
    elif has_custom_zooms:
        max_zoom = max(max(custom_zooms), min_zoom)
    else:
        max_zoom = DEFAULT_MAX_ZOOM

    if max_zoom < min_zoom:
        min_zoom, max_zoom = max_zoom, min_zoom

    base_zooms = custom_zooms if has_custom_zooms else list(DEFAULT_AVAILABLE_ZOOMS)
    available_zooms = [z for z in base_zooms if min_zoom - 1e-6 <= z <= max_zoom + 1e-6]
    if not available_zooms:
        available_zooms = sorted({min_zoom, max_zoom})

    raw_manual_focus = data.get("supports_manual_focus")
    if raw_manual_focus is None:
        raw_manual_focus = data.get("focus_supported")
    supports_manual_focus = True if raw_manual_focus is None else bool(raw_manual_focus)

    raw_torch = data.get("supports_torch")
    if raw_torch is None:
        raw_torch = data.get("torch_available")
    supports_torch = True if raw_torch is None else bool(raw_torch)

    raw_ev = data.get("exposure_bias_supported")
    exposure_bias_supported = True if raw_ev is None else bool(raw_ev)

    focal_lengths_mm: Dict[str, float] = {}
    raw_focals = data.get("focal_lengths_mm")
    if isinstance(raw_focals, dict):
        for k, v in raw_focals.items():
            fv = _finite_float(v)
            if fv is not None and fv > 0.0:
                focal_lengths_mm[str(k).strip()] = round(fv, 2)
    elif isinstance(raw_focals, (list, tuple)):
        valid_f = [round(fv, 2) for item in raw_focals if (fv := _finite_float(item)) is not None and fv > 0.0]
        if len(valid_f) == len(available_zooms):
            for z, f_mm in zip(available_zooms, valid_f, strict=True):
                focal_lengths_mm[f"{z:g}"] = f_mm
        else:
            for idx, f_mm in enumerate(valid_f):
                focal_lengths_mm[str(idx)] = f_mm

    if not focal_lengths_mm:
        for z in available_zooms:
            focal_lengths_mm[f"{z:g}"] = _default_focal_length_mm(z)

    return {
        "available_zooms": available_zooms,
        "min_zoom": min_zoom,
        "max_zoom": max_zoom,
        "supports_manual_focus": supports_manual_focus,
        "supports_torch": supports_torch,
        "exposure_bias_supported": exposure_bias_supported,
        "focal_lengths_mm": focal_lengths_mm,
    }


def _coerce_rgb_uint8(image_rgb: np.ndarray) -> np.ndarray:
    if not isinstance(image_rgb, np.ndarray) or image_rgb.size == 0:
        raise ValueError("image_rgb must be a non-empty numpy ndarray")
    arr = image_rgb
    if arr.ndim == 2:
        arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2RGB)
    elif arr.ndim == 3 and arr.shape[2] == 4:
        arr = arr[:, :, :3]
    elif arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"image_rgb must have shape (H, W, 3), got {arr.shape}")
    if arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    return arr


def _resolve_mat_preset(mat_preset: str) -> PresetName:
    clean = str(mat_preset or "standard").strip().lower()
    if clean in PRESETS:
        return clean  # type: ignore[return-value]
    return "standard"


def _detect_platter_markers(
    gray: np.ndarray,
    mat_preset: str,
) -> Tuple[int, List[int], np.ndarray, Optional[np.ndarray]]:
    """Detect ArUco markers and return `(count, ids, marker_exclude_mask, enclosing_platter_mask)`."""
    h, w = gray.shape[:2]
    marker_mask = np.zeros((h, w), dtype=np.uint8)
    preset = _resolve_mat_preset(mat_preset)
    layout = _cached_mat_layout(preset, 1.0)
    detector = _get_aruco_detector(layout["dictionary"])

    corners, flat_ids, matched_layout, _polarity = _detect_markers_with_polarity(
        detector,
        gray,
        layout,
        printer_scale_factor=1.0,
        enable_clahe_fallback=True,
    )
    if not flat_ids:
        return 0, [], marker_mask, None

    markers_map = matched_layout.get("markers") or {}
    matched_ids: List[int] = []
    all_pts: List[np.ndarray] = []

    for c_arr, mid in zip(corners, flat_ids, strict=True):
        quad = np.asarray(c_arr, dtype=np.float32).reshape(4, 2)
        center = quad.mean(axis=0, keepdims=True)
        # Pad each marker polygon by 20% so black/white quiet zone never leaks into part mask.
        expanded = center + (quad - center) * 1.22
        poly = np.round(expanded).astype(np.int32)
        cv2.fillConvexPoly(marker_mask, poly, 255)
        if str(mid) in markers_map:
            matched_ids.append(int(mid))
            all_pts.append(quad)

    visible_count = len(matched_ids) if matched_ids else len(flat_ids)
    visible_ids = sorted(matched_ids) if matched_ids else sorted(int(m) for m in flat_ids)

    platter_mask: Optional[np.ndarray] = None
    pts_for_hull = all_pts if len(all_pts) >= 3 else [np.asarray(c, dtype=np.float32).reshape(4, 2) for c in corners]
    if len(pts_for_hull) >= 3:
        stacked = np.vstack(pts_for_hull).astype(np.float32)
        hull = cv2.convexHull(stacked)
        hull_area = float(cv2.contourArea(hull))
        bx, by, bw, bh = cv2.boundingRect(hull)
        frame_area = float(h * w)
        # Only constrain foreground to platter hull when markers actually span around the platter.
        if (
            hull_area >= 0.15 * frame_area
            and bw >= 0.35 * float(w)
            and bh >= 0.35 * float(h)
        ):
            platter_mask = np.zeros((h, w), dtype=np.uint8)
            cv2.fillConvexPoly(platter_mask, np.round(hull).astype(np.int32), 255)

    return visible_count, visible_ids, marker_mask, platter_mask


def _segment_foreground_object(
    rgb: np.ndarray,
    gray: np.ndarray,
    marker_mask: np.ndarray,
    platter_mask: Optional[np.ndarray],
) -> Tuple[bool, np.ndarray, Tuple[int, int, int, int], str]:
    """Segment foreground part silhouette using ArUco platter isolation or border-background Lab contrast."""
    h, w = rgb.shape[:2]
    frame_area = float(h * w)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)

    valid_region = np.full((h, w), 255, dtype=np.uint8)
    method = "foreground_contour"
    if platter_mask is not None:
        valid_region = platter_mask.copy()
        method = "aruco_platter"

    non_marker = cv2.bitwise_and(valid_region, cv2.bitwise_not(marker_mask))

    # Sample background color robustly from the perimeter ring of the valid region.
    bg_sample_mask = np.zeros((h, w), dtype=np.uint8)
    if platter_mask is not None:
        erode_k = max(5, int(round(min(h, w) * 0.08))) | 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (erode_k, erode_k))
        inner = cv2.erode(platter_mask, kernel)
        ring = cv2.subtract(platter_mask, inner)
        bg_sample_mask = cv2.bitwise_and(ring, non_marker)
    else:
        band_y = max(4, int(round(h * 0.06)))
        band_x = max(4, int(round(w * 0.06)))
        bg_sample_mask[:band_y, :] = 255
        bg_sample_mask[h - band_y :, :] = 255
        bg_sample_mask[:, :band_x] = 255
        bg_sample_mask[:, w - band_x :] = 255
        bg_sample_mask = cv2.bitwise_and(bg_sample_mask, non_marker)

    bg_pixels = lab[bg_sample_mask > 0]
    if len(bg_pixels) < 32:
        bg_pixels = lab[non_marker > 0]
    if len(bg_pixels) == 0:
        return False, np.zeros((h, w), dtype=np.uint8), (0, 0, 0, 0), "none"

    bg_lab = np.median(bg_pixels, axis=0)
    diff = lab - bg_lab[None, None, :]
    delta_e = np.sqrt(
        diff[:, :, 0] ** 2
        + 1.25 * (diff[:, :, 1] ** 2)
        + 1.25 * (diff[:, :, 2] ** 2)
    )

    bg_deltas = delta_e[bg_sample_mask > 0] if int(np.count_nonzero(bg_sample_mask)) >= 32 else delta_e[non_marker > 0]
    bg_med = float(np.median(bg_deltas))
    bg_mad = float(np.median(np.abs(bg_deltas - bg_med)))
    adaptive_thresh = max(12.0, bg_med + max(4.0 * bg_mad, 11.0))

    fg_bin = ((delta_e > adaptive_thresh) & (non_marker > 0)).astype(np.uint8) * 255

    # Clean isolated speckles while preserving crisp object edges.
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    fg_bin = cv2.morphologyEx(fg_bin, cv2.MORPH_OPEN, k_open)
    close_sz = max(5, min(15, int(round(min(h, w) * 0.025)) | 1))
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (close_sz, close_sz))
    fg_closed = cv2.morphologyEx(fg_bin, cv2.MORPH_CLOSE, k_close)
    fg_closed = cv2.bitwise_and(fg_closed, non_marker)

    contours, _ = cv2.findContours(fg_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    min_area = max(36.0, 0.0035 * frame_area)
    max_area = 0.94 * frame_area
    img_cx, img_cy = w * 0.5, h * 0.5
    max_dist = math.hypot(img_cx, img_cy)

    scored: List[Tuple[float, float, np.ndarray, Tuple[int, int, int, int]]] = []
    for cnt in contours:
        area = float(cv2.contourArea(cnt))
        if area < min_area or area > max_area:
            continue
        x, y, bw, bh = cv2.boundingRect(cnt)
        cx = x + bw * 0.5
        cy = y + bh * 0.5
        dist_norm = math.hypot(cx - img_cx, cy - img_cy) / max(max_dist, 1.0)
        # Center-weighted score favors the turntable subject over corner table artifacts.
        score = area * (1.0 - 0.45 * min(1.0, dist_norm))
        scored.append((score, area, cnt, (x, y, x + bw, y + bh)))

    # Edge-energy fallback when a same-color textured part blends into a matching platter.
    if not scored:
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        mag = cv2.magnitude(gx, gy)
        mag_valid = mag[non_marker > 0]
        if len(mag_valid) > 0:
            edge_thresh = max(28.0, float(np.percentile(mag_valid, 92)))
            edge_bin = ((mag > edge_thresh) & (non_marker > 0)).astype(np.uint8) * 255
            k_ec = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (close_sz, close_sz))
            edge_bin = cv2.morphologyEx(edge_bin, cv2.MORPH_CLOSE, k_ec)
            e_contours, _ = cv2.findContours(edge_bin, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in e_contours:
                area = float(cv2.contourArea(cnt))
                if area < min_area or area > max_area:
                    continue
                x, y, bw, bh = cv2.boundingRect(cnt)
                cx = x + bw * 0.5
                cy = y + bh * 0.5
                dist_norm = math.hypot(cx - img_cx, cy - img_cy) / max(max_dist, 1.0)
                score = area * (1.0 - 0.45 * min(1.0, dist_norm))
                scored.append((score, area, cnt, (x, y, x + bw, y + bh)))

    if not scored:
        return False, np.zeros((h, w), dtype=np.uint8), (0, 0, 0, 0), "none"

    scored.sort(key=lambda item: item[0], reverse=True)
    primary_score, primary_area, primary_cnt, primary_box = scored[0]

    # Build filled external-contour mask so interior specular highlights stay inside the object ROI.
    obj_mask = np.zeros((h, w), dtype=np.uint8)
    selected_boxes = [primary_box]
    cv2.drawContours(obj_mask, [primary_cnt], -1, 255, thickness=cv2.FILLED)

    # Merge nearby significant secondary components (e.g. a part visually split by a bright reflection).
    gap_tol = max(12, int(round(min(h, w) * 0.06)))
    px0, py0, px1, py1 = primary_box
    for _score, area, cnt, (bx0, by0, bx1, by1) in scored[1:]:
        if area < 0.12 * primary_area:
            continue
        near_primary = (
            bx0 <= px1 + gap_tol
            and bx1 >= px0 - gap_tol
            and by0 <= py1 + gap_tol
            and by1 >= py0 - gap_tol
        )
        if near_primary:
            cv2.drawContours(obj_mask, [cnt], -1, 255, thickness=cv2.FILLED)
            selected_boxes.append((bx0, by0, bx1, by1))

    # Recompute exact tight pixel bbox from the final filled mask.
    ys, xs = np.nonzero(obj_mask)
    if len(xs) == 0 or len(ys) == 0:
        return False, obj_mask, (0, 0, 0, 0), "none"
    x0 = int(xs.min())
    y0 = int(ys.min())
    x1 = int(xs.max()) + 1
    y1 = int(ys.max()) + 1
    return True, obj_mask, (x0, y0, x1, y1), method


def _compute_roi_sharpness(gray: np.ndarray, roi_box: Tuple[int, int, int, int]) -> Tuple[float, float]:
    """Compute Laplacian variance and 95th-percentile tile variance inside `roi_box`."""
    h, w = gray.shape[:2]
    x0, y0, x1, y1 = roi_box
    pad_x = max(2, int(round((x1 - x0) * 0.04)))
    pad_y = max(2, int(round((y1 - y0) * 0.04)))
    rx0 = max(0, x0 - pad_x)
    ry0 = max(0, y0 - pad_y)
    rx1 = min(w, x1 + pad_x)
    ry1 = min(h, y1 + pad_y)

    lap = cv2.Laplacian(gray, cv2.CV_32F)
    roi_lap = lap[ry0:ry1, rx0:rx1]
    if roi_lap.size < 4:
        _, std_g = cv2.meanStdDev(lap)
        val = round(float(std_g[0, 0] * std_g[0, 0]), 2)
        return val, val

    _, std_roi = cv2.meanStdDev(roi_lap)
    roi_sharpness = float(std_roi[0, 0] * std_roi[0, 0])

    rh, rw = roi_lap.shape[:2]
    grid = 8 if min(rh, rw) >= 32 else (4 if min(rh, rw) >= 16 else 0)
    if grid > 0:
        th = rh // grid
        tw = rw // grid
        cropped = roi_lap[: th * grid, : tw * grid]
        tile_vars = cropped.reshape(grid, th, grid, tw).var(axis=(1, 3))
        edge_p95 = float(np.percentile(tile_vars, 95))
    else:
        edge_p95 = roi_sharpness

    return round(roi_sharpness, 2), round(edge_p95, 2)


def analyze_prescan_probe(
    image_rgb: np.ndarray,
    *,
    zoom_factor: float = 1.0,
    arm_deg: Optional[float] = None,
    turntable_deg: Optional[float] = None,
    mat_preset: str = "standard",
    focus_position: Optional[Union[str, float]] = None,
    torch: bool = False,
    ev_bias: float = 0.0,
) -> Dict[str, Any]:
    """Analyze a single pre-scan probe frame for framing, sharpness, exposure/glare, torch, and ArUco lock."""
    rgb_full = _coerce_rgb_uint8(image_rgb)
    orig_h, orig_w = rgb_full.shape[:2]

    zf = _finite_float(zoom_factor)
    if zf is None or zf <= 0.0:
        raise ValueError("zoom_factor must be a positive finite number")
    zf = round(zf, 4)

    ev = _finite_float(ev_bias)
    ev = round(max(-2.0, min(2.0, ev if ev is not None else 0.0)), 3)

    # Standardize working image to <=1024 px max dim for resolution-independent sharpness & speed.
    scale = min(1.0, 1024.0 / float(max(orig_w, orig_h)))
    if scale < 1.0:
        work_w = max(1, int(round(orig_w * scale)))
        work_h = max(1, int(round(orig_h * scale)))
        rgb = cv2.resize(rgb_full, (work_w, work_h), interpolation=cv2.INTER_AREA)
    else:
        rgb = rgb_full
        work_h, work_w = orig_h, orig_w

    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    aruco_count, aruco_ids, marker_mask, platter_mask = _detect_platter_markers(gray, mat_preset)
    object_found, obj_mask, pixel_bbox, seg_method = _segment_foreground_object(
        rgb, gray, marker_mask, platter_mask
    )

    if object_found:
        px0, py0, px1, py1 = pixel_bbox
        x0 = max(0.0, min(1.0, px0 / float(work_w)))
        y0 = max(0.0, min(1.0, py0 / float(work_h)))
        x1 = max(0.0, min(1.0, px1 / float(work_w)))
        y1 = max(0.0, min(1.0, py1 / float(work_h)))
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        width_frac = max(0.0, x1 - x0)
        height_frac = max(0.0, y1 - y0)
        part_fill_pct = round(max(width_frac, height_frac) * 100.0, 2)
        part_area_pct = round((float(np.count_nonzero(obj_mask)) / float(work_w * work_h)) * 100.0, 2)
        edge_margins = {
            "left": round(x0, 4),
            "right": round(1.0 - x1, 4),
            "top": round(y0, 4),
            "bottom": round(1.0 - y1, 4),
        }
        min_edge_margin = round(min(edge_margins.values()), 4)
        in_frame = bool(min_edge_margin >= 0.03)
        clipped_edges = [edge for edge in ("left", "right", "top", "bottom") if edge_margins[edge] < 0.03]
        bbox: Optional[List[float]] = [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]
        center: Optional[List[float]] = [round(cx, 4), round(cy, 4)]
        sharp_roi = pixel_bbox
    else:
        x0 = y0 = x1 = y1 = 0.0
        width_frac = 0.0
        height_frac = 0.0
        part_fill_pct = 0.0
        part_area_pct = 0.0
        edge_margins = {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0}
        min_edge_margin = 0.0
        in_frame = False
        clipped_edges = []
        bbox = None
        center = None
        sharp_roi = (
            int(round(work_w * 0.25)),
            int(round(work_h * 0.25)),
            max(int(round(work_w * 0.75)), int(round(work_w * 0.25)) + 1),
            max(int(round(work_h * 0.75)), int(round(work_h * 0.25)) + 1),
        )

    roi_sharpness, edge_p95_sharpness = _compute_roi_sharpness(gray, sharp_roi)

    # Exposure & glare metrics evaluated on foreground object pixels (or center ROI if no object found).
    if object_found and int(np.count_nonzero(obj_mask)) >= 32:
        sel_mask = obj_mask > 0
        roi_gray_vals = gray[sel_mask]
        roi_rgb_vals = rgb[sel_mask]
    else:
        rx0, ry0, rx1, ry1 = sharp_roi
        roi_gray_vals = gray[ry0:ry1, rx0:rx1].reshape(-1)
        roi_rgb_vals = rgb[ry0:ry1, rx0:rx1].reshape(-1, 3)

    n_pix = float(max(1, len(roi_gray_vals)))
    mean_luma = round(float(np.mean(roi_gray_vals)), 1)
    frame_mean_luma = round(float(np.mean(gray)), 1)
    shadow_clipped_pct = round(float(np.count_nonzero(roi_gray_vals <= 24)) * (100.0 / n_pix), 2)
    highlight_clipped_pct = round(float(np.count_nonzero(roi_gray_vals >= 245)) * (100.0 / n_pix), 2)
    specular_mask = (
        (roi_rgb_vals[:, 0] >= 252)
        & (roi_rgb_vals[:, 1] >= 252)
        & (roi_rgb_vals[:, 2] >= 252)
    )
    specular_glare_pct = round(float(np.count_nonzero(specular_mask)) * (100.0 / n_pix), 2)

    if specular_glare_pct >= 6.0 or highlight_clipped_pct >= 12.0:
        torch_recommended = False
        torch_reason = (
            f"Specular glare detected ({specular_glare_pct:.1f}% saturated, "
            f"{highlight_clipped_pct:.1f}% highlights); keep torch OFF to avoid glare blowout."
        )
    elif mean_luma < 80.0 or shadow_clipped_pct >= 18.0:
        torch_recommended = True
        torch_reason = (
            f"Dark/shadow-heavy subject (mean luma {mean_luma:.1f}, "
            f"shadow clip {shadow_clipped_pct:.1f}%) without glare; torch fill recommended."
        )
    elif mean_luma >= 145.0:
        torch_recommended = False
        torch_reason = f"Well-lit subject (mean luma {mean_luma:.1f}); torch OFF."
    else:
        torch_recommended = False
        torch_reason = f"Balanced exposure (mean luma {mean_luma:.1f}, glare {specular_glare_pct:.1f}%); torch OFF."

    parsed_focus: Optional[Union[str, float]] = focus_position
    if isinstance(focus_position, (int, float)) and not isinstance(focus_position, bool):
        parsed_focus = round(float(focus_position), 4) if math.isfinite(float(focus_position)) else None

    return {
        "object_found": object_found,
        "segmentation_method": seg_method,
        "image_size": [orig_w, orig_h],
        "zoom_factor": zf,
        "arm_deg": round(float(arm_deg), 2) if _finite_float(arm_deg) is not None else None,
        "turntable_deg": round(float(turntable_deg), 2) if _finite_float(turntable_deg) is not None else None,
        "mat_preset": _resolve_mat_preset(mat_preset),
        "focus_position": parsed_focus,
        "torch": bool(torch),
        "ev_bias": ev,
        "bbox": bbox,
        "center": center,
        "width_frac": round(width_frac, 4),
        "height_frac": round(height_frac, 4),
        "part_fill_pct": part_fill_pct,
        "part_area_pct": part_area_pct,
        "edge_margins": edge_margins,
        "min_edge_margin": min_edge_margin,
        "in_frame": in_frame,
        "clipped_edges": clipped_edges,
        "roi_sharpness": roi_sharpness,
        "edge_p95_sharpness": edge_p95_sharpness,
        "mean_luma": mean_luma,
        "frame_mean_luma": frame_mean_luma,
        "shadow_clipped_pct": shadow_clipped_pct,
        "highlight_clipped_pct": highlight_clipped_pct,
        "specular_glare_pct": specular_glare_pct,
        "torch_recommended": torch_recommended,
        "torch_reason": torch_reason,
        "aruco_markers_visible": int(aruco_count),
        "aruco_marker_ids": aruco_ids,
    }


def _extract_probe_geometry(probe: Dict[str, Any]) -> Optional[Tuple[float, float, float, float, float]]:
    """Extract `(probe_zoom, x0, y0, x1, y1)` from a probe dict, returning None if no valid object."""
    if not isinstance(probe, dict):
        return None
    if probe.get("object_found") is False:
        return None
    z_raw = _finite_float(probe.get("zoom_factor"))
    z_p = z_raw if (z_raw is not None and z_raw > 0.0) else 1.0

    bbox = probe.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        vals = [_finite_float(v) for v in bbox]
        if all(v is not None for v in vals):
            x0, y0, x1, y1 = float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3])  # type: ignore[arg-type]
            if x1 > x0 and y1 > y0:
                return z_p, x0, y0, x1, y1

    w_f = _finite_float(probe.get("width_frac"))
    h_f = _finite_float(probe.get("height_frac"))
    if w_f is not None and h_f is not None and w_f > 0.0 and h_f > 0.0:
        ctr = probe.get("center")
        if isinstance(ctr, (list, tuple)) and len(ctr) == 2:
            cx_v, cy_v = _finite_float(ctr[0]), _finite_float(ctr[1])
            cx = cx_v if cx_v is not None else 0.5
            cy = cy_v if cy_v is not None else 0.5
        else:
            cx, cy = 0.5, 0.5
        return z_p, cx - 0.5 * w_f, cy - 0.5 * h_f, cx + 0.5 * w_f, cy + 0.5 * h_f
    return None


def _evaluate_zoom_candidate(
    geoms: Sequence[Tuple[float, float, float, float, float]],
    target_zoom: float,
    *,
    min_edge_margin: float,
    max_fill_dim: float,
    is_continuous_solution: bool = False,
) -> Dict[str, Any]:
    max_w = 0.0
    max_h = 0.0
    min_margin = 1.0

    for z_p, x0, y0, x1, y1 in geoms:
        scale = float(target_zoom) / float(z_p)
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        half_w = 0.5 * (x1 - x0) * scale
        half_h = 0.5 * (y1 - y0) * scale
        proj_cx = 0.5 + (cx - 0.5) * scale
        proj_cy = 0.5 + (cy - 0.5) * scale

        px0 = proj_cx - half_w
        px1 = proj_cx + half_w
        py0 = proj_cy - half_h
        py1 = proj_cy + half_h

        w_proj = 2.0 * half_w
        h_proj = 2.0 * half_h
        margin = min(px0, 1.0 - px1, py0, 1.0 - py1)

        if w_proj > max_w:
            max_w = w_proj
        if h_proj > max_h:
            max_h = h_proj
        if margin < min_margin:
            min_margin = margin

    stays_in_frame = bool(min_margin >= min_edge_margin - 1e-6)
    within_fill = bool(max(max_w, max_h) <= max_fill_dim + 1e-6)
    return {
        "zoom_factor": round(float(target_zoom), 2),
        "predicted_max_width_frac": round(max_w, 4),
        "predicted_max_height_frac": round(max_h, 4),
        "predicted_min_margin": round(min_margin, 4),
        "stays_in_frame": stays_in_frame,
        "within_fill_limit": within_fill,
        "safe": bool(stays_in_frame and within_fill),
        "is_continuous_solution": bool(is_continuous_solution),
    }


def _optical_stop_diagnostics(zoom: float, optical_stops: Sequence[float]) -> Tuple[float, float, float]:
    stops = sorted(set(round(z, 2) for z in optical_stops if z > 0.0)) or [1.0]
    nearest = min(stops, key=lambda s: (abs(s - zoom), s))
    lower_or_eq = [s for s in stops if s <= zoom + 1e-6]
    active = max(lower_or_eq) if lower_or_eq else stops[0]
    digital_ratio = round(float(zoom) / float(active), 3)
    return round(nearest, 2), round(active, 2), digital_ratio


def recommend_best_zoom(
    probes: Sequence[Dict[str, Any]],
    *,
    candidate_zooms: Sequence[float] = (0.5, 1.0, 1.5, 2.0, 2.5, 3.0),
    min_zoom: Optional[float] = None,
    max_zoom: Optional[float] = None,
    min_edge_margin: float = 0.07,
    max_fill_dim: float = 0.84,
    zoom_step: float = 0.01,
    snap_to_optical_stops: bool = False,
) -> Dict[str, Any]:
    """Solve for the closest continuous safe zoom across multi-angle probes so the part stays in frame.

    Solves directly for the exact continuous maximum safe zoom across all elevation and turntable
    probes (floored to `zoom_step`, default `0.01` precision inside `[min_zoom, max_zoom]`) so
    the object remains `>= min_edge_margin` from all 4 frame borders and `<= max_fill_dim` in
    width/height. Set `snap_to_optical_stops=True` to restrict to discrete `candidate_zooms`.
    """
    stops = _normalize_zoom_list(list(candidate_zooms)) or list(DEFAULT_AVAILABLE_ZOOMS)
    lo_raw = _finite_float(min_zoom)
    hi_raw = _finite_float(max_zoom)
    lo_zoom = round(max(MIN_SUPPORTED_ZOOM, min(MAX_SUPPORTED_ZOOM, lo_raw)), 2) if lo_raw is not None else stops[0]
    hi_zoom = round(max(MIN_SUPPORTED_ZOOM, min(MAX_SUPPORTED_ZOOM, hi_raw)), 2) if hi_raw is not None else stops[-1]
    if hi_zoom < lo_zoom:
        lo_zoom, hi_zoom = hi_zoom, lo_zoom

    margin_req = max(0.0, min(0.45, float(min_edge_margin)))
    fill_req = max(0.1, min(1.0, float(max_fill_dim)))
    step = max(0.01, min(0.25, float(zoom_step)))

    # Filter out tiny glare-only fragment probes when valid non-glare object probes exist.
    valid_probes: List[Dict[str, Any]] = []
    non_glare_probes: List[Dict[str, Any]] = []
    for p in probes:
        if not isinstance(p, dict):
            continue
        valid_probes.append(p)
        area_pct = _finite_float(p.get("part_area_pct"))
        hi_pct = _finite_float(p.get("highlight_clipped_pct"))
        is_glare_frag = (area_pct is not None and area_pct < 2.0) and (hi_pct is not None and hi_pct > 25.0)
        if not is_glare_frag:
            non_glare_probes.append(p)
    filtered_probes = non_glare_probes if non_glare_probes else valid_probes

    geoms: List[Tuple[float, float, float, float, float]] = []
    clipped_near_1x = False
    for p in filtered_probes:
        g = _extract_probe_geometry(p)
        if g is not None:
            geoms.append(g)
            z_p = g[0]
            if z_p <= 1.05 and (
                p.get("in_frame") is False
                or bool(p.get("clipped_edges"))
                or p.get("edge_clipped") is True
            ):
                clipped_near_1x = True

    if not geoms:
        fallback_zoom = round(max(lo_zoom, min(hi_zoom, 1.0)), 2)
        nearest_stop, active_stop, digital_ratio = _optical_stop_diagnostics(fallback_zoom, stops)
        return {
            "recommended_zoom": fallback_zoom,
            "capture_profile": "close_2x_telephoto" if fallback_zoom >= 1.8 else "standard_rear_1x",
            "predicted_max_width_frac": 0.0,
            "predicted_max_height_frac": 0.0,
            "predicted_min_margin": 0.0,
            "stays_in_frame_across_range": False,
            "evaluated_candidates": [],
            "nearest_optical_stop": nearest_stop,
            "active_optical_stop": active_stop,
            "digital_zoom_ratio": digital_ratio,
            "reason": "No foreground object detected in pre-scan probes; defaulting to safe baseline zoom.",
        }

    # Exact closed-form maximum safe continuous zoom across every probe angle:
    # For each probe i with bbox [x0, y0, x1, y1] at zoom z_i:
    #   r_i = max(|cx - 0.5| + w/2, |cy - 0.5| + h/2) -> margin >= m  <=>  z <= z_i * (0.5 - m) / r_i
    #   d_i = max(w, h)                               -> dim <= F     <=>  z <= z_i * F / d_i
    max_safe_continuous = float("inf")
    limiting_factor = "max_zoom"
    for z_p, x0, y0, x1, y1 in geoms:
        w_p = x1 - x0
        h_p = y1 - y0
        cx = 0.5 * (x0 + x1)
        cy = 0.5 * (y0 + y1)
        radial_extent = max(abs(cx - 0.5) + 0.5 * w_p, abs(cy - 0.5) + 0.5 * h_p)
        max_dim = max(w_p, h_p)

        z_margin = z_p * ((0.5 - margin_req) / max(radial_extent, 1e-6))
        z_fill = z_p * (fill_req / max(max_dim, 1e-6))
        probe_limit = min(z_margin, z_fill)
        if probe_limit < max_safe_continuous:
            max_safe_continuous = probe_limit
            limiting_factor = "edge_margin" if z_margin <= z_fill else "max_fill_dim"

    floored_continuous = _floor_to_step(max_safe_continuous, step)
    continuous_zoom = round(max(lo_zoom, min(hi_zoom, floored_continuous)), 2)

    # On iPhones with an ultra-wide lens stop (e.g. 0.50x), legacy iOS remote zoom clamps
    # fractional values like 0.86x back to 1.0x wide. When backing out below 1.0x (or when
    # clipped at ~1.0x), snap cleanly to the ultra-wide stop while keeping >=1.0x strictly continuous.
    uw_stops = [round(z, 2) for z in stops if z <= 0.6 and z >= lo_zoom - 1e-6]
    if uw_stops and (continuous_zoom < 1.0 or clipped_near_1x):
        continuous_zoom = max(uw_stops)

    # Evaluate optical candidate stops plus the continuous solution.
    eval_zooms = sorted({round(z, 2) for z in stops if lo_zoom - 1e-6 <= z <= hi_zoom + 1e-6})
    if not eval_zooms:
        eval_zooms = [lo_zoom] if lo_zoom == hi_zoom else [lo_zoom, hi_zoom]

    evaluated: List[Dict[str, Any]] = [
        _evaluate_zoom_candidate(
            geoms,
            z,
            min_edge_margin=margin_req,
            max_fill_dim=fill_req,
            is_continuous_solution=(abs(z - continuous_zoom) < 1e-6),
        )
        for z in eval_zooms
    ]

    if snap_to_optical_stops:
        safe_stops = [ev for ev in evaluated if ev["safe"]]
        chosen = safe_stops[-1] if safe_stops else evaluated[0]
        rec_zoom = chosen["zoom_factor"]
    else:
        chosen = _evaluate_zoom_candidate(
            geoms,
            continuous_zoom,
            min_edge_margin=margin_req,
            max_fill_dim=fill_req,
            is_continuous_solution=True,
        )
        if not any(abs(ev["zoom_factor"] - continuous_zoom) < 1e-6 for ev in evaluated):
            evaluated.append(chosen)
            evaluated.sort(key=lambda item: item["zoom_factor"])
        rec_zoom = chosen["zoom_factor"]

    nearest_stop, active_stop, digital_ratio = _optical_stop_diagnostics(rec_zoom, stops)
    capture_profile = "close_2x_telephoto" if rec_zoom >= 1.8 else "standard_rear_1x"
    stays_in_frame = bool(chosen["safe"])

    if stays_in_frame:
        mode_label = "optical stop" if snap_to_optical_stops else "continuous fine zoom"
        reason = (
            f"Selected {rec_zoom:.2f}x ({mode_label}, limited by {limiting_factor}): "
            f"worst-case framing across {len(geoms)} probe(s) is "
            f"{chosen['predicted_max_width_frac'] * 100:.1f}% W × {chosen['predicted_max_height_frac'] * 100:.1f}% H "
            f"with min edge margin {chosen['predicted_min_margin'] * 100:.1f}% "
            f"(>= {margin_req * 100:.1f}% target; nearest optical stop {nearest_stop:g}x, "
            f"{digital_ratio:.2f}x relative crop)."
        )
    else:
        reason = (
            f"Object exceeds framing margin even at minimum allowed zoom {rec_zoom:.2f}x "
            f"(predicted min margin {chosen['predicted_min_margin'] * 100:.1f}%, "
            f"max fill {max(chosen['predicted_max_width_frac'], chosen['predicted_max_height_frac']) * 100:.1f}%); "
            f"consider moving camera farther or using ultra-wide zoom."
        )

    return {
        "recommended_zoom": rec_zoom,
        "capture_profile": capture_profile,
        "predicted_max_width_frac": chosen["predicted_max_width_frac"],
        "predicted_max_height_frac": chosen["predicted_max_height_frac"],
        "predicted_min_margin": chosen["predicted_min_margin"],
        "stays_in_frame_across_range": stays_in_frame,
        "evaluated_candidates": evaluated,
        "nearest_optical_stop": nearest_stop,
        "active_optical_stop": active_stop,
        "digital_zoom_ratio": digital_ratio,
        "reason": reason,
    }


def _build_centered_bracket_positions(center: float, half_spread: float = 0.14) -> List[float]:
    """Return 3 strictly ascending focus positions centered around `center`, clamped to `[0.05, 0.95]`."""
    lo_bound, hi_bound = 0.05, 0.95
    c = max(lo_bound, min(hi_bound, float(center)))
    d = max(0.05, min(0.20, float(half_spread)))

    p_near = max(lo_bound, c - d)
    p_far = min(hi_bound, c + d)
    p_mid = c

    # Ensure 3 distinct sorted positions even when peak focus sits near 0.05 or 0.95.
    if p_mid - p_near < 0.02:
        p_near = lo_bound
        p_mid = round(min(hi_bound - 0.04, lo_bound + max(0.05, d * 0.5)), 4)
        p_far = round(min(hi_bound, p_mid + max(0.05, d * 0.5)), 4)
    elif p_far - p_mid < 0.02:
        p_far = hi_bound
        p_mid = round(max(lo_bound + 0.04, hi_bound - max(0.05, d * 0.5)), 4)
        p_near = round(max(lo_bound, p_mid - max(0.05, d * 0.5)), 4)

    return [round(p_near, 3), round(p_mid, 3), round(p_far, 3)]


def evaluate_focus_sweep(
    focus_samples: Sequence[Dict[str, Any]],
    *,
    recommended_zoom: float = 1.0,
) -> Dict[str, Any]:
    """Select peak lens focus position and decide whether 3-plane focus bracketing is needed."""
    zoom_val = _finite_float(recommended_zoom)
    zoom_eff = zoom_val if (zoom_val is not None and zoom_val > 0.0) else 1.0
    close_zoom = zoom_eff >= 1.8

    parsed: List[Tuple[float, float, float]] = []
    for sample in focus_samples:
        if not isinstance(sample, dict):
            continue
        fpos = _finite_float(sample.get("focus_position"))
        if fpos is None or fpos < 0.0 or fpos > 1.0:
            continue
        sharp = _finite_float(sample.get("roi_sharpness"))
        if sharp is None:
            for alt_key in ("sharpness", "sharpness_center", "edge_p95_sharpness", "sharpness_global"):
                sharp = _finite_float(sample.get(alt_key))
                if sharp is not None:
                    break
        if sharp is None or sharp < 0.0:
            continue
        edge_s = _finite_float(sample.get("edge_p95_sharpness"))
        parsed.append((round(fpos, 4), float(sharp), float(edge_s if edge_s is not None else sharp)))

    if not parsed:
        if close_zoom:
            positions = _build_centered_bracket_positions(0.50, half_spread=0.14)
            return {
                "focus_mode": "auto",
                "focus_position": None,
                "focus_bracket_count": 3,
                "focus_bracket_positions": positions,
                "peak_sharpness": None,
                "sample_count": 0,
                "broad_curve": False,
                "reason": (
                    f"No valid focus sweep samples; using auto focus with 3-plane focus bracketing "
                    f"for close zoom ({zoom_eff:.2f}x)."
                ),
            }
        return {
            "focus_mode": "auto",
            "focus_position": None,
            "focus_bracket_count": 1,
            "focus_bracket_positions": [],
            "peak_sharpness": None,
            "sample_count": 0,
            "broad_curve": False,
            "reason": "No valid focus sweep samples; falling back to auto focus.",
        }

    # Aggregate duplicate focus positions by taking their mean sharpness for determinism.
    by_pos: Dict[float, Tuple[List[float], List[float]]] = {}
    for pos, sh, es in parsed:
        bucket = by_pos.setdefault(pos, ([], []))
        bucket[0].append(sh)
        bucket[1].append(es)

    ordered: List[Tuple[float, float, float]] = sorted(
        (pos, float(np.mean(shs)), float(np.mean(ess))) for pos, (shs, ess) in by_pos.items()
    )

    peak_pos, peak_sharp, _ = max(
        ordered,
        key=lambda item: (item[1], item[2], -abs(item[0] - 0.5)),
    )

    if peak_sharp <= 1e-6:
        positions = _build_centered_bracket_positions(0.50, half_spread=0.14) if close_zoom else []
        return {
            "focus_mode": "auto",
            "focus_position": None,
            "focus_bracket_count": 3 if close_zoom else 1,
            "focus_bracket_positions": positions,
            "peak_sharpness": 0.0,
            "sample_count": len(ordered),
            "broad_curve": False,
            "reason": "Focus sweep sharpness signal was flat/zero; falling back to auto focus.",
        }

    # Detect broad sharpness plateau (multi-depth part spanning multiple lens planes).
    high_positions = [pos for pos, sh, _ in ordered if sh >= 0.70 * peak_sharp]
    high_span = (max(high_positions) - min(high_positions)) if len(high_positions) >= 2 else 0.0
    broad_curve = bool(len(ordered) >= 3 and high_span >= 0.18)

    needs_bracketing = bool(close_zoom or broad_curve)
    if needs_bracketing:
        half_spread = max(0.10, min(0.18, round(high_span * 0.45, 3))) if broad_curve else 0.14
        bracket_positions = _build_centered_bracket_positions(peak_pos, half_spread=half_spread)
        triggers: List[str] = []
        if close_zoom:
            triggers.append(f"close zoom ({zoom_eff:.2f}x >= 1.8x)")
        if broad_curve:
            triggers.append(f"broad sharpness curve (span {high_span:.2f})")
        reason = (
            f"Peak sharpness ({peak_sharp:.1f}) at focus {peak_pos:.3f}; enabling 3-plane focus "
            f"bracketing {bracket_positions} due to {' and '.join(triggers)}."
        )
        return {
            "focus_mode": "manual",
            "focus_position": round(peak_pos, 3),
            "focus_bracket_count": 3,
            "focus_bracket_positions": bracket_positions,
            "peak_sharpness": round(peak_sharp, 2),
            "sample_count": len(ordered),
            "broad_curve": broad_curve,
            "reason": reason,
        }

    return {
        "focus_mode": "manual",
        "focus_position": round(peak_pos, 3),
        "focus_bracket_count": 1,
        "focus_bracket_positions": [],
        "peak_sharpness": round(peak_sharp, 2),
        "sample_count": len(ordered),
        "broad_curve": False,
        "reason": f"Peak sharpness ({peak_sharp:.1f}) at focus {peak_pos:.3f}; single focus plane sufficient.",
    }


def _probe_metric(probe: Dict[str, Any], key: str, default: float = 0.0) -> float:
    val = _finite_float(probe.get(key))
    return val if val is not None else default


def select_torch_setting(probes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Select torch, auto_torch, and EV bias from torch-off vs torch-on (or single-state) probes.

    Safety rule: never leaves torch ON if torch-on causes specular glare blowout.
    """
    valid_probes = [p for p in probes if isinstance(p, dict)]
    if not valid_probes:
        return {
            "torch": False,
            "auto_torch": False,
            "ev_bias": 0.0,
            "reason": "No probe frames provided; defaulting to torch OFF and 0.0 EV.",
        }

    torch_off = [p for p in valid_probes if not bool(p.get("torch"))]
    torch_on = [p for p in valid_probes if bool(p.get("torch"))]

    def _agg(group: Sequence[Dict[str, Any]]) -> Tuple[float, float, float, float]:
        luma = float(np.mean([_probe_metric(p, "mean_luma", 120.0) for p in group]))
        shadow = float(np.max([_probe_metric(p, "shadow_clipped_pct", 0.0) for p in group]))
        glare = float(np.max([_probe_metric(p, "specular_glare_pct", 0.0) for p in group]))
        hi = float(np.max([_probe_metric(p, "highlight_clipped_pct", 0.0) for p in group]))
        return luma, shadow, glare, hi

    if torch_off and torch_on:
        off_luma, off_shadow, off_glare, off_hi = _agg(torch_off)
        on_luma, on_shadow, on_glare, on_hi = _agg(torch_on)

        glare_blowout = (
            on_glare >= 6.0
            or on_hi >= 14.0
            or (on_glare - off_glare >= 3.5 and on_glare >= 4.0)
        )
        if glare_blowout:
            ev_bias = 0.0
            if off_glare >= 6.0 or off_hi >= 12.0:
                ev_bias = -0.5
            elif off_luma < 75.0 and off_glare < 2.0:
                ev_bias = 0.5
            return {
                "torch": False,
                "auto_torch": False,
                "ev_bias": round(ev_bias, 2),
                "reason": (
                    f"Torch ON caused specular glare blowout (glare {on_glare:.1f}% vs {off_glare:.1f}% off, "
                    f"highlights {on_hi:.1f}%); keeping torch OFF (EV {ev_bias:+.1f})."
                ),
            }

        off_was_dark = off_luma < 90.0 or off_shadow >= 15.0
        luma_gain = on_luma - off_luma
        shadow_drop = off_shadow - on_shadow
        if off_was_dark and (luma_gain >= 10.0 or shadow_drop >= 5.0):
            ev_bias = -0.3 if on_luma > 195.0 else (0.3 if on_luma < 75.0 else 0.0)
            return {
                "torch": True,
                "auto_torch": False,
                "ev_bias": round(ev_bias, 2),
                "reason": (
                    f"Torch ON improved dark subject exposure (luma {off_luma:.1f} -> {on_luma:.1f}, "
                    f"shadow clip {off_shadow:.1f}% -> {on_shadow:.1f}%) with low glare ({on_glare:.1f}%)."
                ),
            }

        ev_bias = -0.3 if (off_luma > 205.0 or off_hi >= 12.0) else (0.3 if off_luma < 75.0 else 0.0)
        return {
            "torch": False,
            "auto_torch": False,
            "ev_bias": round(ev_bias, 2),
            "reason": (
                f"Ambient lighting already sufficient (off luma {off_luma:.1f} vs on {on_luma:.1f}); "
                f"keeping torch OFF."
            ),
        }

    if torch_on:
        on_luma, on_shadow, on_glare, on_hi = _agg(torch_on)
        if on_glare >= 6.0 or on_hi >= 14.0:
            ev_bias = -0.3 if on_luma > 180.0 else 0.0
            return {
                "torch": False,
                "auto_torch": False,
                "ev_bias": round(ev_bias, 2),
                "reason": (
                    f"Torch-on probe showed specular glare blowout ({on_glare:.1f}% glare, "
                    f"{on_hi:.1f}% highlights); disabling torch."
                ),
            }
        if on_luma > 205.0:
            return {
                "torch": False,
                "auto_torch": False,
                "ev_bias": -0.3,
                "reason": f"Torch-on probe is over-bright (luma {on_luma:.1f}); disabling torch.",
            }
        ev_bias = 0.3 if (on_luma < 75.0 or on_shadow >= 20.0) else 0.0
        return {
            "torch": True,
            "auto_torch": False,
            "ev_bias": round(ev_bias, 2),
            "reason": f"Torch-on probe cleanly exposed (luma {on_luma:.1f}, glare {on_glare:.1f}%); keeping torch ON.",
        }

    # Only torch-off probes available.
    off_luma, off_shadow, off_glare, off_hi = _agg(torch_off)
    if off_glare >= 6.0 or off_hi >= 12.0:
        return {
            "torch": False,
            "auto_torch": False,
            "ev_bias": -0.5,
            "reason": (
                f"Specular glare already present ({off_glare:.1f}% glare, {off_hi:.1f}% highlights); "
                f"keeping torch OFF and trimming EV -0.5."
            ),
        }
    if off_luma < 80.0 or off_shadow >= 18.0:
        ev_bias = 0.3 if off_luma < 45.0 else 0.0
        return {
            "torch": True,
            "auto_torch": False,
            "ev_bias": round(ev_bias, 2),
            "reason": (
                f"Dark/shadow-heavy probes (mean luma {off_luma:.1f}, max shadow clip {off_shadow:.1f}%) "
                f"with low glare ({off_glare:.1f}%); enabling torch."
            ),
        }

    # Mixed elevations: dark only at some angles -> enable elevation-gated auto_torch.
    if any(bool(p.get("torch_recommended")) for p in torch_off):
        return {
            "torch": False,
            "auto_torch": True,
            "ev_bias": 0.0,
            "reason": "Some probe angles show shadows while overall ambient light is moderate; enabling auto_torch.",
        }

    ev_bias = -0.3 if off_luma > 205.0 else 0.0
    return {
        "torch": False,
        "auto_torch": False,
        "ev_bias": round(ev_bias, 2),
        "reason": f"Balanced ambient exposure (mean luma {off_luma:.1f}, glare {off_glare:.1f}%); torch OFF.",
    }


def _is_valid_rig_calibration_obj(cal: Any) -> bool:
    if not isinstance(cal, dict) or not cal:
        return False
    if cal.get("valid") is False or str(cal.get("status") or "").strip().lower() == "fail":
        return False
    # Standard OrbitScan rig calibration structure (matches backend.active_vision._is_valid_rig_calibration)
    tt = cal.get("turntable")
    arm = cal.get("elevation_arm")
    ext = cal.get("camera_to_arm_extrinsic")
    if isinstance(tt, dict) and isinstance(arm, dict) and isinstance(ext, dict):
        if (
            tt.get("center_mm") is not None
            and tt.get("axis_unit") is not None
            and arm.get("pivot_mm") is not None
            and arm.get("axis_unit") is not None
            and ext.get("offset_mm") is not None
        ):
            return True
    # Compact / pre-validated rig calibration summary
    status_ok = cal.get("valid") is True or str(cal.get("status") or "").strip().lower() in (
        "ok",
        "pass",
        "calibrated",
        "locked",
    )
    if status_ok:
        scale = _finite_float(cal.get("scale_mm_per_unit"))
        if (scale is not None and scale > 0.0) or isinstance(cal.get("solved_intrinsics"), dict):
            return True
    return False


def _is_valid_prescan_scale_ref(ref: Any) -> bool:
    if not isinstance(ref, dict) or not ref:
        return False
    if ref.get("valid") is False or str(ref.get("status") or "").strip().lower() == "fail":
        return False
    scale = _finite_float(ref.get("scale_mm_per_unit"))
    if scale is not None and scale > 0.0:
        return True
    markers = _finite_float(ref.get("detected_markers"))
    if markers is not None and markers >= 4.0 and bool(ref.get("source")):
        return True
    return False


def assess_calibration_need(
    *,
    session_data: Optional[Dict[str, Any]],
    rig_calibration: Optional[Dict[str, Any]],
    recommended_zoom: float,
    aruco_visible_at_zoom: int,
) -> Dict[str, Any]:
    """Determine whether empty-platter calibration is required before scanning at `recommended_zoom`."""
    sdata = session_data if isinstance(session_data, dict) else {}

    cal_source: Optional[str] = None
    if _is_valid_rig_calibration_obj(rig_calibration):
        cal_source = "rig_calibration"
    elif _is_valid_rig_calibration_obj(sdata.get("rig_calibration")):
        cal_source = "session_rig_calibration"
    elif _is_valid_prescan_scale_ref(sdata.get("prescan_scale_reference")):
        cal_source = "prescan_scale_reference"
    else:
        scale_val = _finite_float(sdata.get("calibration_scale_mm_per_unit"))
        if scale_val is not None and scale_val > 0.0:
            cal_source = "calibration_scale_mm_per_unit"

    has_existing = cal_source is not None
    zoom_val = _finite_float(recommended_zoom)
    zoom_eff = zoom_val if zoom_val is not None else 1.0
    markers_eff = max(0, int(aruco_visible_at_zoom))

    zoom_crops_mat = zoom_eff > 1.25
    low_markers = markers_eff < 4
    needs_cal = bool((zoom_crops_mat or low_markers) and not has_existing)

    if has_existing:
        reason = (
            f"Valid existing calibration locked ({cal_source}); empty-platter calibration is not required "
            f"at {zoom_eff:.2f}x ({markers_eff} ArUco markers visible)."
        )
    elif needs_cal:
        triggers: List[str] = []
        if zoom_crops_mat:
            triggers.append(f"recommended zoom {zoom_eff:.2f}x > 1.25x crops perimeter mat markers")
        if low_markers:
            triggers.append(f"only {markers_eff} ArUco markers visible (< 4 required for metric lock)")
        reason = (
            f"Empty-platter calibration recommended ({'; '.join(triggers)}) and no existing rig/scale "
            f"calibration is locked. User may override if metric scale is not required."
        )
    else:
        reason = (
            f"Sufficient perimeter ArUco markers visible ({markers_eff} >= 4) at {zoom_eff:.2f}x; "
            f"empty-platter part removal is not required."
        )

    return {
        "needs_part_removal_calibration": needs_cal,
        "has_existing_calibration": has_existing,
        "calibration_source": cal_source,
        "reason": reason,
    }


def _estimate_aruco_at_zoom(probes: Sequence[Dict[str, Any]], recommended_zoom: float) -> int:
    valid = [p for p in probes if isinstance(p, dict)]
    if not valid:
        return 0
    near_zoom = [
        p
        for p in valid
        if (z := _finite_float(p.get("zoom_factor"))) is not None and abs(z - recommended_zoom) <= 0.25
    ]
    pool = near_zoom if near_zoom else valid
    counts = [max(0, int(_finite_float(p.get("aruco_markers_visible")) or 0)) for p in pool]
    return min(counts) if counts else 0


def build_prescan_setup_plan(
    *,
    probes: Sequence[Dict[str, Any]],
    focus_samples: Sequence[Dict[str, Any]] = (),
    session_data: Optional[Dict[str, Any]] = None,
    rig_calibration: Optional[Dict[str, Any]] = None,
    camera_capabilities: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Orchestrate zoom, focus, torch, and calibration assessment into one `PrescanOpticsPlan`."""
    caps = normalize_camera_capabilities(camera_capabilities)

    zoom_rec = recommend_best_zoom(
        probes,
        candidate_zooms=caps["available_zooms"],
        min_zoom=caps["min_zoom"],
        max_zoom=caps["max_zoom"],
    )
    rec_zoom = float(zoom_rec["recommended_zoom"])

    focus_rec = evaluate_focus_sweep(focus_samples, recommended_zoom=rec_zoom)
    if not caps["supports_manual_focus"]:
        focus_rec = {
            **focus_rec,
            "focus_mode": "auto",
            "focus_position": None,
            "focus_bracket_count": 1,
            "focus_bracket_positions": [],
            "reason": "Camera does not support manual focus; using auto focus.",
        }

    torch_rec = select_torch_setting(probes)
    if not caps["supports_torch"] and (torch_rec["torch"] or torch_rec["auto_torch"]):
        torch_rec = {
            **torch_rec,
            "torch": False,
            "auto_torch": False,
            "reason": f"{torch_rec['reason']} (Disabled because camera reports torch unavailable.)",
        }
    if not caps["exposure_bias_supported"]:
        torch_rec = {**torch_rec, "ev_bias": 0.0}

    aruco_at_zoom = _estimate_aruco_at_zoom(probes, rec_zoom)
    cal_rec = assess_calibration_need(
        session_data=session_data,
        rig_calibration=rig_calibration,
        recommended_zoom=rec_zoom,
        aruco_visible_at_zoom=aruco_at_zoom,
    )

    valid_probes = [p for p in probes if isinstance(p, dict)]
    object_probes = [p for p in valid_probes if bool(p.get("object_found"))]
    object_found = len(object_probes) > 0

    focus_str = (
        f"manual {focus_rec['focus_position']:.3f}"
        if focus_rec["focus_mode"] == "manual" and focus_rec["focus_position"] is not None
        else "auto"
    )
    if focus_rec["focus_bracket_count"] > 1:
        focus_str += f" ({focus_rec['focus_bracket_count']}-plane bracket)"
    torch_str = "ON" if torch_rec["torch"] else ("auto" if torch_rec["auto_torch"] else "OFF")
    cal_str = (
        "empty-platter calibration needed"
        if cal_rec["needs_part_removal_calibration"]
        else "calibration ready"
    )
    summary = (
        f"{rec_zoom:.2f}x ({zoom_rec['capture_profile']}), focus {focus_str}, "
        f"torch {torch_str} (EV {torch_rec['ev_bias']:+.1f}), {cal_str}."
    )

    return {
        "zoom_factor": rec_zoom,
        "capture_profile": zoom_rec["capture_profile"],
        "focus_mode": focus_rec["focus_mode"],
        "focus_position": focus_rec["focus_position"],
        "focus_bracket_count": int(focus_rec["focus_bracket_count"]),
        "focus_bracket_positions": list(focus_rec["focus_bracket_positions"]),
        "torch": bool(torch_rec["torch"]),
        "auto_torch": bool(torch_rec["auto_torch"]),
        "ev_bias": float(torch_rec["ev_bias"]),
        "needs_part_removal_calibration": bool(cal_rec["needs_part_removal_calibration"]),
        "calibration_reason": str(cal_rec["reason"]),
        "object_found": object_found,
        "summary": summary,
        "diagnostics": {
            "camera_capabilities": caps,
            "zoom": zoom_rec,
            "focus": focus_rec,
            "torch": torch_rec,
            "calibration": cal_rec,
            "probe_count": len(valid_probes),
            "valid_object_probes": len(object_probes),
            "aruco_visible_at_zoom": aruco_at_zoom,
            "nearest_optical_stop": zoom_rec["nearest_optical_stop"],
            "digital_zoom_ratio": zoom_rec["digital_zoom_ratio"],
        },
    }
