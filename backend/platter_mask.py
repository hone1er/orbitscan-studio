# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session-joint ArUco pose refinement & 2-tier 3D platter+part cylinder mask generator.

Preserves 100% of rotating perimeter ArUco anchors while masking out static room walls,
rig frame members, and tabletop clutter so Apple RealityKit aligns 96/96 poses cleanly
within a 16 GB host memory budget — without Vision foreground masking erasing platter markers.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image

from backend.calibration_mat import PresetName, compute_mat_layout, select_matching_layout
from backend.security import ensure_within_dir
from backend.vision_pipeline import detect_mat_pose, estimate_camera_matrix, extract_camera_matrix_from_meta, load_image_rgb_and_exif


def _reject_symlink(path: Path, label: str = "path") -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path.name}")


def _layout_marker_outer_radius_mm(layout: Dict[str, Any]) -> float:
    max_r = 0.0
    for spec in (layout.get("markers") or {}).values():
        for corner in spec.get("corners_mm") or ():
            if len(corner) >= 2:
                r = math.hypot(float(corner[0]), float(corner[1]))
                if r > max_r:
                    max_r = r
    return max_r


def _extract_frame_camera_meta(frame: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for key in ("camera_meta", "capture_meta", "meta"):
        val = frame.get(key)
        if isinstance(val, dict):
            return val
    an = frame.get("analysis")
    if isinstance(an, dict) and isinstance(an.get("camera_meta"), dict):
        return an["camera_meta"]
    return None


def _is_valid_joint_distortion(K: np.ndarray, dist: np.ndarray, f0: float) -> bool:
    if not np.all(np.isfinite(K)) or not np.all(np.isfinite(dist)):
        return False
    fx = float(K[0, 0])
    if not (0.75 * f0 <= fx <= 1.35 * f0):
        return False
    d_flat = dist.reshape(-1)
    k1 = float(d_flat[0]) if d_flat.size > 0 else 0.0
    k2 = float(d_flat[1]) if d_flat.size > 1 else 0.0
    k3 = float(d_flat[4]) if d_flat.size > 4 else 0.0
    return abs(k1) <= 1.0 and abs(k2) <= 2.0 and abs(k3) <= 2.0


def _rot_z_deg(deg: float) -> np.ndarray:
    rad = math.radians(float(deg))
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _extract_rig_angles(frame: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    """Extract finite `(arm_deg, tt_deg)` from a frame's `rig_pose` dict, if available."""
    rp = frame.get("rig_pose")
    if not isinstance(rp, dict):
        return None
    raw_arm = rp.get("arm_deg")
    if raw_arm is None:
        raw_arm = rp.get("elevation_deg")
    raw_tt = rp.get("turntable_deg")
    if raw_tt is None:
        raw_tt = rp.get("angle_deg")
    if isinstance(raw_arm, bool) or isinstance(raw_tt, bool):
        return None
    if raw_arm is None or raw_tt is None:
        return None
    try:
        arm_f = float(raw_arm)
        tt_f = float(raw_tt)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(arm_f) and math.isfinite(tt_f)):
        return None
    return arm_f, tt_f


def _fill_missing_ring_poses_by_turntable_orbit(
    selected_frames: Sequence[Dict[str, Any]],
    poses_by_filename: Dict[str, Dict[str, Any]],
    K_joint: np.ndarray,
    dist_vec: np.ndarray,
    img_size: Tuple[int, int],
    mat_layout: str,
    *,
    max_pos_med_err_mm: float = 8.0,
    max_rot_med_err_deg: float = 3.0,
) -> int:
    """Fill `<3`-marker frames on a turntable ring by circular Z-orbit fitting from `>= 3` solved peers.

    Tests both turntable rotation signs (`+1`, `-1`), projects the canonical camera frame at `tt = 0°`
    via median position and SVD-orthogonalized mean rotation, and fails closed if residuals exceed
    `max_pos_med_err_mm` or `max_rot_med_err_deg` (e.g. turntable slip).
    """
    rings: Dict[float, List[Tuple[str, float]]] = {}
    for f in selected_frames:
        if not isinstance(f, dict):
            continue
        fname = str(f.get("filename") or "").strip()
        if not fname or "/" in fname or "\\" in fname or fname in (".", ".."):
            continue
        ang = _extract_rig_angles(f)
        if ang is None:
            continue
        arm_deg, tt_deg = ang
        rings.setdefault(round(arm_deg, 1), []).append((fname, tt_deg))

    filled = 0
    K_list = np.asarray(K_joint, dtype=np.float64).tolist()
    dist_list = np.asarray(dist_vec, dtype=np.float64).reshape(-1).tolist()
    size_list = [int(img_size[0]), int(img_size[1])]

    for entries in rings.values():
        solved: List[Tuple[float, np.ndarray, np.ndarray]] = []
        missing: List[Tuple[str, float]] = []
        for fname, tt_deg in entries:
            pose = poses_by_filename.get(fname)
            if isinstance(pose, dict) and pose.get("pose_valid") and pose.get("T_mat_to_cam") is not None:
                T_arr = np.asarray(pose["T_mat_to_cam"], dtype=np.float64)
                if T_arr.shape == (4, 4) and np.all(np.isfinite(T_arr)):
                    R_i = T_arr[:3, :3]
                    t_i = T_arr[:3, 3]
                    cam_i = (-R_i.T @ t_i).reshape(3)
                    if np.all(np.isfinite(cam_i)):
                        solved.append((tt_deg, R_i, cam_i))
                        continue
            missing.append((fname, tt_deg))

        if len(solved) < 3 or not missing:
            continue

        best: Optional[Tuple[float, float, float, np.ndarray, np.ndarray]] = None
        for sign in (1.0, -1.0):
            cam0_samples = np.vstack([_rot_z_deg(-sign * tt_i) @ cam_i for tt_i, _, cam_i in solved])
            cam0 = np.median(cam0_samples, axis=0)
            R0_sum = np.zeros((3, 3), dtype=np.float64)
            for tt_i, R_i, _ in solved:
                R0_sum += R_i @ _rot_z_deg(sign * tt_i)
            u, _, vt = np.linalg.svd(R0_sum / float(len(solved)))
            R0 = u @ vt
            if float(np.linalg.det(R0)) < 0.0:
                u[:, -1] *= -1.0
                R0 = u @ vt

            pos_errs: List[float] = []
            rot_errs: List[float] = []
            for tt_i, R_i, cam_i in solved:
                pred_cam = _rot_z_deg(sign * tt_i) @ cam0
                pred_R = R0 @ _rot_z_deg(-sign * tt_i)
                pos_errs.append(float(np.linalg.norm(pred_cam - cam_i)))
                cos_ang = max(-1.0, min(1.0, (float(np.trace(pred_R.T @ R_i)) - 1.0) * 0.5))
                rot_errs.append(math.degrees(math.acos(cos_ang)))
            pos_med = float(np.median(pos_errs))
            rot_med = float(np.median(rot_errs))
            if best is None or (pos_med, rot_med) < (best[1], best[2]):
                best = (sign, pos_med, rot_med, R0, cam0)

        if best is None:
            continue
        s_best, pos_med_err_mm, rot_med_err_deg, R0, cam0 = best
        if (
            not (math.isfinite(pos_med_err_mm) and math.isfinite(rot_med_err_deg))
            or pos_med_err_mm > float(max_pos_med_err_mm)
            or rot_med_err_deg > float(max_rot_med_err_deg)
        ):
            continue

        for fname_j, tt_j in missing:
            R_j = R0 @ _rot_z_deg(-s_best * tt_j)
            cam_pos_j = (_rot_z_deg(s_best * tt_j) @ cam0).reshape(3)
            if not np.all(np.isfinite(cam_pos_j)) or float(cam_pos_j[2]) <= 5.0:
                continue
            t_j = (-R_j @ cam_pos_j).reshape(3)
            T_j = np.eye(4, dtype=np.float64)
            T_j[:3, :3] = R_j
            T_j[:3, 3] = t_j
            dist_mm = float(np.linalg.norm(cam_pos_j))
            horiz = math.hypot(float(cam_pos_j[0]), float(cam_pos_j[1]))
            poses_by_filename[fname_j] = {
                "detected_markers": 0,
                "marker_ids": [],
                "pose_valid": True,
                "pose_source": "turntable_orbit_fill",
                "orbit_pos_med_mm": round(pos_med_err_mm, 3),
                "orbit_rot_med_deg": round(rot_med_err_deg, 3),
                "camera_pos_mm": [round(float(v), 3) for v in cam_pos_j],
                "camera_center_mm": [float(v) for v in cam_pos_j],
                "distance_mm": round(dist_mm, 2),
                "azimuth_deg": round(float((math.degrees(math.atan2(float(cam_pos_j[1]), float(cam_pos_j[0]))) + 360.0) % 360.0), 2),
                "elevation_deg": round(float(math.degrees(math.atan2(float(cam_pos_j[2]), max(1e-6, horiz)))), 2),
                "T_mat_to_cam": T_j.tolist(),
                "K": K_list,
                "dist_coeffs": dist_list,
                "image_size": size_list,
                "mat_layout": mat_layout,
            }
            filled += 1

    return filled


def solve_session_joint_aruco_poses(
    selected_frames: Sequence[Dict[str, Any]],
    frames_dir: Path,
    *,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    max_workers: int = 6,
    max_detect_dim: int = 1600,
) -> Dict[str, Any]:
    """Extract 4K-scaled ArUco correspondences across a session and jointly fit (fx=fy, cx, cy, k1, k2, k3).

    Uses bounded 3-term radial distortion (fixing `p1=p2=0`, never `CALIB_RATIONAL_MODEL`), with
    automatic `CALIB_FIX_K3` fallback if any parameter drifts non-physical. Re-solves every frame's
    6-DoF `T_mat_to_cam` with 1-pass MAD corner outlier pruning and LM refinement.
    """
    _reject_symlink(frames_dir, "frames directory")
    if not frames_dir.is_dir():
        return {"ok": False, "reason": "frames_dir_missing", "poses_by_filename": {}}

    base_layout = compute_mat_layout(preset_name, printer_scale_factor=printer_scale_factor)
    valid_entries: List[Tuple[str, Path, Optional[Dict[str, Any]]]] = []
    for f in selected_frames:
        if not isinstance(f, dict):
            continue
        fname = str(f.get("filename") or "").strip()
        if not fname or "/" in fname or "\\" in fname or fname in (".", ".."):
            continue
        raw_p = frames_dir / fname
        if raw_p.is_symlink():
            continue
        try:
            resolved_p = ensure_within_dir(frames_dir, raw_p)
        except Exception:
            continue
        if not resolved_p.is_file():
            continue
        valid_entries.append((fname, resolved_p, _extract_frame_camera_meta(f)))

    if len(valid_entries) < 6:
        return {"ok": False, "reason": f"only_{len(valid_entries)}_frames", "poses_by_filename": {}}

    def _detect_one(entry: Tuple[str, Path, Optional[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
        fname, img_path, cam_meta = entry
        try:
            rgb, exif = load_image_rgb_and_exif(img_path, max_decode_dim=max_detect_dim)
            orig_w = int(exif.get("width", rgb.shape[1]))
            orig_h = int(exif.get("height", rgb.shape[0]))
            if orig_w <= 0 or orig_h <= 0:
                return None
            gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
            K_est = estimate_camera_matrix(orig_w, orig_h, exif)
            pose = detect_mat_pose(
                rgb,
                K_est,
                preset_name=preset_name,
                printer_scale_factor=printer_scale_factor,
                orig_size=(orig_w, orig_h),
                gray=gray,
                enable_clahe_fallback=True,
                camera_meta=cam_meta,
                return_correspondences=True,
            )
            corr = pose.get("_correspondences")
            if not isinstance(corr, dict) or int(pose.get("detected_markers") or 0) < 3:
                return None
            obj_pts = np.asarray(corr.get("obj_pts_mm"), dtype=np.float32)
            img_pts = np.asarray(corr.get("img_pts_px"), dtype=np.float32)
            if obj_pts.ndim != 2 or obj_pts.shape[1] != 3 or img_pts.shape != (obj_pts.shape[0], 2):
                return None
            if len(obj_pts) < 12 or not np.all(np.isfinite(obj_pts)) or not np.all(np.isfinite(img_pts)):
                return None
            K_meta = extract_camera_matrix_from_meta(cam_meta, orig_w, orig_h)
            K_use = K_meta if K_meta is not None else np.asarray(pose.get("K") or K_est, dtype=np.float64)
            return {
                "filename": fname,
                "size": (orig_w, orig_h),
                "obj_pts": obj_pts,
                "img_pts": img_pts,
                "K_init": K_use,
                "has_meta_K": K_meta is not None,
                "marker_ids": list(pose.get("marker_ids") or []),
                "marker_polarity": str(pose.get("marker_polarity") or "standard"),
                "mat_layout": str(pose.get("mat_layout") or preset_name),
            }
        except Exception:
            return None

    workers = max(1, min(int(max_workers), len(valid_entries), os.cpu_count() or 4))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            detections = [r for r in pool.map(_detect_one, valid_entries) if r is not None]
    else:
        detections = [r for r in (_detect_one(e) for e in valid_entries) if r is not None]

    if len(detections) < 6:
        return {"ok": False, "reason": f"only_{len(detections)}_usable_aruco_frames", "poses_by_filename": {}}

    by_size: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for det in detections:
        by_size.setdefault(det["size"], []).append(det)
    img_size, group = max(by_size.items(), key=lambda kv: len(kv[1]))
    total_corners = sum(len(d["obj_pts"]) for d in group)
    if len(group) < 6 or total_corners < 120:
        return {
            "ok": False,
            "reason": f"insufficient_correspondences_{len(group)}_frames_{total_corners}_corners",
            "poses_by_filename": {},
        }

    meta_ks = [d["K_init"] for d in group if d["has_meta_K"]]
    src_ks = meta_ks if meta_ks else [d["K_init"] for d in group]
    fx_med = float(np.median([0.5 * (float(k[0, 0]) + float(k[1, 1])) for k in src_ks]))
    cx_med = float(np.median([float(k[0, 2]) for k in src_ks]))
    cy_med = float(np.median([float(k[1, 2]) for k in src_ks]))
    K_init = np.array([[fx_med, 0.0, cx_med], [0.0, fx_med, cy_med], [0.0, 0.0, 1.0]], dtype=np.float64)

    obj_list = [d["obj_pts"] for d in group]
    img_list = [d["img_pts"] for d in group]
    base_flags = cv2.CALIB_USE_INTRINSIC_GUESS | cv2.CALIB_FIX_ASPECT_RATIO | cv2.CALIB_ZERO_TANGENT_DIST

    try:
        rms, K_joint, dist_joint, _, _ = cv2.calibrateCamera(
            obj_list,
            img_list,
            img_size,
            K_init.copy(),
            np.zeros((5, 1), dtype=np.float64),
            flags=base_flags,
        )
    except cv2.error:
        rms, K_joint, dist_joint = float("inf"), K_init.copy(), np.zeros((5, 1), dtype=np.float64)

    if not math.isfinite(float(rms)) or float(rms) >= 8.0 or not _is_valid_joint_distortion(K_joint, dist_joint, fx_med):
        try:
            rms, K_joint, dist_joint, _, _ = cv2.calibrateCamera(
                obj_list,
                img_list,
                img_size,
                K_init.copy(),
                np.zeros((5, 1), dtype=np.float64),
                flags=base_flags | cv2.CALIB_FIX_K3,
            )
        except cv2.error:
            return {"ok": False, "reason": "joint_calibrate_failed", "poses_by_filename": {}}

    if not math.isfinite(float(rms)) or float(rms) >= 8.0 or not _is_valid_joint_distortion(K_joint, dist_joint, fx_med):
        return {"ok": False, "reason": f"joint_rms_or_dist_invalid_{rms}", "poses_by_filename": {}}

    dist_vec = np.asarray(dist_joint, dtype=np.float64).reshape(5, 1)
    max_reproj_px = max(12.0, 0.003 * float(max(img_size[0], img_size[1])))

    all_ids: List[int] = []
    for d in group:
        all_ids.extend(int(m) for m in d["marker_ids"])
    eff_layout = select_matching_layout(base_layout, all_ids, printer_scale_factor=printer_scale_factor)
    eff_layout_name = str((eff_layout.get("preset") or {}).get("name") or preset_name)

    poses_by_filename: Dict[str, Dict[str, Any]] = {}
    per_frame_errs: List[float] = []
    for d in group:
        obj_np = d["obj_pts"].astype(np.float64)
        img_np = d["img_pts"].astype(np.float64)
        ok, rvec, tvec = cv2.solvePnP(obj_np, img_np, K_joint, dist_vec, flags=cv2.SOLVEPNP_ITERATIVE)
        if not ok:
            ok, rvec, tvec = cv2.solvePnP(obj_np, img_np, K_joint, dist_vec, flags=cv2.SOLVEPNP_EPNP)
        if not ok:
            continue
        try:
            rvec, tvec = cv2.solvePnPRefineLM(obj_np, img_np, K_joint, dist_vec, rvec, tvec)
            proj0, _ = cv2.projectPoints(obj_np, rvec, tvec, K_joint, dist_vec)
            errs0 = np.linalg.norm(proj0.reshape(-1, 2) - img_np, axis=1)
            med_e = float(np.median(errs0))
            inliers = errs0 <= max(6.0, 2.5 * med_e)
            if int(np.sum(inliers)) >= 8 and int(np.sum(inliers)) < len(obj_np):
                rvec, tvec = cv2.solvePnPRefineLM(obj_np[inliers], img_np[inliers], K_joint, dist_vec, rvec, tvec)
        except Exception:
            pass

        R, _ = cv2.Rodrigues(rvec)
        t = tvec.reshape(3)
        cam_pos_mm = (-R.T @ t).reshape(3)
        if not np.all(np.isfinite(cam_pos_mm)) or float(cam_pos_mm[2]) <= 5.0:
            continue
        proj, _ = cv2.projectPoints(obj_np, rvec, tvec, K_joint, dist_vec)
        reproj_err = float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - img_np) ** 2, axis=1))))
        if not math.isfinite(reproj_err) or reproj_err >= max_reproj_px:
            continue

        T = np.eye(4, dtype=np.float64)
        T[:3, :3] = R
        T[:3, 3] = t
        dist_mm = float(np.linalg.norm(cam_pos_mm))
        horiz = math.hypot(float(cam_pos_mm[0]), float(cam_pos_mm[1]))
        per_frame_errs.append(reproj_err)
        poses_by_filename[d["filename"]] = {
            "detected_markers": len(d["marker_ids"]),
            "marker_ids": sorted(d["marker_ids"]),
            "pose_valid": True,
            "reproj_error_px": round(reproj_err, 3),
            "camera_pos_mm": [round(float(v), 3) for v in cam_pos_mm],
            "camera_center_mm": [float(v) for v in cam_pos_mm],
            "distance_mm": round(dist_mm, 2),
            "azimuth_deg": round(float((math.degrees(math.atan2(float(cam_pos_mm[1]), float(cam_pos_mm[0]))) + 360.0) % 360.0), 2),
            "elevation_deg": round(float(math.degrees(math.atan2(float(cam_pos_mm[2]), max(1e-6, horiz)))), 2),
            "T_mat_to_cam": T.tolist(),
            "K": K_joint.tolist(),
            "dist_coeffs": dist_vec.reshape(-1).tolist(),
            "image_size": [int(img_size[0]), int(img_size[1])],
            "marker_polarity": d["marker_polarity"],
            "mat_layout": eff_layout_name,
        }

    if len(poses_by_filename) < 6:
        return {"ok": False, "reason": f"only_{len(poses_by_filename)}_refined_poses", "poses_by_filename": {}}

    orbit_filled_count = _fill_missing_ring_poses_by_turntable_orbit(
        selected_frames,
        poses_by_filename,
        K_joint,
        dist_vec,
        img_size,
        eff_layout_name,
    )

    return {
        "ok": True,
        "poses_by_filename": poses_by_filename,
        "K": K_joint.tolist(),
        "dist_coeffs": dist_vec.reshape(-1).tolist(),
        "image_size": [int(img_size[0]), int(img_size[1])],
        "joint_rms_px": round(float(rms), 4),
        "median_reproj_px": round(float(np.median(per_frame_errs)), 4),
        "frames_used": len(poses_by_filename),
        "orbit_filled_frames": int(orbit_filled_count),
        "total_corners": int(total_corners),
        "mat_layout": eff_layout_name,
        "marker_ids": sorted(set(all_ids)),
    }


def _project_circle_hull(
    ring_pts_list: Sequence[np.ndarray],
    R: np.ndarray,
    t: np.ndarray,
    rvec: np.ndarray,
    K_mask: np.ndarray,
    dist_vec: np.ndarray,
    mask_w: int,
    mask_h: int,
    *,
    min_z_cam_mm: float = 20.0,
) -> Optional[np.ndarray]:
    """Project 3D circle rings into mask pixels, dropping behind-camera vertices (`z_cam <= min_z_cam_mm`)."""
    all_pts = np.vstack(ring_pts_list).astype(np.float64)
    cam_pts = (all_pts @ R.T) + t[None, :]
    front = cam_pts[:, 2] > float(min_z_cam_mm)
    if int(np.sum(front)) < 3:
        return None
    pts_front = all_pts[front]
    proj, _ = cv2.projectPoints(pts_front, rvec, t.reshape(3, 1), K_mask, dist_vec)
    pts_2d = proj.reshape(-1, 2)
    if not np.all(np.isfinite(pts_2d)):
        keep = np.all(np.isfinite(pts_2d), axis=1)
        pts_2d = pts_2d[keep]
        if len(pts_2d) < 3:
            return None
    pts_2d = np.clip(pts_2d, -float(mask_w) * 2.0, float(max(mask_w, mask_h)) * 3.0)
    hull = cv2.convexHull(np.round(pts_2d).astype(np.int32))
    return hull if hull is not None and len(hull) >= 3 else None


def _extract_platter_and_part_radii(
    frame_poses: Dict[str, Dict[str, Any]],
    preset_name: PresetName,
    printer_scale_factor: float,
) -> Tuple[float, float]:
    """Compute shared `(r_platter_mm, r_part_mm)` radii from calibrated poses and mat layout."""
    base_layout = compute_mat_layout(preset_name, printer_scale_factor=printer_scale_factor)
    all_ids: List[int] = []
    cam_dists: List[float] = []
    for p in frame_poses.values():
        if not isinstance(p, dict) or p.get("pose_valid") is False:
            continue
        all_ids.extend(int(m) for m in (p.get("marker_ids") or ()))
        d = p.get("distance_mm")
        if d is not None and not isinstance(d, bool):
            try:
                dv = float(d)
                if math.isfinite(dv) and dv > 10.0:
                    cam_dists.append(dv)
            except (TypeError, ValueError):
                pass
        elif p.get("camera_center_mm") is not None:
            try:
                dv = float(np.linalg.norm(np.asarray(p["camera_center_mm"], dtype=np.float64)))
                if math.isfinite(dv) and dv > 10.0:
                    cam_dists.append(dv)
            except Exception:
                pass

    layout = select_matching_layout(base_layout, all_ids, printer_scale_factor=printer_scale_factor)
    max_marker_r = _layout_marker_outer_radius_mm(layout)
    outer_border_mm = float(layout.get("outer_border_mm") or 0.0)
    layout_mode = str(layout.get("layout_mode") or (layout.get("preset") or {}).get("layout_mode") or "")
    layout_name = str((layout.get("preset") or {}).get("name") or preset_name)
    is_ring = layout_mode in ("ring", "ring_rotated") or layout_name in ("xl_450", "xl_450_platter")
    if is_ring and outer_border_mm > 0.0:
        r_platter = min(max_marker_r + 22.0, 0.5 * outer_border_mm + 12.0)
    else:
        r_platter = max_marker_r + 12.0
    if r_platter < 30.0:
        r_platter = 147.0

    part_zone_r = 0.5 * float(layout.get("part_zone_diameter_mm") or 108.0)
    med_cam_dist = float(np.median(cam_dists)) if cam_dists else 420.0
    if part_zone_r < 75.0:
        r_part = max(35.0, min(part_zone_r * 0.98, 0.30 * med_cam_dist))
    else:
        r_part = max(75.0, min(145.0, min(part_zone_r * 0.90, 0.30 * med_cam_dist)))
    return float(r_platter), float(r_part)


def _composite_one_blurred_exterior(
    rgb: np.ndarray,
    mask: np.ndarray,
    *,
    blur_sigma_px: float,
    feather_px: float,
) -> np.ndarray:
    """Apply smooth exterior Gaussian bokeh while keeping `mask == 255` pixels bit-identical."""
    h, w = rgb.shape[:2]
    max_dim = float(max(w, h))
    eff_feather = max(1.0, float(feather_px) * (max_dim / 2400.0))
    dist_ext = cv2.distanceTransform((mask == 0).astype(np.uint8), cv2.DIST_L2, 5)
    alpha = np.clip(1.0 - dist_ext / eff_feather, 0.0, 1.0)[:, :, None]

    eff_sigma = max(1.0, float(blur_sigma_px) * (max_dim / 2400.0))
    ds = 4 if min(w, h) >= 64 else 1
    if ds > 1:
        small_w = max(1, w // ds)
        small_h = max(1, h // ds)
        small = cv2.resize(rgb, (small_w, small_h), interpolation=cv2.INTER_AREA)
        blur_small = cv2.GaussianBlur(small, (0, 0), sigmaX=eff_sigma / float(ds), sigmaY=eff_sigma / float(ds))
        blur_full = cv2.resize(blur_small, (w, h), interpolation=cv2.INTER_LINEAR)
    else:
        blur_full = cv2.GaussianBlur(rgb, (0, 0), sigmaX=eff_sigma, sigmaY=eff_sigma)

    rgb_f = rgb.astype(np.float32)
    blur_f = blur_full.astype(np.float32)
    out_rgb = np.clip(alpha * rgb_f + (1.0 - alpha) * blur_f, 0.0, 255.0).astype(np.uint8)
    sharp = mask == 255
    out_rgb[sharp] = rgb[sharp]
    return out_rgb


def generate_platter_cylinder_masks(
    frame_poses: Dict[str, Dict[str, Any]],
    staged_name_by_orig: Dict[str, str],
    out_dir: Path,
    *,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    mask_max_dim: int = 1008,
    part_height_mm: float = 190.0,
    circle_segments: int = 72,
) -> Dict[str, Any]:
    """Generate 2-tier 3D-projected platter+part cylinder masks (`<staged_stem>.png`, 8-bit 0/255)."""
    t0 = time.monotonic()
    _reject_symlink(out_dir, "masks output directory")
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_out = out_dir.resolve()

    # Clear stale masks safely without following symlinks
    for child in list(out_dir.iterdir()):
        if child.is_symlink() or child.is_file():
            child.unlink(missing_ok=True)

    if not frame_poses or not staged_name_by_orig:
        return {"ok": False, "masks_dir": str(out_dir), "masks_written": 0, "median_fg_frac": 0.0, "elapsed_s": 0.0}

    r_platter, r_part = _extract_platter_and_part_radii(frame_poses, preset_name, printer_scale_factor)

    n_seg = max(24, int(circle_segments))
    angles = np.linspace(0.0, 2.0 * math.pi, n_seg, endpoint=False)
    cos_a = np.cos(angles)
    sin_a = np.sin(angles)

    platter_rings = [
        np.column_stack([r_platter * cos_a, r_platter * sin_a, np.full(n_seg, z_val, dtype=np.float64)])
        for z_val in (-6.0, 8.0)
    ]
    part_rings = [
        np.column_stack([r_part * cos_a, r_part * sin_a, np.full(n_seg, z_val, dtype=np.float64)])
        for z_val in (0.0, float(part_height_mm))
    ]

    fg_fracs: List[float] = []
    masks_written = 0
    pid = os.getpid()
    tid = threading.get_ident()

    for orig_name, staged_name in staged_name_by_orig.items():
        pose = frame_poses.get(orig_name)
        if not isinstance(pose, dict) or pose.get("pose_valid") is False:
            continue
        if pose.get("T_mat_to_cam") is None or pose.get("K") is None:
            continue
        try:
            T = np.asarray(pose["T_mat_to_cam"], dtype=np.float64)
            K_orig = np.asarray(pose["K"], dtype=np.float64)
            if T.shape != (4, 4) or K_orig.shape != (3, 3):
                continue
            if not (np.all(np.isfinite(T)) and np.all(np.isfinite(K_orig))):
                continue
            dist_raw = pose.get("dist_coeffs")
            dist_vec = (
                np.asarray(dist_raw, dtype=np.float64).reshape(-1, 1)
                if dist_raw is not None
                else np.zeros((5, 1), dtype=np.float64)
            )
            if not np.all(np.isfinite(dist_vec)):
                dist_vec = np.zeros((5, 1), dtype=np.float64)

            img_size = pose.get("image_size")
            if isinstance(img_size, (list, tuple)) and len(img_size) == 2:
                orig_w, orig_h = int(img_size[0]), int(img_size[1])
            else:
                orig_w = int(round(max(2.0 * float(K_orig[0, 2]), 1.0)))
                orig_h = int(round(max(2.0 * float(K_orig[1, 2]), 1.0)))
            if orig_w < 16 or orig_h < 16:
                continue

            scale = min(1.0, float(mask_max_dim) / float(max(orig_w, orig_h)))
            mask_w = max(16, int(round(orig_w * scale)))
            mask_h = max(16, int(round(orig_h * scale)))
            sx = float(mask_w) / float(orig_w)
            sy = float(mask_h) / float(orig_h)
            K_mask = K_orig.copy()
            K_mask[0, :] *= sx
            K_mask[1, :] *= sy

            R = T[:3, :3]
            t = T[:3, 3]
            rvec, _ = cv2.Rodrigues(R)

            mask = np.zeros((mask_h, mask_w), dtype=np.uint8)
            hull_platter = _project_circle_hull(platter_rings, R, t, rvec, K_mask, dist_vec, mask_w, mask_h)
            if hull_platter is not None:
                cv2.fillConvexPoly(mask, hull_platter, 255)
            hull_part = _project_circle_hull(part_rings, R, t, rvec, K_mask, dist_vec, mask_w, mask_h)
            if hull_part is not None:
                cv2.fillConvexPoly(mask, hull_part, 255)

            fg_frac = float(np.count_nonzero(mask)) / float(mask_w * mask_h)
            if fg_frac < 0.01:
                continue

            raw_staged = str(staged_name or "").strip()
            if not raw_staged or "/" in raw_staged or "\\" in raw_staged or ".." in raw_staged or raw_staged in (".", ".."):
                continue
            staged_stem = Path(raw_staged).stem
            if not staged_stem or staged_stem in (".", ".."):
                continue
            raw_out = out_dir / f"{staged_stem}.png"
            if raw_out.is_symlink():
                raise ValueError(f"Refusing symlink for mask output: {raw_out.name}")
            dst_path = ensure_within_dir(resolved_out, raw_out)
            raw_tmp = out_dir / f".{staged_stem}.{pid}.{tid}.tmp.png"
            if raw_tmp.is_symlink():
                raise ValueError(f"Refusing symlink for temp mask: {raw_tmp.name}")
            tmp_path = ensure_within_dir(resolved_out, raw_tmp)
            Image.fromarray(mask, mode="L").save(tmp_path, format="PNG")
            os.replace(tmp_path, dst_path)
            fg_fracs.append(fg_frac)
            masks_written += 1
        except ValueError:
            raise
        except Exception:
            continue

    min_required = max(6, int(0.75 * len(staged_name_by_orig)))
    median_fg = float(np.median(fg_fracs)) if fg_fracs else 0.0
    ok = masks_written >= min_required and 0.05 <= median_fg <= 0.92
    return {
        "ok": bool(ok),
        "masks_dir": str(out_dir),
        "masks_written": int(masks_written),
        "expected_frames": int(len(staged_name_by_orig)),
        "median_fg_frac": round(median_fg, 4),
        "r_platter_mm": round(float(r_platter), 2),
        "r_part_mm": round(float(r_part), 2),
        "elapsed_s": round(time.monotonic() - t0, 3),
    }


def composite_blurred_exterior_frames(
    frame_poses: Dict[str, Dict[str, Any]],
    staged_name_by_orig: Dict[str, str],
    src_dir: Path,
    out_dir: Path,
    *,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    blur_sigma_px: float = 45.0,
    feather_px: float = 12.0,
    part_height_mm: float = 190.0,
    circle_segments: int = 72,
    jpeg_quality: int = 95,
    max_workers: int = 4,
) -> Dict[str, Any]:
    """Composite soft Gaussian bokeh onto static room exterior while preserving platter & part pixels.

    Uses strictly exterior distance-transform feathering so zero blur bleeds into the part,
    interior cutouts, or perimeter ArUco markers, enabling RealityKit `--masking false --detail full`
    without hard black-stencil back-dome breakthrough holes.
    """
    t0 = time.monotonic()
    _reject_symlink(src_dir, "source frames directory")
    _reject_symlink(out_dir, "blurred exterior output directory")
    if not src_dir.is_dir():
        return {
            "ok": False,
            "out_dir": str(out_dir),
            "composited_frames": 0,
            "expected_frames": int(len(staged_name_by_orig)),
            "median_sharp_frac": 0.0,
            "blur_sigma_px": float(blur_sigma_px),
            "feather_px": float(feather_px),
            "r_platter_mm": 0.0,
            "r_part_mm": 0.0,
            "elapsed_s": 0.0,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_src = src_dir.resolve()
    resolved_out = out_dir.resolve()

    for child in list(out_dir.iterdir()):
        if child.is_symlink() or child.is_file():
            child.unlink(missing_ok=True)

    if not frame_poses or not staged_name_by_orig:
        return {
            "ok": False,
            "out_dir": str(out_dir),
            "composited_frames": 0,
            "expected_frames": int(len(staged_name_by_orig)),
            "median_sharp_frac": 0.0,
            "blur_sigma_px": float(blur_sigma_px),
            "feather_px": float(feather_px),
            "r_platter_mm": 0.0,
            "r_part_mm": 0.0,
            "elapsed_s": 0.0,
        }

    r_platter, r_part = _extract_platter_and_part_radii(frame_poses, preset_name, printer_scale_factor)
    n_seg = max(24, int(circle_segments))
    angles = np.linspace(0.0, 2.0 * math.pi, n_seg, endpoint=False)
    cos_a = np.cos(angles)
    sin_a = np.sin(angles)
    platter_rings = [
        np.column_stack([r_platter * cos_a, r_platter * sin_a, np.full(n_seg, z_val, dtype=np.float64)])
        for z_val in (-6.0, 8.0)
    ]
    part_rings = [
        np.column_stack([r_part * cos_a, r_part * sin_a, np.full(n_seg, z_val, dtype=np.float64)])
        for z_val in (0.0, float(part_height_mm))
    ]

    pid = os.getpid()

    def _work_one(item: Tuple[str, str]) -> Optional[float]:
        orig_name, staged_name = item
        raw_staged = str(staged_name or "").strip()
        if not raw_staged or "/" in raw_staged or "\\" in raw_staged or ".." in raw_staged or raw_staged in (".", ".."):
            return None
        raw_src = src_dir / raw_staged
        if raw_src.is_symlink():
            raise ValueError(f"Refusing symlink for source frame: {raw_src.name}")
        src_path = ensure_within_dir(resolved_src, raw_src)
        if not src_path.is_file():
            return None

        pose = frame_poses.get(orig_name)
        if not isinstance(pose, dict) or pose.get("pose_valid") is False:
            return None
        if pose.get("T_mat_to_cam") is None or pose.get("K") is None:
            return None

        try:
            T = np.asarray(pose["T_mat_to_cam"], dtype=np.float64)
            K_orig = np.asarray(pose["K"], dtype=np.float64)
            if T.shape != (4, 4) or K_orig.shape != (3, 3):
                return None
            if not (np.all(np.isfinite(T)) and np.all(np.isfinite(K_orig))):
                return None
            dist_raw = pose.get("dist_coeffs")
            dist_vec = (
                np.asarray(dist_raw, dtype=np.float64).reshape(-1, 1)
                if dist_raw is not None
                else np.zeros((5, 1), dtype=np.float64)
            )
            if not np.all(np.isfinite(dist_vec)):
                dist_vec = np.zeros((5, 1), dtype=np.float64)

            exif_obj = None
            try:
                with Image.open(src_path) as im_ex:
                    loaded_exif = im_ex.getexif()
                    if loaded_exif:
                        loaded_exif[274] = 1
                        exif_obj = loaded_exif
            except Exception:
                exif_obj = None

            rgb, _ = load_image_rgb_and_exif(src_path)
            h, w = rgb.shape[:2]
            if w < 16 or h < 16:
                return None

            img_size = pose.get("image_size")
            if isinstance(img_size, (list, tuple)) and len(img_size) == 2:
                orig_w, orig_h = float(img_size[0]), float(img_size[1])
            else:
                orig_w = max(2.0 * float(K_orig[0, 2]), 1.0)
                orig_h = max(2.0 * float(K_orig[1, 2]), 1.0)
            if orig_w < 16.0 or orig_h < 16.0:
                return None

            K_img = K_orig.copy()
            K_img[0, :] *= float(w) / orig_w
            K_img[1, :] *= float(h) / orig_h
            R = T[:3, :3]
            t = T[:3, 3]
            rvec, _ = cv2.Rodrigues(R)

            mask = np.zeros((h, w), dtype=np.uint8)
            hull_platter = _project_circle_hull(platter_rings, R, t, rvec, K_img, dist_vec, w, h)
            if hull_platter is not None:
                cv2.fillConvexPoly(mask, hull_platter, 255)
            hull_part = _project_circle_hull(part_rings, R, t, rvec, K_img, dist_vec, w, h)
            if hull_part is not None:
                cv2.fillConvexPoly(mask, hull_part, 255)

            sharp_frac = float(np.count_nonzero(mask)) / float(w * h)
            if sharp_frac < 0.01:
                return None

            out_rgb = _composite_one_blurred_exterior(
                rgb,
                mask,
                blur_sigma_px=blur_sigma_px,
                feather_px=feather_px,
            )

            exif_bytes: Optional[bytes] = None
            if exif_obj is not None:
                try:
                    exif_obj[274] = 1
                    exif_obj.pop(0x8825, None)  # Strip GPS IFD
                    exif_ifd = exif_obj.get_ifd(0x8769)
                    if exif_ifd is not None:
                        exif_ifd.pop(0x927C, None)  # Strip MakerNote ({MakerApple})
                        exif_ifd[0xA002] = int(w)
                        exif_ifd[0xA003] = int(h)
                    exif_bytes = exif_obj.tobytes()
                except Exception:
                    try:
                        exif_obj.pop(0x8825, None)
                        exif_bytes = exif_obj.tobytes()
                    except Exception:
                        exif_bytes = None

            staged_stem = Path(raw_staged).stem
            if not staged_stem or staged_stem in (".", ".."):
                return None
            raw_out = out_dir / f"{staged_stem}.jpg"
            if raw_out.is_symlink():
                raise ValueError(f"Refusing symlink for composited output: {raw_out.name}")
            dst_path = ensure_within_dir(resolved_out, raw_out)
            tid = threading.get_ident()
            raw_tmp = out_dir / f".{staged_stem}.{pid}.{tid}.tmp.jpg"
            if raw_tmp.is_symlink():
                raise ValueError(f"Refusing symlink for temp composited frame: {raw_tmp.name}")
            tmp_path = ensure_within_dir(resolved_out, raw_tmp)

            save_kwargs: Dict[str, Any] = {
                "format": "JPEG",
                "quality": int(jpeg_quality),
                "subsampling": 0,
            }
            if exif_bytes:
                save_kwargs["exif"] = exif_bytes
            try:
                Image.fromarray(out_rgb, mode="RGB").save(tmp_path, **save_kwargs)
                os.replace(tmp_path, dst_path)
            except Exception:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return sharp_frac
        except ValueError:
            raise
        except Exception:
            return None

    items = list(staged_name_by_orig.items())
    workers = max(1, min(int(max_workers), len(items), os.cpu_count() or 4))
    sharp_fracs: List[float] = []
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for res in pool.map(_work_one, items):
                if res is not None:
                    sharp_fracs.append(res)
    else:
        for item in items:
            res = _work_one(item)
            if res is not None:
                sharp_fracs.append(res)

    composited_frames = len(sharp_fracs)
    min_required = max(6, int(0.75 * len(staged_name_by_orig)))
    median_sharp = float(np.median(sharp_fracs)) if sharp_fracs else 0.0
    ok = composited_frames >= min_required and 0.05 <= median_sharp <= 0.96
    return {
        "ok": bool(ok),
        "out_dir": str(out_dir),
        "composited_frames": int(composited_frames),
        "expected_frames": int(len(staged_name_by_orig)),
        "median_sharp_frac": round(median_sharp, 4),
        "blur_sigma_px": float(blur_sigma_px),
        "feather_px": float(feather_px),
        "r_platter_mm": round(float(r_platter), 2),
        "r_part_mm": round(float(r_part), 2),
        "elapsed_s": round(time.monotonic() - t0, 3),
    }
