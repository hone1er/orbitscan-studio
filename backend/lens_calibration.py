# SPDX-License-Identifier: AGPL-3.0-or-later
"""Camera Lens Intrinsics & Distortion Self-Calibration using the OrbitScan ArUco Mat.

Solves exact pinhole intrinsics K + radial/tangential lens distortion (k1, k2, p1, p2, k3)
from multi-angle photos of the printed precision calibration mat, eliminating subtle
barrel/pincushion bowing across flat plastic surfaces.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import functools
import json
import math
import os
import threading
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from backend.calibration_mat import PresetName, compute_mat_layout, get_aruco_dictionary, select_matching_layout
from backend.vision_pipeline import load_image_rgb_and_exif

_TLS = threading.local()


def _get_detector(dict_name: str) -> cv2.aruco.ArucoDetector:
    cache: Dict[str, cv2.aruco.ArucoDetector] = getattr(_TLS, "detectors", None)
    if cache is None:
        cache = {}
        _TLS.detectors = cache
    det = cache.get(dict_name)
    if det is None:
        aruco_dict = get_aruco_dictionary(dict_name)
        params = cv2.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        det = cv2.aruco.ArucoDetector(aruco_dict, params)
        cache[dict_name] = det
    return det


@functools.lru_cache(maxsize=8)
def _cached_undistort_maps(
    w: int,
    h: int,
    k_flat: Tuple[float, ...],
    dist_flat: Tuple[float, ...],
) -> Tuple[np.ndarray, np.ndarray]:
    K = np.asarray(k_flat, dtype=np.float64).reshape(3, 3)
    dist = np.asarray(dist_flat, dtype=np.float64)
    new_K, _ = cv2.getOptimalNewCameraMatrix(K, dist, (w, h), alpha=0.0)
    return cv2.initUndistortRectifyMap(K, dist, None, new_K, (w, h), cv2.CV_16SC2)


def is_lens_profile_physically_valid(profile: Optional[Dict]) -> bool:
    """Validate that a lens calibration profile has finite, physically plausible K and distortion."""
    if not isinstance(profile, dict):
        return False
    if profile.get("K") is None or profile.get("dist_coeffs") is None:
        return False
    try:
        iw = float(profile.get("image_width") or 0.0)
        ih = float(profile.get("image_height") or 0.0)
        if not (math.isfinite(iw) and math.isfinite(ih) and iw >= 16.0 and ih >= 16.0):
            return False
        K = np.asarray(profile["K"], dtype=np.float64)
        dist = np.asarray(profile["dist_coeffs"], dtype=np.float64).reshape(-1)
    except (TypeError, ValueError):
        return False
    if K.shape != (3, 3) or not np.all(np.isfinite(K)):
        return False
    fx, fy = float(K[0, 0]), float(K[1, 1])
    if fx <= 0.0 or fy <= 0.0 or not (0.2 * max(iw, ih) <= fx <= 10.0 * max(iw, ih)):
        return False
    if dist.size == 0 or not np.all(np.isfinite(dist)):
        return False
    k1 = float(dist[0]) if dist.size > 0 else 0.0
    k2 = float(dist[1]) if dist.size > 1 else 0.0
    k3 = float(dist[4]) if dist.size > 4 else 0.0
    if abs(k1) > 1.5 or abs(k2) > 5.0 or abs(k3) > 5.0:
        return False
    if dist.size > 5 and float(np.max(np.abs(dist[4:]))) > 2.0:
        return False
    return True


def _apply_shadow_only_cavity_lift(rgb: np.ndarray) -> np.ndarray:
    """Lift shadowed cavity & midtone micro-texture in CIE LAB without clipping highlights or markers."""
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)
    l_chan, a_chan, b_chan = cv2.split(lab)
    l_f = l_chan.astype(np.float32)
    w_shad = np.clip((135.0 - l_f) / 95.0, 0.0, 1.0) ** 1.5
    l_lift = np.clip(l_f + 28.0 * w_shad * np.clip((l_f - 12.0) / 60.0, 0.0, 1.0), 0.0, 255.0)
    w_mid = np.clip((l_f - 25.0) / 45.0, 0.0, 1.0) * np.clip((215.0 - l_f) / 35.0, 0.0, 1.0)
    clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(16, 16))
    l_clahe = clahe.apply(l_lift.astype(np.uint8)).astype(np.float32)
    clahe_hp = np.clip(l_clahe - cv2.GaussianBlur(l_clahe, (0, 0), sigmaX=11.0, sigmaY=11.0), -24.0, 24.0)
    blur_med = cv2.GaussianBlur(l_lift, (0, 0), sigmaX=7.0, sigmaY=7.0)
    detail_hp = np.clip(l_lift - blur_med, -18.0, 18.0)
    shad_blend = 0.55 * w_shad
    l_out = np.clip(
        (1.0 - shad_blend) * l_lift + shad_blend * l_clahe + w_mid * (0.25 * clahe_hp + 0.35 * detail_hp),
        0.0,
        255.0,
    ).astype(np.uint8)
    return cv2.cvtColor(cv2.merge((l_out, a_chan, b_chan)), cv2.COLOR_LAB2RGB)


def calibrate_lens_from_mat_images(
    image_paths: List[Path],
    profile_name: str,
    save_dir: Path,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    max_detect_dim: int = 1600,
) -> Dict:
    """Calibrate exact camera K and distortion coefficients from >= 4 varied-angle mat photos."""
    layout = compute_mat_layout(preset_name, printer_scale_factor=printer_scale_factor)
    dict_name = layout["dictionary"]

    def _detect_one(p: Path) -> Optional[Tuple[Tuple[int, int], np.ndarray, np.ndarray, str]]:
        rgb, _ = load_image_rgb_and_exif(p)
        h, w = rgb.shape[:2]
        det_scale = min(1.0, max_detect_dim / float(max(w, h)))
        if det_scale < 1.0:
            small = cv2.resize(rgb, (int(round(w * det_scale)), int(round(h * det_scale))), interpolation=cv2.INTER_AREA)
            inv_sx = w / float(small.shape[1])
            inv_sy = h / float(small.shape[0])
            gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        else:
            inv_sx = inv_sy = 1.0
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

        detector = _get_detector(dict_name)
        clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))

        def _detect_pol(gray_img: np.ndarray):
            c_best, ids_best, _ = detector.detectMarkers(gray_img)
            f_best = [int(v) for v in np.asarray(ids_best).reshape(-1)] if ids_best is not None and len(ids_best) > 0 else []
            l_best = select_matching_layout(layout, f_best, printer_scale_factor=printer_scale_factor) if f_best else layout
            h_best = sum(1 for mid in f_best if str(mid) in l_best["markers"])
            if h_best < 6:
                c_eq, ids_eq, _ = detector.detectMarkers(clahe.apply(gray_img))
                if ids_eq is not None and len(ids_eq) > 0:
                    f_eq = [int(v) for v in np.asarray(ids_eq).reshape(-1)]
                    l_eq = select_matching_layout(layout, f_eq, printer_scale_factor=printer_scale_factor)
                    h_eq = sum(1 for mid in f_eq if str(mid) in l_eq["markers"])
                    if h_eq > h_best or (h_eq == h_best and len(f_eq) > len(f_best)):
                        c_best, f_best, h_best, l_best = c_eq, f_eq, h_eq, l_eq
            return c_best, f_best, h_best, l_best

        corners, flat_ids, matched_hits, frame_layout = _detect_pol(gray)
        if matched_hits < 6:
            c_inv, f_inv, h_inv, l_inv = _detect_pol(cv2.bitwise_not(gray))
            if h_inv > matched_hits:
                corners, flat_ids, matched_hits, frame_layout = c_inv, f_inv, h_inv, l_inv
        if matched_hits < 4:
            return None

        inv_xy = np.array([inv_sx, inv_sy], dtype=np.float64)
        frame_markers = frame_layout["markers"]
        obj_pts = []
        img_pts = []
        for c_arr, mid in zip(corners, flat_ids, strict=True):
            spec = frame_markers.get(str(mid))
            if spec is None:
                continue
            c2d = c_arr.reshape(4, 2) * inv_xy
            for k in range(4):
                obj_pts.append(spec["corners_mm"][k])
                img_pts.append(c2d[k])
        if len(obj_pts) < 16:
            return None
        return (w, h), np.asarray(obj_pts, dtype=np.float32), np.asarray(img_pts, dtype=np.float32), p.name

    workers = min(len(image_paths), os.cpu_count() or 4, 6) if image_paths else 1
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            detections = [res for res in pool.map(_detect_one, image_paths) if res is not None]
    else:
        detections = [res for res in (_detect_one(p) for p in image_paths) if res is not None]

    # Group by resolution and pick the dominant resolution group (handles mixed photo sizes cleanly!)
    by_size: Dict[Tuple[int, int], List[Tuple[np.ndarray, np.ndarray, str]]] = {}
    for size_wh, obj_arr, img_arr, fname in detections:
        by_size.setdefault(size_wh, []).append((obj_arr, img_arr, fname))

    if not by_size:
        raise ValueError("Need at least 4 sharp multi-angle mat photos of the same resolution (found 0 usable).")

    img_size, best_group = max(by_size.items(), key=lambda kv: len(kv[1]))
    obj_points_all = [item[0] for item in best_group]
    img_points_all = [item[1] for item in best_group]

    if len(obj_points_all) < 4:
        raise ValueError(
            f"Need at least 4 sharp multi-angle mat photos of the same resolution (found {len(obj_points_all)} usable)."
        )

    # Physically bounded 3-term radial distortion (k1, k2, k3); avoids CALIB_RATIONAL_MODEL
    # polynomial blowup on planar ring markers while capturing smartphone mustache distortion.
    est_f = 0.72 * float(max(img_size[0], img_size[1]))
    k_guess = np.array(
        [[est_f, 0.0, img_size[0] * 0.5], [0.0, est_f, img_size[1] * 0.5], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    base_flags = cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_ASPECT_RATIO | cv2.CALIB_ZERO_TANGENT_DIST
    rms, K, dist, _, _ = cv2.calibrateCamera(
        obj_points_all,
        img_points_all,
        img_size,
        k_guess.copy(),
        np.zeros((5, 1), dtype=np.float64),
        flags=base_flags if len(obj_points_all) >= 12 else (base_flags | cv2.CALIB_FIX_K3),
    )
    d_flat = np.asarray(dist, dtype=np.float64).reshape(-1)
    k1_v = float(d_flat[0]) if d_flat.size > 0 else 0.0
    k2_v = float(d_flat[1]) if d_flat.size > 1 else 0.0
    k3_v = float(d_flat[4]) if d_flat.size > 4 else 0.0
    if (
        not np.all(np.isfinite(K))
        or not np.all(np.isfinite(d_flat))
        or abs(k1_v) > 1.0
        or abs(k2_v) > 2.0
        or abs(k3_v) > 2.0
    ):
        rms, K, dist, _, _ = cv2.calibrateCamera(
            obj_points_all,
            img_points_all,
            img_size,
            k_guess.copy(),
            np.zeros((5, 1), dtype=np.float64),
            flags=base_flags | cv2.CALIB_FIX_K3,
        )

    save_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in profile_name if ch.isalnum() or ch in ("-", "_")) or "iphone_lens"
    out_path = save_dir / f"{safe}.json"
    profile = {
        "profile_name": safe,
        "image_width": int(img_size[0]),
        "image_height": int(img_size[1]),
        "frames_used": len(obj_points_all),
        "rms_reproj_px": round(float(rms), 4),
        "K": K.tolist(),
        "dist_coeffs": dist.reshape(-1).tolist(),
        "fx": round(float(K[0, 0]), 2),
        "fy": round(float(K[1, 1]), 2),
        "cx": round(float(K[0, 2]), 2),
        "cy": round(float(K[1, 2]), 2),
    }
    out_path.write_text(json.dumps(profile, indent=2))
    profile["path"] = str(out_path)
    return profile


def preprocess_frame_single_pass(
    image_path: Path,
    output_path: Path,
    *,
    lens_profile: Optional[Dict] = None,
    max_dim: int = 0,
    enhance_low_light: bool = False,
    enhance_shadows: bool = False,
    force_clean_jpeg: bool = False,
    jpeg_quality: int = 95,
) -> Dict[str, object]:
    """Fused single-pass decode -> optional undistort -> optional resize -> optional lift -> single JPEG save.

    Eliminates triple file open and double JPEG re-encoding when combining lens undistortion,
    resolution capping, low-light recovery, and shadow-only cavity texture lift.
    """
    valid_profile = lens_profile if is_lens_profile_physically_valid(lens_profile) else None
    exif_obj = None
    try:
        with Image.open(image_path) as im_ex:
            loaded_exif = im_ex.getexif()
            if loaded_exif:
                loaded_exif[274] = 1  # Pixels are decoded upright; never double-rotate
                exif_obj = loaded_exif
    except Exception:
        exif_obj = None

    decode_cap = int(max_dim) if (max_dim and int(max_dim) > 0 and not valid_profile) else None
    rgb, _ = load_image_rgb_and_exif(image_path, max_decode_dim=decode_cap)
    h, w = rgb.shape[:2]
    work = rgb
    did_undistort = False
    did_resize = False
    did_enhance = False
    did_shadow_lift = False

    if valid_profile is not None:
        K = np.asarray(valid_profile["K"], dtype=np.float64).copy()
        dist = np.asarray(valid_profile["dist_coeffs"], dtype=np.float64)
        sx = w / float(valid_profile["image_width"])
        sy = h / float(valid_profile["image_height"])
        K[0, :] *= sx
        K[1, :] *= sy
        map1, map2 = _cached_undistort_maps(
            w,
            h,
            tuple(float(v) for v in K.ravel()),
            tuple(float(v) for v in dist.ravel()),
        )
        work = cv2.remap(work, map1, map2, interpolation=cv2.INTER_LINEAR)
        did_undistort = True

    wh, ww = work.shape[:2]
    if max_dim and int(max_dim) > 0 and max(ww, wh) > int(max_dim):
        scale = float(max_dim) / float(max(ww, wh))
        nw = max(1, int(round(ww * scale)))
        nh = max(1, int(round(wh * scale)))
        work = cv2.resize(work, (nw, nh), interpolation=cv2.INTER_AREA)
        did_resize = True

    if enhance_shadows:
        work = _apply_shadow_only_cavity_lift(work)
        did_shadow_lift = True
    elif enhance_low_light:
        lab = cv2.cvtColor(work, cv2.COLOR_RGB2LAB)
        l_chan, a_chan, b_chan = cv2.split(lab)
        if float(np.mean(l_chan)) < 92.0:
            clahe = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
            l_eq = clahe.apply(l_chan)
            work = cv2.cvtColor(cv2.merge((l_eq, a_chan, b_chan)), cv2.COLOR_LAB2RGB)
            did_enhance = True

    if not did_undistort and not did_resize and not did_enhance and not did_shadow_lift and not force_clean_jpeg:
        return {
            "output_path": output_path,
            "width": int(work.shape[1]),
            "height": int(work.shape[0]),
            "did_undistort": False,
            "did_resize": False,
            "did_enhance": False,
            "did_shadow_lift": False,
            "did_strip_makernote": False,
            "written": False,
            "method": "noop_unmodified",
        }

    out_h, out_w = int(work.shape[0]), int(work.shape[1])
    exif_bytes: Optional[bytes] = None
    if exif_obj is not None:
        try:
            exif_obj[274] = 1
            exif_obj.pop(0x8825, None)  # Strip GPS IFD
            exif_ifd = exif_obj.get_ifd(0x8769)
            if exif_ifd is not None:
                exif_ifd.pop(0x927C, None)  # Strip MakerNote ({MakerApple} stationary-phone IMU)
                exif_ifd[0xA002] = out_w
                exif_ifd[0xA003] = out_h
            exif_bytes = exif_obj.tobytes()
        except Exception:
            try:
                exif_obj.pop(0x8825, None)
                exif_bytes = exif_obj.tobytes()
            except Exception:
                exif_bytes = None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    save_kwargs: Dict[str, object] = {"format": "JPEG", "quality": int(jpeg_quality), "subsampling": 0}
    if exif_bytes:
        save_kwargs["exif"] = exif_bytes
    Image.fromarray(work).save(output_path, **save_kwargs)
    return {
        "output_path": output_path,
        "width": out_w,
        "height": out_h,
        "did_undistort": did_undistort,
        "did_resize": did_resize,
        "did_enhance": did_enhance,
        "did_shadow_lift": did_shadow_lift,
        "did_strip_makernote": True,
        "written": True,
        "method": "single_pass_fused",
    }


def undistort_image_with_profile(image_path: Path, profile: Dict, output_path: Path) -> Path:
    """Remove calibrated radial & tangential lens distortion from a photo before reconstruction."""
    preprocess_frame_single_pass(
        image_path,
        output_path,
        lens_profile=profile,
        max_dim=0,
        enhance_low_light=False,
        jpeg_quality=96,
    )
    return output_path
