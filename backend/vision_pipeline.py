# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single-phone multi-angle computer vision, optical quality gating, 6-DoF ArUco
pose tracking, and 3-ring multi-elevation coverage radar computation.
"""

from __future__ import annotations

import functools
import math
import threading
from pathlib import Path
from typing import Any, Collection, Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import ExifTags, Image, ImageOps

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

from backend.calibration_mat import PresetName, compute_mat_layout, get_aruco_dictionary, select_matching_layout

_TLS = threading.local()


@functools.lru_cache(maxsize=16)
def _cached_mat_layout(preset_name: PresetName, scale_rounded: float) -> Dict:
    return compute_mat_layout(preset_name, printer_scale_factor=scale_rounded)


def _get_aruco_detector(dict_name: str) -> cv2.aruco.ArucoDetector:
    cache: Dict[str, cv2.aruco.ArucoDetector] = getattr(_TLS, "aruco_detectors", None)
    if cache is None:
        cache = {}
        _TLS.aruco_detectors = cache
    det = cache.get(dict_name)
    if det is None:
        aruco_dict = get_aruco_dictionary(dict_name)
        params = cv2.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        params.cornerRefinementWinSize = 5
        params.adaptiveThreshWinSizeMin = 3
        params.adaptiveThreshWinSizeMax = 35
        det = cv2.aruco.ArucoDetector(aruco_dict, params)
        cache[dict_name] = det
    return det


def _get_clahe(clip_limit: float = 2.5) -> cv2.CLAHE:
    key = round(float(max(0.5, clip_limit)), 2)
    cache: Dict[float, cv2.CLAHE] = getattr(_TLS, "clahe_cache", None)
    if cache is None:
        cache = {}
        _TLS.clahe_cache = cache
    clahe = cache.get(key)
    if clahe is None:
        clahe = cv2.createCLAHE(clipLimit=key, tileGridSize=(8, 8))
        cache[key] = clahe
    return clahe


def _extract_exif_info(exif_raw: Any) -> Dict:
    exif_info: Dict = {}
    if not exif_raw:
        return exif_info
    for tag_id, val in exif_raw.items():
        tag = ExifTags.TAGS.get(tag_id, str(tag_id))
        if tag in ("Make", "Model", "DateTimeOriginal", "DateTime", "LensModel"):
            exif_info[tag] = str(val).strip()
        elif tag in ("FocalLength", "FocalLengthIn35mmFilm"):
            try:
                exif_info[tag] = float(val)
            except Exception:
                pass
    try:
        exif_ifd = exif_raw.get_ifd(0x8769)
        for tag_id, val in exif_ifd.items():
            tag = ExifTags.TAGS.get(tag_id, str(tag_id))
            if tag in ("DateTimeOriginal", "SubsecTimeOriginal", "LensModel"):
                exif_info[tag] = str(val).strip()
            elif tag in ("FocalLength", "FocalLengthIn35mmFilm", "ExposureTime", "FNumber"):
                try:
                    exif_info[tag] = float(val)
                except Exception:
                    pass
    except Exception:
        pass
    return exif_info


def load_image_rgb_and_exif(
    image_path: Path,
    *,
    max_decode_dim: Optional[int] = None,
) -> Tuple[np.ndarray, Dict]:
    """Load JPG/PNG/HEIC/TIFF as RGB uint8 numpy array with EXIF orientation applied.

    When `max_decode_dim` is set on a JPEG image, uses libjpeg's DCT draft decode
    to skip decompressing unused high-frequency pixels (~10x faster on 48MP JPEGs)
    while always recording the true full sensor `width` and `height` in `exif_info`.
    """
    with Image.open(image_path) as im:
        exif_raw = im.getexif() or {}
        exif_info = _extract_exif_info(exif_raw)
        orig_w, orig_h = im.size
        orient = int(exif_raw.get(274, 1) or 1) if exif_raw else 1
        if orient in (5, 6, 7, 8):
            orig_w, orig_h = orig_h, orig_w

        if max_decode_dim is not None and im.format == "JPEG" and max(im.size) > max_decode_dim:
            # libjpeg supports exact 1/2, 1/4, 1/8 DCT scaling in C; size draft target by
            # the aspect-preserved dimensions so 48MP (8064x6048) picks 1/4 scale (2016x1512)
            # instead of falling back to 1/2 scale (4032x3024).
            iw, ih = im.size
            scale = max_decode_dim / float(max(iw, ih))
            dw = max(1, int(iw * scale))
            dh = max(1, int(ih * scale))
            im.draft("RGB", (dw, dh))

        im_oriented = ImageOps.exif_transpose(im)
        if im_oriented.mode != "RGB":
            im_oriented = im_oriented.convert("RGB")
        rgb = np.asarray(im_oriented, dtype=np.uint8)
        exif_info["width"] = int(orig_w)
        exif_info["height"] = int(orig_h)
        return rgb, exif_info


def estimate_camera_matrix(width: int, height: int, exif: Optional[Dict] = None) -> np.ndarray:
    """Estimate pinhole intrinsic matrix K from EXIF 35mm-equivalent focal length.

    Defaults to a 24 mm full-frame equivalent wide-angle iPhone main lens (~36 mm sensor width).
    """
    focal_35mm = 24.0
    if exif:
        f35 = exif.get("FocalLengthIn35mmFilm")
        if isinstance(f35, (int, float)) and 10.0 <= f35 <= 200.0:
            focal_35mm = float(f35)
    # 35mm full-frame sensor diagonal = 43.2666 mm (36x24 mm)
    diag_px = math.hypot(width, height)
    f_px = (focal_35mm / 43.2666) * diag_px
    cx = width / 2.0
    cy = height / 2.0
    return np.array(
        [[f_px, 0.0, cx], [0.0, f_px, cy], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )


def compute_quality_metrics(rgb: np.ndarray, *, gray: Optional[np.ndarray] = None) -> Dict[str, float]:
    """Compute focus sharpness, center sharpness, specular glare %, and exposure metrics."""
    h, w = rgb.shape[:2]
    # Standardize to 1024px wide so sharpness scores are comparable across 4K web & 48MP HEIC
    scale = 1024.0 / max(w, h)
    if scale < 1.0:
        tw, th = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
        small = cv2.resize(rgb, (tw, th), interpolation=cv2.INTER_AREA)
        small_gray = cv2.resize(gray, (tw, th), interpolation=cv2.INTER_AREA) if gray is not None else cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    else:
        small = rgb
        small_gray = gray if gray is not None else cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)

    # Single CV_32F Laplacian pass covers both global and center variance (~2.5x faster than two CV_64F passes)
    lap = cv2.Laplacian(small_gray, cv2.CV_32F)
    _, std_g = cv2.meanStdDev(lap)
    lap_global = float(std_g[0, 0] * std_g[0, 0])

    sh, sw = small_gray.shape
    y0, y1 = int(sh * 0.25), int(sh * 0.75)
    x0, x1 = int(sw * 0.25), int(sw * 0.75)
    center_gray = small_gray[y0:y1, x0:x1]
    center_rgb = small[y0:y1, x0:x1]
    cy0, cy1 = min(sh - 1, y0 + 1), max(y0 + 1, y1 - 1)
    cx0, cx1 = min(sw - 1, x0 + 1), max(x0 + 1, x1 - 1)
    if cy1 > cy0 and cx1 > cx0:
        _, std_c = cv2.meanStdDev(lap[cy0:cy1, cx0:cx1])
        lap_center = float(std_c[0, 0] * std_c[0, 0])
    else:
        lap_center = lap_global

    # Specular highlight clipping on glossy plastic (true sensor saturation >= 253, avoids matte white paper)
    n_center = float(max(1, center_gray.size))
    clipped_mask = (center_rgb[:, :, 0] >= 253) & (center_rgb[:, :, 1] >= 253) & (center_rgb[:, :, 2] >= 253)
    specular_clip_pct = float(cv2.countNonZero(clipped_mask.view(np.uint8)) * (100.0 / n_center))

    # Dark crush check (black plastic losing detail)
    dark_crush_pct = float(cv2.countNonZero((center_gray <= 12).view(np.uint8)) * (100.0 / n_center))

    mean_mat, std_mat = cv2.meanStdDev(center_gray)
    mean_luma = float(mean_mat[0, 0])
    contrast_std = float(std_mat[0, 0])

    # Edge-focused sharpness (95th percentile of 8x8 Laplacian tile variances):
    # preserves smooth/solid-color plastic parts with crisp silhouettes while still rejecting true blur.
    if sh >= 16 and sw >= 16:
        th = sh // 8
        tw = sw // 8
        cropped_lap = lap[: th * 8, : tw * 8]
        tile_vars = cropped_lap.reshape(8, th, 8, tw).var(axis=(1, 3))
        lap_edge_p95 = float(np.percentile(tile_vars, 95))
    else:
        lap_edge_p95 = lap_global

    return {
        "sharpness_global": round(lap_global, 2),
        "sharpness_center": round(lap_center, 2),
        "sharpness_edge_p95": round(lap_edge_p95, 2),
        "specular_clip_pct": round(specular_clip_pct, 2),
        "dark_crush_pct": round(dark_crush_pct, 2),
        "mean_luma": round(mean_luma, 1),
        "contrast_std": round(contrast_std, 1),
    }


def detect_mat_pose(
    rgb: np.ndarray,
    K: np.ndarray,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    max_detect_dim: int = 1600,
    orig_size: Optional[Tuple[int, int]] = None,
    gray: Optional[np.ndarray] = None,
    enable_clahe_fallback: bool = True,
) -> Dict:
    """Detect perimeter ArUco markers and solve exact 6-DoF camera pose relative to the mat (in mm).

    Optimized for 48MP HEIC & 4K captures: runs ArUco detection at <=1600px (8x faster),
    applies CLAHE contrast recovery under shadows if needed, rescales corners back to full
    sensor coordinates, and prunes outlier corners before Levenberg-Marquardt refinement.
    """
    layout = _cached_mat_layout(preset_name, round(float(printer_scale_factor), 6))
    detector = _get_aruco_detector(layout["dictionary"])

    h, w = rgb.shape[:2]
    if orig_size is not None:
        orig_w, orig_h = orig_size
        det_scale_x = w / float(orig_w)
        det_scale_y = h / float(orig_h)
        det_scale = min(det_scale_x, det_scale_y)
        gray = gray if gray is not None else cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    else:
        det_scale = min(1.0, max_detect_dim / float(max(w, h)))
        if det_scale < 1.0:
            small = cv2.resize(rgb, (int(round(w * det_scale)), int(round(h * det_scale))), interpolation=cv2.INTER_AREA)
            det_scale_x = small.shape[1] / float(w)
            det_scale_y = small.shape[0] / float(h)
            gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        else:
            det_scale_x = det_scale_y = 1.0
            gray = gray if gray is not None else cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    corners, ids, _ = detector.detectMarkers(gray)

    # Shadow / uneven lighting fallback: run CLAHE local contrast enhancement if few markers found
    # Skipped when enable_clahe_fallback=False (e.g. confirmed handheld no-mat session) to avoid wasted 2nd pass.
    if enable_clahe_fallback and (ids is None or len(ids) < 6):
        gray_eq = _get_clahe().apply(gray)
        c_eq, ids_eq, _ = detector.detectMarkers(gray_eq)
        if ids_eq is not None and (ids is None or len(ids_eq) > len(ids)):
            corners, ids = c_eq, ids_eq

    if ids is None or len(ids) == 0:
        return {
            "detected_markers": 0,
            "marker_ids": [],
            "pose_valid": False,
        }

    inv_scale_xy = np.array([1.0 / det_scale_x, 1.0 / det_scale_y], dtype=np.float64)
    inv_scale = 1.0 / det_scale
    obj_pts = []
    img_pts = []
    matched_ids = []
    flat_ids = [int(mid_val) for mid_val in np.asarray(ids).reshape(-1)]
    layout = select_matching_layout(layout, flat_ids, printer_scale_factor=printer_scale_factor)
    markers_map = layout["markers"]

    for c_arr, mid in zip(corners, flat_ids, strict=True):
        m_spec = markers_map.get(str(mid))
        if m_spec is None:
            continue
        matched_ids.append(mid)
        c2d = c_arr.reshape(4, 2) * inv_scale_xy
        for k in range(4):
            obj_pts.append(m_spec["corners_mm"][k])
            img_pts.append(c2d[k])

    if len(matched_ids) < 2:
        return {
            "detected_markers": len(matched_ids),
            "marker_ids": sorted(matched_ids),
            "pose_valid": False,
        }

    obj_np = np.asarray(obj_pts, dtype=np.float64)
    img_np = np.asarray(img_pts, dtype=np.float64)
    dist = np.zeros((4, 1), dtype=np.float64)

    ok, rvec, tvec = cv2.solvePnP(obj_np, img_np, K, dist, flags=cv2.SOLVEPNP_ITERATIVE)
    if not ok:
        ok, rvec, tvec = cv2.solvePnP(obj_np, img_np, K, dist, flags=cv2.SOLVEPNP_EPNP)
    if not ok:
        return {
            "detected_markers": len(matched_ids),
            "marker_ids": sorted(matched_ids),
            "pose_valid": False,
        }

    # Refine pose with Levenberg-Marquardt + 1-pass outlier corner pruning for sub-pixel accuracy
    try:
        rvec, tvec = cv2.solvePnPRefineLM(obj_np, img_np, K, dist, rvec, tvec)
        proj0, _ = cv2.projectPoints(obj_np, rvec, tvec, K, dist)
        errs0 = np.linalg.norm(proj0.reshape(-1, 2) - img_np, axis=1)
        med_err = float(np.median(errs0))
        inliers = errs0 <= max(3.5 * inv_scale, 2.5 * med_err)
        if int(np.sum(inliers)) >= 8 and int(np.sum(inliers)) < len(obj_np):
            rvec, tvec = cv2.solvePnPRefineLM(obj_np[inliers], img_np[inliers], K, dist, rvec, tvec)
    except Exception:
        pass

    R, _ = cv2.Rodrigues(rvec)
    t = tvec.reshape(3)

    # Check camera is on the +Z side of the mat (looking down at the mat)
    cam_pos_mm = (-R.T @ t).reshape(3)
    if cam_pos_mm[2] < 0:
        # Try IPPE planar disambiguation or flip via RANSAC
        ok2, rvec2, tvec2, _ = cv2.solvePnPRansac(obj_np, img_np, K, dist, flags=cv2.SOLVEPNP_EPNP)
        if ok2:
            try:
                rvec2, tvec2 = cv2.solvePnPRefineLM(obj_np, img_np, K, dist, rvec2, tvec2)
            except Exception:
                pass
            R2, _ = cv2.Rodrigues(rvec2)
            t2 = tvec2.reshape(3)
            c2 = (-R2.T @ t2).reshape(3)
            if c2[2] > 0:
                rvec, tvec, R, t, cam_pos_mm = rvec2, tvec2, R2, t2, c2

    proj, _ = cv2.projectPoints(obj_np, rvec, tvec, K, dist)
    reproj_err_px = float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - img_np) ** 2, axis=1))))

    dist_mm = float(np.linalg.norm(cam_pos_mm))
    horiz = math.hypot(float(cam_pos_mm[0]), float(cam_pos_mm[1]))
    elevation_deg = float(math.degrees(math.atan2(float(cam_pos_mm[2]), max(1e-6, horiz))))
    azimuth_deg = float((math.degrees(math.atan2(float(cam_pos_mm[1]), float(cam_pos_mm[0]))) + 360.0) % 360.0)

    # Build 4x4 T_mat_to_cam matrix
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = R
    T[:3, 3] = t

    return {
        "detected_markers": len(matched_ids),
        "marker_ids": sorted(matched_ids),
        "pose_valid": bool(cam_pos_mm[2] > 5.0 and reproj_err_px < 12.0),
        "reproj_error_px": round(reproj_err_px, 3),
        "camera_pos_mm": [round(float(v), 2) for v in cam_pos_mm],
        "distance_mm": round(dist_mm, 1),
        "azimuth_deg": round(azimuth_deg, 1),
        "elevation_deg": round(elevation_deg, 1),
        "T_mat_to_cam": T.tolist(),
        "K": K.tolist(),
    }


def analyze_frame(
    image_path: Path,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    thumb_path: Optional[Path] = None,
    thumb_max_dim: int = 420,
    enable_clahe_fallback: bool = True,
) -> Dict:
    """Run full optical quality check, ArUco pose lock, and optional single-pass thumbnail save.

    Cascades downscaling (full-res -> 1600px -> 1024px -> 420px) so 48MP HEIC images
    are only resized from full resolution ONCE instead of 3 times.
    """
    rgb, exif = load_image_rgb_and_exif(image_path, max_decode_dim=1600)
    orig_w = int(exif.get("width", rgb.shape[1]))
    orig_h = int(exif.get("height", rgb.shape[0]))
    cur_h, cur_w = rgb.shape[:2]

    # Single full-res downscale to <=1600px for ArUco detection; reuse gray for quality & pose!
    det_scale = min(1.0, 1600.0 / float(max(cur_w, cur_h)))
    if det_scale < 1.0:
        work_rgb = cv2.resize(
            rgb,
            (max(1, int(round(cur_w * det_scale))), max(1, int(round(cur_h * det_scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        work_rgb = rgb

    work_gray = cv2.cvtColor(work_rgb, cv2.COLOR_RGB2GRAY)
    K = estimate_camera_matrix(orig_w, orig_h, exif)
    quality = compute_quality_metrics(work_rgb, gray=work_gray)
    pose = detect_mat_pose(
        work_rgb,
        K,
        preset_name=preset_name,
        printer_scale_factor=printer_scale_factor,
        orig_size=(orig_w, orig_h),
        gray=work_gray,
        enable_clahe_fallback=enable_clahe_fallback,
    )

    if thumb_path is not None:
        wh, ww = work_rgb.shape[:2]
        sc = min(1.0, thumb_max_dim / float(max(ww, wh)))
        tw, th = max(1, int(round(ww * sc))), max(1, int(round(wh * sc)))
        thumb_rgb = cv2.resize(work_rgb, (tw, th), interpolation=cv2.INTER_AREA) if sc < 1.0 else work_rgb
        cv2.imwrite(str(thumb_path), cv2.cvtColor(thumb_rgb, cv2.COLOR_RGB2BGR), [int(cv2.IMWRITE_JPEG_QUALITY), 82])

    warnings: List[str] = []
    verdict = "pass"

    edge_p95 = float(quality.get("sharpness_edge_p95", quality["sharpness_global"]))
    # Empirically calibrated on real 48MP smooth yellow plastic (sharp min=62.1, med=108.0,
    # sharp sample=174.42) vs Gaussian blur (sigma3=50.85 / global=13.09, sigma6=13.97 / global=4.32).
    if quality["sharpness_global"] < 12.0 or (quality["sharpness_global"] < 35.0 and edge_p95 < 55.0):
        verdict = "reject"
        warnings.append("Image is blurry (motion blur or missed focus)")
    elif quality["sharpness_global"] < 35.0:
        verdict = "warn"
        warnings.append("Smooth/low-texture surface (sharp edges preserved)")
    elif quality["sharpness_center"] < 25.0 and quality["sharpness_global"] < 80.0 and edge_p95 < 55.0:
        verdict = "warn"
        warnings.append("Soft focus on central plastic part")

    if quality["specular_clip_pct"] > 12.0:
        if verdict == "pass":
            verdict = "warn"
        warnings.append(
            f"High glossy specular glare ({quality['specular_clip_pct']:.1f}%) — diffuse lighting or light dry-shampoo mist helps plastic scans"
        )
    if quality["dark_crush_pct"] > 25.0:
        if verdict == "pass":
            verdict = "warn"
        warnings.append("Dark/black plastic underexposed — raise exposure +0.7 EV or add soft fill light")

    if pose["detected_markers"] == 0:
        if verdict == "pass":
            verdict = "warn"
        warnings.append("No calibration mat markers visible in frame")
    elif not pose["pose_valid"]:
        if verdict == "pass":
            verdict = "warn"
        warnings.append(f"Weak mat lock ({pose['detected_markers']} markers)")

    # Composite 0-100 quality score for intuitive UI badges
    eff_sharp = max(quality["sharpness_global"], edge_p95 * 0.35)
    sharp_pts = min(40.0, (eff_sharp / 180.0) * 40.0)
    glare_pts = max(0.0, 25.0 - quality["specular_clip_pct"] * 1.6)
    pose_pts = min(35.0, (pose.get("detected_markers", 0) / 10.0) * 35.0) if pose.get("pose_valid") else 8.0
    quality_score = int(round(max(0.0, min(100.0, sharp_pts + glare_pts + pose_pts))))

    return {
        "width": orig_w,
        "height": orig_h,
        "exif": {k: v for k, v in exif.items() if k in ("Make", "Model", "LensModel", "FocalLengthIn35mmFilm", "DateTimeOriginal", "SubsecTimeOriginal")},
        "quality": quality,
        "quality_score": quality_score,
        "pose": pose,
        "verdict": verdict,
        "warnings": warnings,
    }


def _finite_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return fv if math.isfinite(fv) else None


def _phone_motion_elevation_deg(motion: Optional[Dict[str, Any]]) -> Optional[float]:
    if not isinstance(motion, dict):
        return None
    tilt = _finite_float(motion.get("tilt_elevation_deg"))
    if tilt is not None:
        return max(0.0, min(90.0, tilt))
    pitch = _finite_float(motion.get("pitch_deg"))
    if pitch is not None:
        return max(0.0, min(90.0, abs(pitch)))
    return None


def _phone_motion_azimuth_deg(motion: Optional[Dict[str, Any]]) -> Optional[float]:
    if not isinstance(motion, dict):
        return None
    az = _finite_float(motion.get("camera_azimuth_deg"))
    if az is not None:
        return az
    return _finite_float(motion.get("yaw_deg"))


def _extract_frame_radar_pose(
    frame: Dict[str, Any],
    *,
    base_yaw: Optional[float],
    use_manual_rig_az: bool,
) -> Optional[Tuple[float, float, str]]:
    """Return `(azimuth_deg, elevation_deg, source)` using ArUco, rig+phone tilt, or phone IMU."""
    pose = frame.get("analysis", {}).get("pose", {}) if isinstance(frame.get("analysis"), dict) else {}
    if isinstance(pose, dict) and pose.get("pose_valid") is True:
        az = _finite_float(pose.get("azimuth_deg"))
        el = _finite_float(pose.get("elevation_deg"))
        if az is not None and el is not None:
            return (az % 360.0, el, "aruco")

    motion = frame.get("motion_meta") if isinstance(frame.get("motion_meta"), dict) else None
    phone_el = _phone_motion_elevation_deg(motion)

    rig_pose = frame.get("rig_pose") if isinstance(frame.get("rig_pose"), dict) else None
    if rig_pose is not None:
        tt = _finite_float(rig_pose.get("turntable_deg"))
        from_auto = rig_pose.get("from_autoscan") is True
        if tt is not None and (from_auto or use_manual_rig_az):
            el = phone_el if phone_el is not None else _finite_float(rig_pose.get("arm_deg"))
            if el is not None:
                return (tt % 360.0, max(0.0, min(90.0, el)), "rig_sensor")

    if phone_el is not None:
        az_raw = _phone_motion_azimuth_deg(motion)
        if az_raw is not None:
            anchor = base_yaw if base_yaw is not None else az_raw
            return ((anchor - az_raw) % 360.0, phone_el, "phone_sensor")
        if _finite_float(motion.get("tilt_elevation_deg")) is not None:
            return (0.0, phone_el, "phone_sensor")

    return None


def compute_coverage_radar(frames: List[Dict], bins: int = 12) -> Dict:
    """Compute 1-Phone 4-Ring Multi-Elevation 360° coverage radar.

    Elevation bands (centered on 14° / 30° / 46° / 62° real rig detents):
      - low_el      : elevation_deg < 22.5°          (Ring 1 · Low ~15° perimeter walls & undercuts)
      - mid_low_el  : 22.5° <= elevation_deg < 38.0° (Ring 2 · Mid-Low ~30° lower sidewalls & bevels)
      - mid_high_el : 38.0° <= elevation_deg < 54.0° (Ring 3 · Mid-High ~46° upper shoulders & faces)
      - high_el     : elevation_deg >= 54.0°         (Ring 4 · High ~62° top faces, ribs & screw holes)
      - mid_el      : backwards-compatible union of mid_low_el + mid_high_el
      - all         : combined shots per azimuth sector across all 4 elevation rings

    Pose priority per frame:
      1. Calibrated ArUco optical pose (`aruco`)
      2. Motorized rig turntable angle + real phone tilt sensor (`rig_sensor`)
      3. Handheld CoreMotion phone azimuth + tilt (`phone_sensor`)
    """
    step = 360.0 / bins
    rings = {
        "low_el": [0] * bins,
        "mid_low_el": [0] * bins,
        "mid_high_el": [0] * bins,
        "high_el": [0] * bins,
        "mid_el": [0] * bins,
        "all": [0] * bins,
    }
    elevations: Dict[str, List[float]] = {
        "low_el": [],
        "mid_low_el": [],
        "mid_high_el": [],
        "high_el": [],
        "mid_el": [],
        "all": [],
    }
    distances: List[float] = []
    marker_counts: List[int] = []
    source_counts = {"aruco": 0, "rig_sensor": 0, "phone_sensor": 0}
    last_sector: Optional[Dict[str, Any]] = None

    manual_rig_angles: List[float] = []
    for f in frames:
        rp = f.get("rig_pose")
        if isinstance(rp, dict) and rp.get("from_autoscan") is not True:
            tt = _finite_float(rp.get("turntable_deg"))
            if tt is not None:
                manual_rig_angles.append(tt)
    use_manual_rig_az = len(manual_rig_angles) >= 2 and (max(manual_rig_angles) - min(manual_rig_angles)) >= 5.0

    base_yaw: Optional[float] = None
    for f in frames:
        pose = f.get("analysis", {}).get("pose", {}) if isinstance(f.get("analysis"), dict) else {}
        if isinstance(pose, dict) and pose.get("pose_valid") is True:
            if _finite_float(pose.get("azimuth_deg")) is not None and _finite_float(pose.get("elevation_deg")) is not None:
                continue
        rp = f.get("rig_pose") if isinstance(f.get("rig_pose"), dict) else None
        if rp is not None and _finite_float(rp.get("turntable_deg")) is not None and (rp.get("from_autoscan") is True or use_manual_rig_az):
            continue
        motion = f.get("motion_meta") if isinstance(f.get("motion_meta"), dict) else None
        if _phone_motion_elevation_deg(motion) is not None:
            az_raw = _phone_motion_azimuth_deg(motion)
            if az_raw is not None:
                base_yaw = az_raw
                break

    for f in frames:
        pose = f.get("analysis", {}).get("pose", {}) if isinstance(f.get("analysis"), dict) else {}
        if isinstance(pose, dict) and pose.get("pose_valid") is True:
            if pose.get("distance_mm") is not None:
                distances.append(float(pose["distance_mm"]))
            if pose.get("detected_markers") is not None:
                marker_counts.append(int(pose["detected_markers"]))

        extracted = _extract_frame_radar_pose(
            f,
            base_yaw=base_yaw,
            use_manual_rig_az=use_manual_rig_az,
        )
        if extracted is None:
            continue
        az, el, src = extracted
        b = int(az // step) % bins
        rings["all"][b] += 1
        elevations["all"].append(el)
        if el < 22.5:
            ring_name = "low_el"
            rings["low_el"][b] += 1
            elevations["low_el"].append(el)
        elif el < 38.0:
            ring_name = "mid_low_el"
            rings["mid_low_el"][b] += 1
            elevations["mid_low_el"].append(el)
            rings["mid_el"][b] += 1
            elevations["mid_el"].append(el)
        elif el < 54.0:
            ring_name = "mid_high_el"
            rings["mid_high_el"][b] += 1
            elevations["mid_high_el"].append(el)
            rings["mid_el"][b] += 1
            elevations["mid_el"].append(el)
        else:
            ring_name = "high_el"
            rings["high_el"][b] += 1
            elevations["high_el"].append(el)
        source_counts[src] += 1
        last_sector = {
            "ring": ring_name,
            "bin": b,
            "azimuth_deg": round(az, 1),
            "elevation_deg": round(el, 1),
            "source": src,
        }

    if source_counts["aruco"] > 0:
        pose_source = "aruco"
    elif source_counts["rig_sensor"] > 0:
        pose_source = "rig_sensor"
    elif source_counts["phone_sensor"] > 0:
        pose_source = "phone_sensor"
    else:
        pose_source = "none"

    filled_low = sum(1 for c in rings["low_el"] if c > 0)
    filled_mid_low = sum(1 for c in rings["mid_low_el"] if c > 0)
    filled_mid_high = sum(1 for c in rings["mid_high_el"] if c > 0)
    filled_high = sum(1 for c in rings["high_el"] if c > 0)
    filled_mid = sum(1 for c in rings["mid_el"] if c > 0)
    filled_any = sum(1 for c in rings["all"] if c > 0)

    pct_low = round(100.0 * filled_low / bins, 1)
    pct_mid_low = round(100.0 * filled_mid_low / bins, 1)
    pct_mid_high = round(100.0 * filled_mid_high / bins, 1)
    pct_high = round(100.0 * filled_high / bins, 1)
    pct_mid = round(100.0 * filled_mid / bins, 1)
    pct_any = round(100.0 * filled_any / bins, 1)
    overall_pct = round((pct_low + pct_mid_low + pct_mid_high + pct_high) / 4.0, 1)

    missing_bins = {
        ring_name: [int(round(i * step)) for i, count in enumerate(rings[ring_name]) if count == 0]
        for ring_name in ("low_el", "mid_low_el", "mid_high_el", "high_el", "mid_el")
    }

    if pct_low < 75.0:
        next_ring = "low_el"
        if pose_source == "aruco":
            guidance = (
                f"Pass 1 (Low ~15°): {int(pct_low)}% around 360° — fill the outer cyan ring keeping perimeter ArUco markers visible."
            )
        else:
            guidance = (
                f"Pass 1 (Low ~15°): {int(pct_low)}% around 360° — fill the outer cyan ring around the full base."
            )
    elif pct_mid_low < 65.0:
        next_ring = "mid_low_el"
        guidance = (
            f"Pass 2 (Mid-Low ~30°): {int(pct_mid_low)}% covered — raise your iPhone to ~30° to fill the amber ring."
        )
    elif pct_mid_high < 65.0:
        next_ring = "mid_high_el"
        guidance = (
            f"Pass 3 (Mid-High ~46°): {int(pct_mid_high)}% covered — raise your iPhone to ~46° to fill the violet ring."
        )
    elif pct_high < 65.0:
        next_ring = "high_el"
        guidance = (
            f"Pass 4 (High ~62°): {int(pct_high)}% covered — tilt up to ~60–65° to fill the inner emerald ring for crisp top faces & screw holes."
        )
    else:
        next_ring = "complete"
        guidance = (
            f"All 4 elevation rings well covered ({int(overall_pct)}% 4-ring / {int(pct_any)}% azimuth) — ready to build calibrated millimeter 3D model!"
        )

    return {
        "ring_count": 4,
        "bins": bins,
        "step_deg": step,
        "rings": rings,
        "coverage_pct_low_el": pct_low,
        "coverage_pct_mid_low_el": pct_mid_low,
        "coverage_pct_mid_high_el": pct_mid_high,
        "coverage_pct_mid_el": pct_mid,
        "coverage_pct_high_el": pct_high,
        "overall_coverage_pct": overall_pct,
        "coverage_pct_any": pct_any,
        "mean_elevation_low_el": round(float(np.mean(elevations["low_el"])), 1) if elevations["low_el"] else None,
        "mean_elevation_mid_low_el": round(float(np.mean(elevations["mid_low_el"])), 1) if elevations["mid_low_el"] else None,
        "mean_elevation_mid_high_el": round(float(np.mean(elevations["mid_high_el"])), 1) if elevations["mid_high_el"] else None,
        "mean_elevation_mid_el": round(float(np.mean(elevations["mid_el"])), 1) if elevations["mid_el"] else None,
        "mean_elevation_high_el": round(float(np.mean(elevations["high_el"])), 1) if elevations["high_el"] else None,
        "mean_distance_mm": round(float(np.mean(distances)), 1) if distances else None,
        "mean_markers_locked": round(float(np.mean(marker_counts)), 1) if marker_counts else None,
        "missing_bins": missing_bins,
        "next_ring": next_ring,
        "guidance": guidance,
        "last_sector": last_sector,
        "pose_source": pose_source,
    }


compute_coverage_summary = compute_coverage_radar


def enhance_handheld_image(
    rgb: np.ndarray,
    *,
    auto_only: bool = True,
    clahe_clip_limit: float = 1.8,
    clahe_blend: float = 0.50,
) -> Tuple[np.ndarray, Dict[str, Any]]:
    """Geometry-preserving low-light & low-texture enhancement for handheld photogrammetry.

    Applies gentle edge-preserving bilateral denoising (suppressing dark-room ISO grain),
    smooth shadow/midtone gamma lift when underexposed, and mild blended LAB-L CLAHE
    local contrast recovery so white, black, or matte plastic gains trackable micro-texture
    without geometric warping or harsh halos.
    """
    arr = np.asarray(rgb, dtype=np.uint8)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError("Expected RGB uint8 image with shape (H, W, 3)")
    if arr.shape[2] > 3:
        arr = arr[:, :, :3]

    # Fast strided summary statistics on large images (~16x faster than full-res grayscale + numpy mean/std)
    stride = 4 if max(arr.shape[0], arr.shape[1]) > 800 else 1
    stat_view = arr[::stride, ::stride] if stride > 1 else arr
    gray_stat = cv2.cvtColor(stat_view, cv2.COLOR_RGB2GRAY)
    m_before, s_before = cv2.meanStdDev(gray_stat)
    before_luma = float(m_before[0, 0])
    before_std = float(s_before[0, 0])
    dark_crush_pct = float(cv2.countNonZero((gray_stat <= 12).view(np.uint8)) * (100.0 / max(1, gray_stat.size)))

    is_dim = before_luma < 85.0
    is_flat = before_std < 30.0
    needs_enhance = is_dim or is_flat or dark_crush_pct > 5.0

    if auto_only and not needs_enhance:
        return arr, {
            "enhanced": False,
            "before_luma": round(before_luma, 1),
            "after_luma": round(before_luma, 1),
            "before_std": round(before_std, 1),
            "after_std": round(before_std, 1),
            "gamma": 1.0,
        }

    # 1. Operate strictly on CIE LAB luminance so chromaticity/white-balance stays natural
    #    (avoids expensive 3-channel bilateral filtering on multi-megapixel RGB frames).
    lab = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB)
    l_chan = lab[:, :, 0]

    # 2. Gentle single-channel edge-preserving denoise ONLY on genuinely dark/noisy frames
    if before_luma < 80.0:
        l_chan = cv2.bilateralFilter(l_chan, d=5, sigmaColor=18, sigmaSpace=18)

    gamma = 1.0
    if before_luma < 95.0:
        l_sample = l_chan[::stride, ::stride] if stride > 1 else l_chan
        mean_l = max(22.0, min(95.0, float(cv2.mean(l_sample)[0])))
        target_l = 128.0
        gamma = float(np.clip(math.log(target_l / 255.0) / math.log(mean_l / 255.0), 0.62, 1.0))
        lut = np.clip(np.round(((np.arange(256, dtype=np.float64) / 255.0) ** gamma) * 255.0), 0, 255).astype(np.uint8)
        l_lifted = cv2.LUT(l_chan, lut)
    else:
        l_lifted = l_chan

    # 3. Mild LAB-L CLAHE blended gently to recover micro-texture on white/black plastic
    clahe = _get_clahe(clahe_clip_limit)
    l_eq = clahe.apply(l_lifted)
    alpha = float(np.clip(clahe_blend, 0.0, 1.0))
    lab[:, :, 0] = cv2.addWeighted(l_eq, alpha, l_lifted, 1.0 - alpha, 0.0)

    out_rgb = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
    out_stat = out_rgb[::stride, ::stride] if stride > 1 else out_rgb
    m_after, s_after = cv2.meanStdDev(cv2.cvtColor(out_stat, cv2.COLOR_RGB2GRAY))

    return out_rgb, {
        "enhanced": True,
        "before_luma": round(before_luma, 1),
        "after_luma": round(float(m_after[0, 0]), 1),
        "before_std": round(before_std, 1),
        "after_std": round(float(s_after[0, 0]), 1),
        "gamma": round(gamma, 3),
    }


def preprocess_handheld_frame_file(
    src_path: Path,
    dst_path: Path,
    *,
    auto_only: bool = True,
    jpeg_quality: int = 92,
    max_dim: Optional[int] = None,
) -> Dict[str, Any]:
    """Load a handheld frame, apply geometry-preserving enhancement if needed, and save with EXIF."""
    with Image.open(src_path) as im:
        exif_obj = im.getexif()
        if max_dim and max_dim > 0 and (im.format or "").upper() == "JPEG":
            try:
                im.draft("RGB", (max_dim, max_dim))
            except Exception:
                pass
        im_oriented = ImageOps.exif_transpose(im).convert("RGB")
        if max_dim and max_dim > 0 and max(im_oriented.size) > max_dim:
            im_oriented.thumbnail((max_dim, max_dim), Image.Resampling.BILINEAR)
        rgb = np.asarray(im_oriented, dtype=np.uint8)
        # Pixels are now upright; reset EXIF Orientation tag to 1 so RealityKit never double-rotates
        exif_bytes: Optional[bytes] = None
        if exif_obj:
            try:
                exif_obj[274] = 1  # Orientation = Normal
                exif_bytes = exif_obj.tobytes()
            except Exception:
                exif_bytes = None

    enhanced_rgb, info = enhance_handheld_image(rgb, auto_only=auto_only)
    if not info["enhanced"]:
        return info

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    out_im = Image.fromarray(enhanced_rgb)
    save_kwargs: Dict[str, Any] = {"format": "JPEG", "quality": int(jpeg_quality)}
    if exif_bytes:
        save_kwargs["exif"] = exif_bytes
    out_im.save(dst_path, **save_kwargs)
    return info


def _effective_frame_sharpness(q: Dict[str, Any]) -> float:
    """Compute edge-aware sharpness so smooth plastic parts with crisp silhouettes are retained."""
    try:
        sharp_g = float(q.get("sharpness_global", 100.0))
    except (TypeError, ValueError):
        sharp_g = 100.0
    raw_edge = q.get("sharpness_edge_p95")
    if raw_edge is not None:
        try:
            return max(sharp_g, float(raw_edge) * 0.45)
        except (TypeError, ValueError):
            return sharp_g
    raw_center = q.get("sharpness_center")
    if raw_center is not None and sharp_g >= 18.0:
        try:
            sharp_c = float(raw_center)
        except (TypeError, ValueError):
            return sharp_g
        if sharp_c >= 25.0:
            return max(sharp_g, sharp_c * 0.85)
    return sharp_g


def filter_handheld_frame_outliers(
    frames: List[Dict],
    *,
    min_keep: int = 12,
    rel_sharpness_floor: float = 0.28,
    rescued_ids: Optional[Collection[str]] = None,
) -> Tuple[List[Dict], List[Dict]]:
    """Filter severe blur or exposure outliers from handheld scan frames.

    Always retains at least `min(min_keep, len(frames))` frames ranked by effective
    edge-aware sharpness and exposure balance so photogrammetry never starves for
    overlapping views. Frames whose IDs appear in `rescued_ids` bypass the legacy
    `verdict == "reject"` check (while still respecting sharpness/exposure floors).
    """
    if not frames:
        return [], []

    sharps = [
        _effective_frame_sharpness((f.get("analysis") or {}).get("quality") or {})
        for f in frames
    ]
    med_sharp = float(np.median(sharps)) if sharps else 100.0
    sharp_cutoff = max(18.0, med_sharp * float(rel_sharpness_floor))
    rescued_set = {str(x) for x in (rescued_ids or ())}

    kept: List[Dict] = []
    dropped: List[Dict] = []
    for f in frames:
        analysis = f.get("analysis") or {}
        q = analysis.get("quality") or {}
        fid = str(f.get("id")) if f.get("id") is not None else ""
        is_rescued = bool(fid and fid in rescued_set)
        eff_sharp = _effective_frame_sharpness(q)
        luma = float(q.get("mean_luma", 120.0))
        verdict = analysis.get("verdict")
        is_rejected = (verdict == "reject") and not is_rescued
        if is_rejected or eff_sharp < sharp_cutoff or luma < 12.0 or luma > 248.0:
            dropped.append(f)
        else:
            kept.append(f)

    floor_keep = min(int(min_keep), len(frames))
    if len(kept) < floor_keep and dropped:
        def _rank_key(item: Dict) -> Tuple[float, float]:
            q = (item.get("analysis") or {}).get("quality") or {}
            luma = float(q.get("mean_luma", 120.0))
            luma_pen = -abs(luma - 128.0)
            return (_effective_frame_sharpness(q), luma_pen)

        dropped_sorted = sorted(dropped, key=_rank_key, reverse=True)
        need = floor_keep - len(kept)
        kept.extend(dropped_sorted[:need])
        dropped = dropped_sorted[need:]

    return kept, dropped
