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
        corners, ids, _ = detector.detectMarkers(gray)
        if ids is None or len(ids) < 6:
            clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
            c_eq, ids_eq, _ = detector.detectMarkers(clahe.apply(gray))
            if ids_eq is not None and (ids is None or len(ids_eq) > len(ids)):
                corners, ids = c_eq, ids_eq
        if ids is None or len(ids) < 4:
            return None

        inv_xy = np.array([inv_sx, inv_sy], dtype=np.float64)
        flat_ids = [int(mid_val) for mid_val in np.asarray(ids).reshape(-1)]
        frame_layout = select_matching_layout(layout, flat_ids, printer_scale_factor=printer_scale_factor)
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

    rms, K, dist, _, _ = cv2.calibrateCamera(
        obj_points_all,
        img_points_all,
        img_size,
        None,
        None,
        flags=cv2.CALIB_RATIONAL_MODEL if len(obj_points_all) >= 12 else 0,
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


def undistort_image_with_profile(image_path: Path, profile: Dict, output_path: Path) -> Path:
    """Remove calibrated radial & tangential lens distortion from a photo before reconstruction."""
    rgb, _ = load_image_rgb_and_exif(image_path)
    h, w = rgb.shape[:2]
    K = np.asarray(profile["K"], dtype=np.float64).copy()
    dist = np.asarray(profile["dist_coeffs"], dtype=np.float64)

    # Rescale K cleanly if photo resolution differs proportionally from calibration resolution
    sx = w / float(profile["image_width"])
    sy = h / float(profile["image_height"])
    K[0, :] *= sx
    K[1, :] *= sy

    map1, map2 = _cached_undistort_maps(
        w,
        h,
        tuple(float(v) for v in K.ravel()),
        tuple(float(v) for v in dist.ravel()),
    )
    undist = cv2.remap(rgb, map1, map2, interpolation=cv2.INTER_LINEAR)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(undist).save(output_path, quality=96)
    return output_path
