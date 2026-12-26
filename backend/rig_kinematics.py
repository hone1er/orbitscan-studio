# SPDX-License-Identifier: AGPL-3.0-or-later
"""AutoRig kinematic axis & extrinsic calibration solver for HyperMesh.

Fits the physical turntable rotation axis `(center_mm, axis_unit)`, elevation
arm pivot/offset, and camera-to-arm extrinsic transform from multi-angle
calibration observations (ArUco/ChArUco camera poses paired with stepper angles).
Uses closed-form plane/circle SVD initialization followed by SciPy nonlinear
least-squares refinement, and enforces device/optics fingerprint compatibility
so stale calibrations are never applied silently.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import cv2
import numpy as np
from scipy.optimize import least_squares

# Residual RMS quality thresholds (mm)
RMS_GREEN_MM = 0.20
RMS_AMBER_MM = 0.50

_DEFAULT_ZOOM_TOL = 1e-3
_DEFAULT_FOCUS_TOL = 0.02
_MAX_RK_POSES_BYTES = 16 * 1024 * 1024  # 16 MiB cap before read_text()
_MIN_MAT_FREE_POSES = 8
_MIN_MAT_FREE_AZIMUTH_SPAN_DEG = 90.0


def _rodrigues_matrix(axis_unit: np.ndarray, angle_rad: float) -> np.ndarray:
    """Return 3x3 right-handed rotation matrix about unit axis by `angle_rad`."""
    k = np.asarray(axis_unit, dtype=np.float64).reshape(3)
    kn = float(np.linalg.norm(k))
    if kn < 1e-12 or abs(angle_rad) < 1e-15:
        return np.eye(3, dtype=np.float64)
    k = k / kn
    c = math.cos(angle_rad)
    s = math.sin(angle_rad)
    K = np.array(
        [
            [0.0, -k[2], k[1]],
            [k[2], 0.0, -k[0]],
            [-k[1], k[0], 0.0],
        ],
        dtype=np.float64,
    )
    return np.eye(3, dtype=np.float64) + s * K + (1.0 - c) * (K @ K)


def _orthonormal_basis_from_z(z_axis: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build right-handed orthonormal basis `(e1, e2, z_unit)`."""
    z = np.asarray(z_axis, dtype=np.float64).reshape(3)
    z = z / max(float(np.linalg.norm(z)), 1e-12)
    ref = np.array([1.0, 0.0, 0.0], dtype=np.float64) if abs(z[0]) < 0.85 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
    e1 = np.cross(ref, z)
    e1 /= max(float(np.linalg.norm(e1)), 1e-12)
    e2 = np.cross(z, e1)
    e2 /= max(float(np.linalg.norm(e2)), 1e-12)
    return e1, e2, z


def _fit_circle_2d(pts_2d: np.ndarray) -> Tuple[np.ndarray, float]:
    """Closed-form Kasa linear least-squares circle fit on (N, 2) points."""
    p = np.asarray(pts_2d, dtype=np.float64)
    if len(p) < 3:
        center = p.mean(axis=0) if len(p) else np.zeros(2, dtype=np.float64)
        rad = float(np.mean(np.linalg.norm(p - center, axis=1))) if len(p) else 0.0
        return center, rad
    A = np.column_stack([2.0 * p[:, 0], 2.0 * p[:, 1], np.ones(len(p), dtype=np.float64)])
    b = p[:, 0] ** 2 + p[:, 1] ** 2
    sol, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
    cx, cy, c0 = float(sol[0]), float(sol[1]), float(sol[2])
    r_sq = max(0.0, c0 + cx * cx + cy * cy)
    return np.array([cx, cy], dtype=np.float64), math.sqrt(r_sq)


def _project_so3(M: np.ndarray) -> np.ndarray:
    """Project a 3x3 matrix to the closest proper rotation matrix in SO(3)."""
    U, _, Vt = np.linalg.svd(np.asarray(M, dtype=np.float64))
    R = U @ Vt
    if np.linalg.det(R) < 0:
        U[:, -1] *= -1.0
        R = U @ Vt
    return R


def _extract_observation(obs: Dict[str, Any]) -> Tuple[float, float, np.ndarray, Optional[np.ndarray]]:
    """Parse one calibration observation into `(turntable_deg, arm_deg, cam_pos_mm, R_cam_to_mat)`."""
    if not isinstance(obs, dict):
        raise ValueError("Each observation must be a dict")
    tt_raw = obs.get("turntable_deg")
    if tt_raw is None:
        tt_raw = obs.get("theta_deg")
    if tt_raw is None:
        raise ValueError("Observation missing turntable_deg")
    turntable_deg = float(tt_raw)

    arm_raw = obs.get("arm_deg")
    if arm_raw is None:
        arm_raw = obs.get("elevation_deg", 0.0)
    arm_deg = float(arm_raw)

    cam_pos: Optional[np.ndarray] = None
    R_cam_to_mat: Optional[np.ndarray] = None

    if obs.get("T_mat_to_cam") is not None:
        T = np.asarray(obs["T_mat_to_cam"], dtype=np.float64)
        if T.shape == (4, 4) and np.all(np.isfinite(T)):
            R_m2c = T[:3, :3]
            t_m2c = T[:3, 3]
            R_cam_to_mat = _project_so3(R_m2c.T)
            cam_pos = (-R_m2c.T @ t_m2c).reshape(3)
    elif obs.get("rvec") is not None and (obs.get("tvec_mm") is not None or obs.get("tvec") is not None):
        rvec = np.asarray(obs["rvec"], dtype=np.float64).reshape(3, 1)
        tvec = np.asarray(
            obs["tvec_mm"] if obs.get("tvec_mm") is not None else obs["tvec"],
            dtype=np.float64,
        ).reshape(3)
        if np.all(np.isfinite(rvec)) and np.all(np.isfinite(tvec)):
            R_m2c, _ = cv2.Rodrigues(rvec)
            R_cam_to_mat = _project_so3(R_m2c.T)
            cam_pos = (-R_m2c.T @ tvec).reshape(3)
    elif obs.get("R_mat_to_cam") is not None and obs.get("t_mat_to_cam_mm") is not None:
        R_m2c = np.asarray(obs["R_mat_to_cam"], dtype=np.float64).reshape(3, 3)
        t_m2c = np.asarray(obs["t_mat_to_cam_mm"], dtype=np.float64).reshape(3)
        if np.all(np.isfinite(R_m2c)) and np.all(np.isfinite(t_m2c)):
            R_cam_to_mat = _project_so3(R_m2c.T)
            cam_pos = (-R_m2c.T @ t_m2c).reshape(3)

    if cam_pos is None:
        for key in ("camera_center_mm", "camera_pos_mm", "position_mm"):
            if obs.get(key) is not None:
                arr = np.asarray(obs[key], dtype=np.float64).reshape(3)
                if np.all(np.isfinite(arr)):
                    cam_pos = arr
                    break

    if cam_pos is None or not np.all(np.isfinite(cam_pos)):
        raise ValueError("Observation missing valid 3D camera pose or camera_center_mm")

    if not math.isfinite(turntable_deg) or not math.isfinite(arm_deg):
        raise ValueError("Observation angles must be finite")

    return turntable_deg, arm_deg, cam_pos, R_cam_to_mat


def _forward_camera_centers(
    turntable_deg: np.ndarray,
    arm_deg: np.ndarray,
    center_mm: np.ndarray,
    axis_unit: np.ndarray,
    turntable_sign: float,
    pivot_mm: np.ndarray,
    arm_axis_unit: np.ndarray,
    arm_sign: float,
    cam_offset_mm: np.ndarray,
) -> np.ndarray:
    """Compute predicted camera centers in the rotating mat frame for all observations."""
    n = len(turntable_deg)
    preds = np.empty((n, 3), dtype=np.float64)
    for i in range(n):
        R_arm = _rodrigues_matrix(arm_axis_unit, arm_sign * math.radians(float(arm_deg[i])))
        p_rig = pivot_mm + R_arm @ cam_offset_mm
        R_tt = _rodrigues_matrix(axis_unit, turntable_sign * math.radians(float(turntable_deg[i])))
        preds[i] = center_mm + R_tt @ (p_rig - center_mm)
    return preds


def solve_rig_kinematics(
    observations: Sequence[Dict[str, Any]],
    *,
    device_fingerprint: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Fit AutoRig kinematic parameters from multi-angle camera pose observations.

    Parameters
    ----------
    observations : sequence of dict
        Each observation provides `turntable_deg`, `arm_deg` (optional, default 0),
        and camera pose via `T_mat_to_cam` (4x4), `rvec`+`tvec_mm`, or `camera_center_mm` / `camera_pos_mm`.
        Minimum 4 observations across at least 3 distinct turntable angles.
    device_fingerprint : dict, optional
        Device & optics metadata (`phone_model`, `lens`, `zoom_factor`, `rig_profile`,
        optional `focus_position`) stored with the calibration for compatibility checks.

    Returns
    -------
    dict
        Fitted turntable axis, elevation pivot, camera-to-arm extrinsic, residual RMS
        metrics, status (`"green"` / `"amber"` / `"fail"`), and stored fingerprint.
    """
    parsed: List[Tuple[float, float, np.ndarray, Optional[np.ndarray]]] = []
    for obs in observations:
        if isinstance(obs, dict) and obs.get("pose_valid") is False:
            continue
        parsed.append(_extract_observation(obs))

    if len(parsed) < 4:
        raise ValueError(f"Rig kinematic calibration requires at least 4 valid observations (got {len(parsed)}).")

    tt_deg = np.array([p[0] for p in parsed], dtype=np.float64)
    arm_deg = np.array([p[1] for p in parsed], dtype=np.float64)
    pts = np.vstack([p[2] for p in parsed])  # (N, 3)
    rotations = [p[3] for p in parsed]

    # Group observations by quantized arm elevation (0.1 deg bins)
    ring_bins: Dict[int, List[int]] = {}
    for idx, a in enumerate(arm_deg):
        key = int(round(a * 10.0))
        ring_bins.setdefault(key, []).append(idx)

    # 1. Closed-form turntable axis normal via weighted SVD across rings with >= 3 points
    normal_accum = np.zeros(3, dtype=np.float64)
    ring_planes: List[Tuple[int, np.ndarray, np.ndarray]] = []
    for _key, idxs in sorted(ring_bins.items()):
        if len(idxs) >= 3:
            rp = pts[idxs]
            mu = rp.mean(axis=0)
            _, _, Vt = np.linalg.svd(rp - mu, full_matrices=False)
            n_vec = Vt[-1]
            if n_vec[2] < 0:
                n_vec = -n_vec
            normal_accum += n_vec * float(len(idxs))
            ring_planes.append((key, mu, n_vec))

    if float(np.linalg.norm(normal_accum)) < 1e-8:
        # Fallback: SVD of all points
        mu_all = pts.mean(axis=0)
        _, _, Vt_all = np.linalg.svd(pts - mu_all, full_matrices=False)
        axis_init = Vt_all[-1]
        if axis_init[2] < 0:
            axis_init = -axis_init
    else:
        axis_init = normal_accum / float(np.linalg.norm(normal_accum))

    e1, e2, axis_init = _orthonormal_basis_from_z(axis_init)

    # 2. Closed-form turntable center via 2D circle fit on each ring projected to (e1, e2)
    center_2d_accum = np.zeros(2, dtype=np.float64)
    center_weight = 0.0
    for _key, idxs in sorted(ring_bins.items()):
        if len(idxs) >= 3:
            rp = pts[idxs]
            p2d = np.column_stack([rp @ e1, rp @ e2])
            c2d, _ = _fit_circle_2d(p2d)
            center_2d_accum += c2d * float(len(idxs))
            center_weight += float(len(idxs))
    if center_weight > 0:
        c2d_mean = center_2d_accum / center_weight
    else:
        p2d_all = np.column_stack([pts @ e1, pts @ e2])
        c2d_mean, _ = _fit_circle_2d(p2d_all)

    # Anchor turntable axis center on z = 0 plane (mat surface)
    # Solve alpha such that (c2d[0]*e1 + c2d[1]*e2 + alpha*axis_init)[2] == 0
    base_pt = c2d_mean[0] * e1 + c2d_mean[1] * e2
    if abs(axis_init[2]) > 1e-6:
        alpha = -base_pt[2] / axis_init[2]
        center_init = base_pt + alpha * axis_init
    else:
        center_init = base_pt.copy()
    center_init[2] = 0.0

    # 3. Auto-detect turntable rotation sign (+1 vs -1) by minimizing un-rotated within-ring spread
    best_tt_sign = 1.0
    best_spread = float("inf")
    for cand_sign in (1.0, -1.0):
        spread = 0.0
        for idxs in ring_bins.values():
            if len(idxs) < 2:
                continue
            unrot = np.array(
                [
                    center_init + _rodrigues_matrix(axis_init, -cand_sign * math.radians(float(tt_deg[i]))) @ (pts[i] - center_init)
                    for i in idxs
                ],
                dtype=np.float64,
            )
            spread += float(np.sum(np.var(unrot, axis=0))) * len(idxs)
        if spread < best_spread:
            best_spread = spread
            best_tt_sign = cand_sign

    # 4. Un-rotate observations into the stationary rig frame to initialize elevation arm
    rig_pts = np.array(
        [
            center_init + _rodrigues_matrix(axis_init, -best_tt_sign * math.radians(float(tt_deg[i]))) @ (pts[i] - center_init)
            for i in range(len(parsed))
        ],
        dtype=np.float64,
    )

    ring_keys_sorted = sorted(ring_bins.keys())
    ring_arms = np.array([k / 10.0 for k in ring_keys_sorted], dtype=np.float64)
    ring_means = np.vstack([rig_pts[ring_bins[k]].mean(axis=0) for k in ring_keys_sorted])  # (K, 3)
    n_elevs = len(ring_keys_sorted)

    # Determine arm plane normal (perpendicular to turntable axis) & pivot initialization
    if n_elevs >= 3:
        mu_r = ring_means.mean(axis=0)
        _, _, Vt_r = np.linalg.svd(ring_means - mu_r, full_matrices=False)
        u_raw = Vt_r[-1]
        # Orthogonalize arm axis against turntable axis for clean initial estimate
        u_orth = u_raw - float(np.dot(u_raw, axis_init)) * axis_init
        if float(np.linalg.norm(u_orth)) < 1e-6:
            u_orth = e2.copy()
        arm_axis_init = u_orth / float(np.linalg.norm(u_orth))
        # Fit 2D circle in the arm plane
        a_e1, a_e2, _ = _orthonormal_basis_from_z(arm_axis_init)
        p_arm_2d = np.column_stack([ring_means @ a_e1, ring_means @ a_e2])
        c_arm_2d, _ = _fit_circle_2d(p_arm_2d)
        # Keep out-of-plane coordinate at mean projection along arm_axis_init
        u_proj = float(np.mean(ring_means @ arm_axis_init))
        pivot_init = c_arm_2d[0] * a_e1 + c_arm_2d[1] * a_e2 + u_proj * arm_axis_init
        # Detect arm rotation sign (+1 vs -1)
        best_arm_sign = 1.0
        best_arm_err = float("inf")
        best_offset = np.zeros(3, dtype=np.float64)
        for cand_arm_sign in (1.0, -1.0):
            unrot_offsets = np.array(
                [
                    _rodrigues_matrix(arm_axis_init, -cand_arm_sign * math.radians(float(ring_arms[k])))
                    @ (ring_means[k] - pivot_init)
                    for k in range(n_elevs)
                ],
                dtype=np.float64,
            )
            mean_off = unrot_offsets.mean(axis=0)
            err = float(np.sum((unrot_offsets - mean_off) ** 2))
            if err < best_arm_err:
                best_arm_err = err
                best_arm_sign = cand_arm_sign
                best_offset = mean_off
        cam_offset_init = best_offset
    elif n_elevs == 2:
        # Two distinct elevations: construct arm plane from (center_init, ring_means[0], ring_means[1])
        v0 = ring_means[0] - center_init
        v1 = ring_means[1] - center_init
        u_raw = np.cross(v0, v1)
        u_orth = u_raw - float(np.dot(u_raw, axis_init)) * axis_init
        if float(np.linalg.norm(u_orth)) < 1e-6:
            # Fallback to cross(axis, v0)
            u_orth = np.cross(axis_init, v0)
        if float(np.linalg.norm(u_orth)) < 1e-6:
            u_orth = e2.copy()
        arm_axis_init = u_orth / float(np.linalg.norm(u_orth))
        # Exact 2-point arc center for known angle separation dphi
        dphi_rad = math.radians(float(ring_arms[1] - ring_arms[0]))
        chord = ring_means[1] - ring_means[0]
        mid = 0.5 * (ring_means[0] + ring_means[1])
        best_arm_sign = 1.0
        if abs(math.sin(0.5 * dphi_rad)) > 1e-4:
            # Perpendicular bisector direction in arm plane
            perp = np.cross(arm_axis_init, chord)
            perp_len = float(np.linalg.norm(perp))
            if perp_len > 1e-6:
                perp_u = perp / perp_len
                h_dist = 0.5 * float(np.linalg.norm(chord)) / math.tan(0.5 * dphi_rad)
                # Pick pivot closer to turntable center_init (physical arm pivot sits near turntable axis)
                cand_a = mid + h_dist * perp_u
                cand_b = mid - h_dist * perp_u
                if float(np.linalg.norm(cand_a - center_init)) <= float(np.linalg.norm(cand_b - center_init)):
                    pivot_init = cand_a
                    best_arm_sign = 1.0
                else:
                    pivot_init = cand_b
                    best_arm_sign = -1.0
            else:
                pivot_init = center_init.copy()
        else:
            pivot_init = center_init.copy()
        cam_offset_init = _rodrigues_matrix(
            arm_axis_init, -best_arm_sign * math.radians(float(ring_arms[0]))
        ) @ (ring_means[0] - pivot_init)
    else:
        # Single elevation ring: pivot is anchored at turntable center_init
        v0 = ring_means[0] - center_init
        u_raw = np.cross(axis_init, v0)
        if float(np.linalg.norm(u_raw)) < 1e-6:
            u_raw = e2.copy()
        arm_axis_init = u_raw / float(np.linalg.norm(u_raw))
        pivot_init = center_init.copy()
        best_arm_sign = 1.0
        cam_offset_init = _rodrigues_matrix(
            arm_axis_init, -best_arm_sign * math.radians(float(ring_arms[0]))
        ) @ (ring_means[0] - pivot_init)

    # 5. SciPy nonlinear least-squares polish
    # Tangent bases for minimal 2-DoF axis updates
    ax_e1, ax_e2, ax_z0 = _orthonormal_basis_from_z(axis_init)
    ar_e1, ar_e2, ar_z0 = _orthonormal_basis_from_z(arm_axis_init)

    def _unpack(x: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        cx, cy = float(x[0]), float(x[1])
        at1, at2 = float(x[2]), float(x[3])
        c_vec = np.array([cx, cy, 0.0], dtype=np.float64)
        a_vec = ax_z0 + at1 * ax_e1 + at2 * ax_e2
        a_vec /= max(float(np.linalg.norm(a_vec)), 1e-12)
        if n_elevs >= 2:
            p_vec = np.array([float(x[4]), float(x[5]), float(x[6])], dtype=np.float64)
            u_t1, u_t2 = float(x[7]), float(x[8])
            u_vec = ar_z0 + u_t1 * ar_e1 + u_t2 * ar_e2
            u_vec /= max(float(np.linalg.norm(u_vec)), 1e-12)
            off_vec = np.array([float(x[9]), float(x[10]), float(x[11])], dtype=np.float64)
        else:
            p_vec = c_vec.copy()
            u_vec = ar_z0.copy()
            off_vec = np.array([float(x[4]), float(x[5]), float(x[6])], dtype=np.float64)
        return c_vec, a_vec, p_vec, u_vec, off_vec

    if n_elevs >= 2:
        x0 = np.array(
            [
                center_init[0],
                center_init[1],
                0.0,
                0.0,
                pivot_init[0],
                pivot_init[1],
                pivot_init[2],
                0.0,
                0.0,
                cam_offset_init[0],
                cam_offset_init[1],
                cam_offset_init[2],
            ],
            dtype=np.float64,
        )
    else:
        x0 = np.array(
            [
                center_init[0],
                center_init[1],
                0.0,
                0.0,
                cam_offset_init[0],
                cam_offset_init[1],
                cam_offset_init[2],
            ],
            dtype=np.float64,
        )

    def _residuals(x: np.ndarray) -> np.ndarray:
        c_vec, a_vec, p_vec, u_vec, off_vec = _unpack(x)
        pred = _forward_camera_centers(
            tt_deg, arm_deg, c_vec, a_vec, best_tt_sign, p_vec, u_vec, best_arm_sign, off_vec
        )
        return (pred - pts).reshape(-1)

    opt = least_squares(_residuals, x0, method="trf", ftol=1e-11, xtol=1e-11, gtol=1e-11, max_nfev=400)
    x_sol = opt.x if (opt.x is not None and np.all(np.isfinite(opt.x))) else x0
    center_mm, axis_unit, pivot_mm, arm_axis_unit, cam_offset_mm = _unpack(x_sol)
    if axis_unit[2] < 0:
        axis_unit = -axis_unit
        best_tt_sign = -best_tt_sign

    pred_pts = _forward_camera_centers(
        tt_deg, arm_deg, center_mm, axis_unit, best_tt_sign, pivot_mm, arm_axis_unit, best_arm_sign, cam_offset_mm
    )
    per_obs_err_mm = np.linalg.norm(pred_pts - pts, axis=1)
    all_obs_rms_mm = float(np.sqrt(np.mean(per_obs_err_mm ** 2)))
    median_mm = float(np.median(per_obs_err_mm))
    max_mm = float(np.max(per_obs_err_mm))
    rms_mm = all_obs_rms_mm
    inlier_mask = np.ones(len(parsed), dtype=bool)
    robust_used = False

    # Robust soft_l1 polish only when clear isolated outliers (e.g. reversal backlash on Shot 0)
    # pull the initial L2 fit; clean observations stay pure L2.
    if len(parsed) >= 8 and max_mm > max(2.5, 2.5 * median_mm):
        opt_rob = least_squares(
            _residuals,
            x_sol,
            method="trf",
            loss="soft_l1",
            f_scale=1.0,
            ftol=1e-11,
            xtol=1e-11,
            gtol=1e-11,
            max_nfev=400,
        )
        if opt_rob.x is not None and np.all(np.isfinite(opt_rob.x)):
            c_r, a_r, p_r, u_r, off_r = _unpack(opt_rob.x)
            sign_r = best_tt_sign
            if a_r[2] < 0:
                a_r = -a_r
                sign_r = -sign_r
            pred_r = _forward_camera_centers(tt_deg, arm_deg, c_r, a_r, sign_r, p_r, u_r, best_arm_sign, off_r)
            errs_r = np.linalg.norm(pred_r - pts, axis=1)
            med_r = float(np.median(errs_r))
            thr_r = max(1.5, 3.0 * med_r)
            mask_r = errs_r <= thr_r
            inliers_r = int(np.sum(mask_r))
            if inliers_r >= 6:
                inlier_rms_r = float(np.sqrt(np.mean(errs_r[mask_r] ** 2)))
                if inlier_rms_r <= all_obs_rms_mm:
                    center_mm, axis_unit, best_tt_sign = c_r, a_r, sign_r
                    pivot_mm, arm_axis_unit, cam_offset_mm = p_r, u_r, off_r
                    per_obs_err_mm = errs_r
                    all_obs_rms_mm = float(np.sqrt(np.mean(errs_r ** 2)))
                    max_mm = float(np.max(errs_r))
                    inlier_mask = mask_r
                    rms_mm = inlier_rms_r
                    robust_used = True

    inlier_count = int(np.sum(inlier_mask))
    outlier_count = int(len(parsed) - inlier_count)

    # 6. Solve camera-to-arm rotation extrinsic if 6-DoF orientations were supplied
    R_cam_to_arm: Optional[np.ndarray] = None
    rot_rms_deg: Optional[float] = None
    rot_samples: List[np.ndarray] = []
    for i, R_c2m in enumerate(rotations):
        if R_c2m is None or (robust_used and not bool(inlier_mask[i])):
            continue
        R_tt_inv = _rodrigues_matrix(axis_unit, -best_tt_sign * math.radians(float(tt_deg[i])))
        R_arm_inv = _rodrigues_matrix(arm_axis_unit, -best_arm_sign * math.radians(float(arm_deg[i])))
        rot_samples.append(R_arm_inv @ R_tt_inv @ R_c2m)

    if rot_samples:
        R_mean = _project_so3(np.mean(rot_samples, axis=0))
        R_cam_to_arm = R_mean
        ang_errs: List[float] = []
        for R_i in rot_samples:
            R_diff = R_mean.T @ R_i
            cos_th = max(-1.0, min(1.0, 0.5 * (float(np.trace(R_diff)) - 1.0)))
            ang_errs.append(math.degrees(math.acos(cos_th)))
        rot_rms_deg = float(np.sqrt(np.mean(np.square(ang_errs))))

    T_cam_to_arm = np.eye(4, dtype=np.float64)
    if R_cam_to_arm is not None:
        T_cam_to_arm[:3, :3] = R_cam_to_arm
    T_cam_to_arm[:3, 3] = cam_offset_mm

    if inlier_count < 6 and robust_used:
        status = "fail"
    elif rms_mm <= RMS_GREEN_MM:
        status = "green"
    elif rms_mm <= RMS_AMBER_MM:
        status = "amber"
    else:
        status = "fail"

    result: Dict[str, Any] = {
        "schema_version": 1,
        "valid": status != "fail",
        "status": status,
        "rms_mm": round(rms_mm, 5),
        "reprojection_rms_mm": round(rms_mm, 5),
        "all_obs_rms_mm": round(all_obs_rms_mm, 5),
        "max_error_mm": round(max_mm, 5),
        "rotation_rms_deg": round(rot_rms_deg, 4) if rot_rms_deg is not None else None,
        "observation_count": len(parsed),
        "pose_count": len(parsed),
        "inlier_count": inlier_count,
        "outlier_count": outlier_count,
        "elevation_count": n_elevs,
        "turntable": {
            "center_mm": [round(float(v), 5) for v in center_mm.tolist()],
            "axis_unit": [round(float(v), 7) for v in axis_unit.tolist()],
            "rotation_sign": float(best_tt_sign),
        },
        "elevation_arm": {
            "pivot_mm": [round(float(v), 5) for v in pivot_mm.tolist()],
            "axis_unit": [round(float(v), 7) for v in arm_axis_unit.tolist()],
            "rotation_sign": float(best_arm_sign),
            "arm_radius_mm": round(float(np.linalg.norm(cam_offset_mm)), 4),
        },
        "camera_to_arm_extrinsic": {
            "offset_mm": [round(float(v), 5) for v in cam_offset_mm.tolist()],
            "rotation_3x3": (
                [[round(float(x), 7) for x in row] for row in R_cam_to_arm.tolist()]
                if R_cam_to_arm is not None
                else None
            ),
            "T_cam_to_arm_4x4": [[round(float(x), 7) for x in row] for row in T_cam_to_arm.tolist()],
        },
        "device_fingerprint": dict(device_fingerprint) if isinstance(device_fingerprint, dict) else {},
        "calibrated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    return result


def refine_calibration_observations_with_joint_intrinsics(
    frame_entries: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Jointly solve scalar focal length + `(k1, k2)` across multi-angle planar calibration frames
    and re-solve each frame's 6-DoF `T_mat_to_cam` pose using the refined intrinsics.

    Each entry in `frame_entries` contains `rig_pose`, `obj_pts_mm`, `img_pts_px`,
    `image_size` `(W, H)`, `K_init` `(3, 3)`, and optional `marker_polarity`, `mat_layout`,
    `frame_id`, `detected_markers`.
    """
    by_size: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for entry in frame_entries:
        if not isinstance(entry, dict):
            continue
        rp = entry.get("rig_pose")
        if not isinstance(rp, dict) or rp.get("turntable_deg") is None:
            continue
        obj_raw = entry.get("obj_pts_mm")
        img_raw = entry.get("img_pts_px")
        sz_raw = entry.get("image_size")
        k_raw = entry.get("K_init")
        if obj_raw is None or img_raw is None or sz_raw is None or k_raw is None:
            continue
        try:
            obj_arr = np.asarray(obj_raw, dtype=np.float64).reshape(-1, 3)
            img_arr = np.asarray(img_raw, dtype=np.float64).reshape(-1, 2)
            w, h = int(sz_raw[0]), int(sz_raw[1])
            K_init = np.asarray(k_raw, dtype=np.float64).reshape(3, 3)
        except (TypeError, ValueError, IndexError):
            continue
        if (
            len(obj_arr) < 8
            or len(obj_arr) != len(img_arr)
            or w <= 0
            or h <= 0
            or not np.all(np.isfinite(obj_arr))
            or not np.all(np.isfinite(img_arr))
            or not np.all(np.isfinite(K_init))
            or float(K_init[0, 0]) <= 0.0
        ):
            continue
        by_size.setdefault((w, h), []).append(
            {
                "rig_pose": rp,
                "obj": obj_arr,
                "img": img_arr,
                "K_init": K_init,
                "marker_polarity": entry.get("marker_polarity"),
                "mat_layout": entry.get("mat_layout"),
                "frame_id": entry.get("frame_id"),
                "detected_markers": entry.get("detected_markers"),
            }
        )

    if not by_size:
        return [], None

    (w, h), group = max(by_size.items(), key=lambda kv: (len(kv[1]), sum(len(x["obj"]) for x in kv[1])))
    total_corners = sum(len(x["obj"]) for x in group)
    if len(group) < 4 or total_corners < 48:
        return [], None

    f0 = float(np.median([float(x["K_init"][0, 0]) for x in group]))
    K_guess = np.array([[f0, 0.0, w / 2.0], [0.0, f0, h / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist_guess = np.zeros((5, 1), dtype=np.float64)

    flags = (
        cv2.CALIB_USE_INTRINSIC_GUESS
        | cv2.CALIB_FIX_ASPECT_RATIO
        | cv2.CALIB_FIX_PRINCIPAL_POINT
        | cv2.CALIB_ZERO_TANGENT_DIST
        | cv2.CALIB_FIX_K3
    )
    obj_list = [x["obj"].astype(np.float32) for x in group]
    img_list = [x["img"].astype(np.float32) for x in group]

    try:
        rms_px, K_cal, dist_cal, _, _ = cv2.calibrateCamera(
            obj_list, img_list, (w, h), K_guess, dist_guess, flags=flags
        )
    except Exception:
        return [], None

    d_flat = np.asarray(dist_cal, dtype=np.float64).reshape(-1)
    fx = float(K_cal[0, 0])
    k1 = float(d_flat[0]) if len(d_flat) >= 1 else 0.0
    k2 = float(d_flat[1]) if len(d_flat) >= 2 else 0.0
    if not (
        np.all(np.isfinite(K_cal))
        and np.all(np.isfinite(d_flat))
        and math.isfinite(rms_px)
        and 0.65 * f0 <= fx <= 1.45 * f0
        and abs(k1) < 0.8
        and abs(k2) < 1.5
    ):
        return [], None

    diag_px = math.hypot(float(w), float(h))
    focal_35mm = (fx / max(diag_px, 1e-6)) * 43.2666

    # Dominant polarity & mat_layout across the group
    pol_counts: Dict[str, int] = {}
    lay_counts: Dict[str, int] = {}
    for x in group:
        if x["marker_polarity"]:
            ps = str(x["marker_polarity"])
            pol_counts[ps] = pol_counts.get(ps, 0) + 1
        if x["mat_layout"]:
            ls = str(x["mat_layout"])
            lay_counts[ls] = lay_counts.get(ls, 0) + 1
    dom_polarity = max(pol_counts.items(), key=lambda kv: kv[1])[0] if pol_counts else None
    dom_layout = max(lay_counts.items(), key=lambda kv: kv[1])[0] if lay_counts else None

    max_reproj_px = max(12.0, 0.003 * float(max(w, h)))
    refined_obs: List[Dict[str, Any]] = []
    for x in group:
        obj_np = x["obj"]
        img_np = x["img"]
        ok, rvec, tvec = cv2.solvePnP(obj_np, img_np, K_cal, dist_cal, flags=cv2.SOLVEPNP_ITERATIVE)
        if not ok:
            ok, rvec, tvec = cv2.solvePnP(obj_np, img_np, K_cal, dist_cal, flags=cv2.SOLVEPNP_EPNP)
        if not ok:
            continue
        try:
            rvec, tvec = cv2.solvePnPRefineLM(obj_np, img_np, K_cal, dist_cal, rvec, tvec)
            proj0, _ = cv2.projectPoints(obj_np, rvec, tvec, K_cal, dist_cal)
            errs0 = np.linalg.norm(proj0.reshape(-1, 2) - img_np, axis=1)
            med_e = float(np.median(errs0))
            inliers = errs0 <= max(4.0, 2.5 * med_e)
            if int(np.sum(inliers)) >= 8 and int(np.sum(inliers)) < len(obj_np):
                rvec, tvec = cv2.solvePnPRefineLM(obj_np[inliers], img_np[inliers], K_cal, dist_cal, rvec, tvec)
        except Exception:
            pass
        R, _ = cv2.Rodrigues(rvec)
        t = tvec.reshape(3)
        cam_pos_mm = (-R.T @ t).reshape(3)
        if cam_pos_mm[2] <= 5.0:
            ok2, rvec2, tvec2, _ = cv2.solvePnPRansac(obj_np, img_np, K_cal, dist_cal, flags=cv2.SOLVEPNP_EPNP)
            if ok2:
                try:
                    rvec2, tvec2 = cv2.solvePnPRefineLM(obj_np, img_np, K_cal, dist_cal, rvec2, tvec2)
                except Exception:
                    pass
                R2, _ = cv2.Rodrigues(rvec2)
                t2 = tvec2.reshape(3)
                c2 = (-R2.T @ t2).reshape(3)
                if c2[2] > 5.0:
                    rvec, tvec, R, t, cam_pos_mm = rvec2, tvec2, R2, t2, c2
        if cam_pos_mm[2] <= 5.0:
            continue
        proj, _ = cv2.projectPoints(obj_np, rvec, tvec, K_cal, dist_cal)
        err_px = float(np.sqrt(np.mean(np.sum((proj.reshape(-1, 2) - img_np) ** 2, axis=1))))
        if not math.isfinite(err_px) or err_px >= max_reproj_px:
            continue
        T = np.eye(4, dtype=np.float64)
        T[:3, :3] = R
        T[:3, 3] = t
        rp = x["rig_pose"]
        obs_dict: Dict[str, Any] = {
            "turntable_deg": float(rp["turntable_deg"]),
            "arm_deg": float(rp.get("arm_deg", 0.0) or 0.0),
            "T_mat_to_cam": T.tolist(),
            "reproj_error_px": round(err_px, 3),
        }
        if x.get("frame_id") is not None:
            obs_dict["frame_id"] = str(x["frame_id"])
        if x.get("detected_markers") is not None:
            obs_dict["detected_markers"] = int(x["detected_markers"])
        refined_obs.append(obs_dict)

    solved_intrinsics: Dict[str, Any] = {
        "K": [[round(float(v), 6) for v in row] for row in K_cal.tolist()],
        "dist_coeffs": [round(float(v), 8) for v in d_flat.tolist()],
        "image_size": [int(w), int(h)],
        "reproj_rms_px": round(float(rms_px), 4),
        "focal_35mm_equiv": round(float(focal_35mm), 3),
        "frame_count": len(group),
        "refined_pose_count": len(refined_obs),
        "marker_polarity": dom_polarity,
        "mat_layout": dom_layout,
    }
    return refined_obs, solved_intrinsics


def predict_camera_pose(
    calibration: Dict[str, Any],
    turntable_deg: float,
    arm_deg: float,
) -> Dict[str, Any]:
    """Evaluate a solved rig calibration at `(turntable_deg, arm_deg)` in the mat frame."""
    tt = calibration["turntable"]
    arm = calibration["elevation_arm"]
    ext = calibration["camera_to_arm_extrinsic"]

    center_mm = np.asarray(tt["center_mm"], dtype=np.float64)
    axis_unit = np.asarray(tt["axis_unit"], dtype=np.float64)
    tt_sign = float(tt.get("rotation_sign", 1.0))

    pivot_mm = np.asarray(arm["pivot_mm"], dtype=np.float64)
    arm_axis = np.asarray(arm["axis_unit"], dtype=np.float64)
    arm_sign = float(arm.get("rotation_sign", 1.0))

    cam_offset = np.asarray(ext["offset_mm"], dtype=np.float64)
    R_arm = _rodrigues_matrix(arm_axis, arm_sign * math.radians(float(arm_deg)))
    R_tt = _rodrigues_matrix(axis_unit, tt_sign * math.radians(float(turntable_deg)))

    p_rig = pivot_mm + R_arm @ cam_offset
    cam_pos_mm = center_mm + R_tt @ (p_rig - center_mm)

    R_c2a = ext.get("rotation_3x3")
    T_mat_to_cam: Optional[List[List[float]]] = None
    if R_c2a is not None:
        R_c2m = R_tt @ R_arm @ np.asarray(R_c2a, dtype=np.float64)
        R_m2c = R_c2m.T
        t_m2c = -R_m2c @ cam_pos_mm
        T = np.eye(4, dtype=np.float64)
        T[:3, :3] = R_m2c
        T[:3, 3] = t_m2c
        T_mat_to_cam = T.tolist()

    return {
        "camera_center_mm": cam_pos_mm.tolist(),
        "T_mat_to_cam": T_mat_to_cam,
    }


def _quat_xyzw_to_rot(q_xyzw: Sequence[float]) -> Optional[np.ndarray]:
    """Convert unit quaternion `[qx, qy, qz, qw]` to proper 3x3 SO(3) rotation matrix."""
    arr = np.asarray(q_xyzw, dtype=np.float64).reshape(-1)
    if len(arr) != 4 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-8:
        return None
    x, y, z, w = (arr / norm).tolist()
    R = np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )
    return _project_so3(R)


def _circular_azimuth_span_deg(angles_deg: Sequence[float]) -> float:
    """Return minimal circular arc span (degrees in [0, 360]) covered by `angles_deg`."""
    if len(angles_deg) < 2:
        return 0.0
    sorted_a = sorted(float(a) % 360.0 for a in angles_deg)
    gaps = [sorted_a[i + 1] - sorted_a[i] for i in range(len(sorted_a) - 1)]
    gaps.append((sorted_a[0] + 360.0) - sorted_a[-1])
    return max(0.0, 360.0 - max(gaps))


def _load_rk_poses_list(
    rk_poses: Union[Path, str, Dict[str, Any], Sequence[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Safely load RealityKit `--export-poses` payload (symlink-safe, <= 16 MiB)."""
    raw: Any = rk_poses
    if isinstance(rk_poses, (Path, str)):
        p = Path(rk_poses)
        if p.is_symlink():
            raise ValueError(f"Refusing symlink for rk_poses: {p.name}")
        if not p.is_file():
            raise FileNotFoundError(f"rk_poses file not found: {p}")
        st = p.stat()
        if st.st_size > _MAX_RK_POSES_BYTES:
            raise ValueError(f"rk_poses file exceeds 16 MiB limit ({st.st_size} bytes)")
        raw = json.loads(p.read_text(encoding="utf-8"))

    if isinstance(raw, dict):
        poses = raw.get("poses")
    elif isinstance(raw, (list, tuple)):
        poses = list(raw)
    else:
        poses = None

    if not isinstance(poses, list) or not poses:
        raise ValueError("rk_poses payload contains no camera poses")
    return [entry for entry in poses if isinstance(entry, dict)]


def _build_rig_pose_lookup(
    frame_rig_poses: Union[Dict[str, Dict[str, Any]], Sequence[Dict[str, Any]]],
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Build exact, lowercase-basename, and lowercase-stem lookup tables for `(turntable_deg, arm_deg)`."""
    exact: Dict[str, Dict[str, Any]] = {}
    base: Dict[str, Dict[str, Any]] = {}
    stem: Dict[str, Dict[str, Any]] = {}

    def _register(key: str, val: Dict[str, Any]) -> None:
        if not key:
            return
        rp = val.get("rig_pose") if isinstance(val.get("rig_pose"), dict) else val
        if not isinstance(rp, dict):
            return
        exact[key] = rp
        kp = Path(key)
        base[kp.name.lower()] = rp
        stem[kp.stem.lower()] = rp

    if isinstance(frame_rig_poses, dict):
        for k, v in frame_rig_poses.items():
            if isinstance(v, dict):
                _register(str(k), v)
    elif isinstance(frame_rig_poses, (list, tuple)):
        for idx, item in enumerate(frame_rig_poses):
            if not isinstance(item, dict):
                continue
            key_str = str(item.get("filename") or item.get("image_path") or item.get("id") or idx)
            _register(key_str, item)
            if item.get("id") is not None:
                _register(str(item["id"]), item)
    else:
        raise ValueError("frame_rig_poses must be a dict or sequence of frame dicts")

    return exact, base, stem


def _lookup_key_value(
    lookup: Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]],
    entry: Dict[str, Any],
) -> Optional[Any]:
    exact, base, stem = lookup
    for raw_k in (entry.get("filename"), entry.get("id")):
        if raw_k is None:
            continue
        ks = str(raw_k)
        if ks in exact:
            return exact[ks]
        kp = Path(ks)
        if kp.name.lower() in base:
            return base[kp.name.lower()]
        if kp.stem.lower() in stem:
            return stem[kp.stem.lower()]
    return None


def solve_rig_kinematics_from_rk_poses(
    rk_poses: Union[Path, str, Dict[str, Any], Sequence[Dict[str, Any]]],
    frame_rig_poses: Union[Dict[str, Dict[str, Any]], Sequence[Dict[str, Any]]],
    *,
    scale_mm_per_unit: Optional[float] = None,
    depth_samples_mm: Optional[Union[Dict[str, float], Sequence[float]]] = None,
    device_fingerprint: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Mat-free AutoRig self-calibration from RealityKit `--export-poses` + stepper angles.

    Fits the turntable rotation axis and platter origin directly from RealityKit's solved
    camera poses (enforcing proper SO(3) `det(R) == +1`, `+Z` up toward elevated cameras),
    resolves metric scale honestly from `scale_mm_per_unit`, `depth_samples_mm`, or unscaled
    RealityKit meters (never fabricating metric certainty), and runs `solve_rig_kinematics(...)`.
    """
    if scale_mm_per_unit is not None:
        s_val = float(scale_mm_per_unit)
        if not math.isfinite(s_val) or s_val <= 0.0:
            raise ValueError(f"scale_mm_per_unit must be finite and > 0, got {scale_mm_per_unit!r}")

    poses_list = _load_rk_poses_list(rk_poses)
    rig_lookup = _build_rig_pose_lookup(frame_rig_poses)

    # Parse paired finite poses
    paired: List[Dict[str, Any]] = []
    for entry in poses_list:
        rp = _lookup_key_value(rig_lookup, entry)
        if rp is None:
            continue
        pos_raw = entry.get("position")
        if pos_raw is None and entry.get("transform_4x4") is not None:
            T_raw = np.asarray(entry["transform_4x4"], dtype=np.float64)
            if T_raw.shape == (4, 4) and np.all(np.isfinite(T_raw)):
                pos_raw = T_raw[:3, 3]
        if pos_raw is None:
            continue
        pos = np.asarray(pos_raw, dtype=np.float64).reshape(-1)
        if len(pos) != 3 or not np.all(np.isfinite(pos)):
            raise ValueError("Non-finite camera position encountered in rk_poses")

        tt_raw = rp.get("turntable_deg")
        if tt_raw is None:
            tt_raw = rp.get("theta_deg")
        if tt_raw is None:
            continue
        arm_raw = rp.get("arm_deg")
        if arm_raw is None:
            arm_raw = rp.get("elevation_deg", 0.0)
        tt_deg = float(tt_raw)
        arm_deg = float(arm_raw)
        if not (math.isfinite(tt_deg) and math.isfinite(arm_deg)):
            raise ValueError("Non-finite turntable_deg or arm_deg in frame_rig_poses")

        R_c2w: Optional[np.ndarray] = None
        if entry.get("rotation_quat_xyzw") is not None:
            R_c2w = _quat_xyzw_to_rot(entry["rotation_quat_xyzw"])
            if R_c2w is None:
                raise ValueError("Non-finite or zero-norm rotation_quat_xyzw in rk_poses")
        elif entry.get("R_cam_to_world") is not None:
            R_cand = np.asarray(entry["R_cam_to_world"], dtype=np.float64)
            if R_cand.shape != (3, 3) or not np.all(np.isfinite(R_cand)):
                raise ValueError("Invalid R_cam_to_world in rk_poses")
            R_c2w = _project_so3(R_cand)
        elif entry.get("transform_4x4") is not None:
            T_raw = np.asarray(entry["transform_4x4"], dtype=np.float64)
            if T_raw.shape == (4, 4) and np.all(np.isfinite(T_raw)):
                R_c2w = _project_so3(T_raw[:3, :3])

        paired.append({
            "entry": entry,
            "filename": str(entry.get("filename") or entry.get("id") or ""),
            "pos_rk": pos,
            "R_c2w_raw": R_c2w,
            "turntable_deg": tt_deg,
            "arm_deg": arm_deg,
        })

    if len(paired) < _MIN_MAT_FREE_POSES:
        raise ValueError(
            f"Mat-free rig self-calibration requires at least {_MIN_MAT_FREE_POSES} paired finite poses (got {len(paired)})."
        )

    az_span_deg = _circular_azimuth_span_deg([p["turntable_deg"] for p in paired])
    if az_span_deg < _MIN_MAT_FREE_AZIMUTH_SPAN_DEG:
        raise ValueError(
            f"Insufficient turntable azimuth span for mat-free calibration: {az_span_deg:.1f} deg < {_MIN_MAT_FREE_AZIMUTH_SPAN_DEG:.0f} deg."
        )

    pts_rk = np.vstack([p["pos_rk"] for p in paired])  # (N, 3)
    pts_spread = float(np.max(np.linalg.norm(pts_rk - pts_rk.mean(axis=0), axis=1)))
    if not math.isfinite(pts_spread) or pts_spread < 1e-6:
        raise ValueError("Degenerate camera trajectory: all RK camera positions are coincident.")

    # 1. Fit turntable axis normal via weighted SVD over elevation rings
    ring_bins: Dict[int, List[int]] = {}
    for idx, item in enumerate(paired):
        ring_bins.setdefault(int(round(item["arm_deg"] * 10.0)), []).append(idx)

    normal_accum = np.zeros(3, dtype=np.float64)
    for idxs in ring_bins.values():
        if len(idxs) >= 3:
            rp_pts = pts_rk[idxs]
            _, _, Vt = np.linalg.svd(rp_pts - rp_pts.mean(axis=0), full_matrices=False)
            n_vec = Vt[-1]
            # Orient consistently against accumulator (or RK +Y up)
            ref = normal_accum if float(np.linalg.norm(normal_accum)) > 1e-8 else np.array([0.0, 1.0, 0.0])
            if float(np.dot(n_vec, ref)) < 0.0:
                n_vec = -n_vec
            normal_accum += n_vec * float(len(idxs))

    if float(np.linalg.norm(normal_accum)) < 1e-8:
        _, _, Vt_all = np.linalg.svd(pts_rk - pts_rk.mean(axis=0), full_matrices=False)
        axis_rk = Vt_all[-1]
    else:
        axis_rk = normal_accum / float(np.linalg.norm(normal_accum))

    # Enforce +Z up toward elevated cameras
    sorted_ring_keys = sorted(ring_bins.keys())
    if len(sorted_ring_keys) >= 2:
        low_proj = float(np.mean(pts_rk[ring_bins[sorted_ring_keys[0]]] @ axis_rk))
        high_proj = float(np.mean(pts_rk[ring_bins[sorted_ring_keys[-1]]] @ axis_rk))
        if high_proj < low_proj:
            axis_rk = -axis_rk
    else:
        # Single elevation ring: align with RealityKit gravity +Y (fallback +Z)
        if abs(axis_rk[1]) >= abs(axis_rk[2]):
            if axis_rk[1] < 0.0:
                axis_rk = -axis_rk
        elif axis_rk[2] < 0.0:
            axis_rk = -axis_rk

    # Build proper SO(3) rotation R_rk_to_mat with rows [e1, e2, axis_rk] (det == +1)
    e1_rk, e2_rk, axis_rk = _orthonormal_basis_from_z(axis_rk)
    R_rk_to_mat = _project_so3(np.vstack([e1_rk, e2_rk, axis_rk]))
    axis_rk = R_rk_to_mat[2]

    # Fit 2D circle center in the turntable plane to anchor platter XY origin
    c2d_accum = np.zeros(2, dtype=np.float64)
    c2d_w = 0.0
    ring_radii: List[float] = []
    for idxs in ring_bins.values():
        if len(idxs) >= 3:
            rp_pts = pts_rk[idxs]
            p2d = np.column_stack([rp_pts @ R_rk_to_mat[0], rp_pts @ R_rk_to_mat[1]])
            c2d, rad = _fit_circle_2d(p2d)
            c2d_accum += c2d * float(len(idxs))
            c2d_w += float(len(idxs))
            ring_radii.append(rad)
    if c2d_w > 0.0:
        c2d_mean = c2d_accum / c2d_w
    else:
        p2d_all = np.column_stack([pts_rk @ R_rk_to_mat[0], pts_rk @ R_rk_to_mat[1]])
        c2d_mean, rad_all = _fit_circle_2d(p2d_all)
        ring_radii.append(rad_all)

    axis_xy_rk = c2d_mean[0] * R_rk_to_mat[0] + c2d_mean[1] * R_rk_to_mat[1]

    # Convert RealityKit/OpenGL camera rotations (-Z forward) to OpenCV (+Z forward) if needed
    mean_cam_center_rk = pts_rk.mean(axis=0)
    z_dots: List[float] = []
    for item in paired:
        R_raw = item["R_c2w_raw"]
        if R_raw is not None:
            to_center = mean_cam_center_rk - item["pos_rk"]
            z_dots.append(float(np.dot(R_raw[:, 2], to_center)))
    is_opengl_cam = bool(z_dots and float(np.mean(z_dots)) < 0.0)
    gl_to_cv = np.diag([1.0, -1.0, -1.0])

    # Estimate platter Z origin along axis_rk (intersection of optical rays or elevation trigonometry)
    ray_z_votes: List[float] = []
    for item in paired:
        R_raw = item["R_c2w_raw"]
        if R_raw is not None:
            R_cv = _project_so3(R_raw @ gl_to_cv) if is_opengl_cam else R_raw
            item["R_cv_to_rk"] = R_cv
            fwd = R_cv[:, 2]
            # Closest point on turntable axis line (axis_xy_rk + s * axis_rk) to ray (pos_rk + t * fwd)
            d_vec = item["pos_rk"] - axis_xy_rk
            b_dot = float(np.dot(fwd, axis_rk))
            denom = 1.0 - b_dot * b_dot
            if denom > 1e-4:
                s_axis = (float(np.dot(d_vec, axis_rk)) - b_dot * float(np.dot(d_vec, fwd))) / denom
                t_ray = (b_dot * float(np.dot(d_vec, axis_rk)) - float(np.dot(d_vec, fwd))) / denom
                if t_ray > 0.0 and math.isfinite(s_axis):
                    ray_z_votes.append(s_axis)
        else:
            item["R_cv_to_rk"] = None

    cam_z_projs = pts_rk @ axis_rk
    min_cam_z = float(np.min(cam_z_projs))
    if ray_z_votes:
        platter_z_rk = float(np.median(ray_z_votes))
        # Ensure platter Z stays below all cameras
        if platter_z_rk >= min_cam_z - 1e-4:
            platter_z_rk = min_cam_z - max(float(np.median(ring_radii)) * 0.25, 1e-3)
    else:
        min_arm_deg = max(5.0, min(80.0, float(sorted_ring_keys[0]) / 10.0))
        platter_z_rk = min_cam_z - max(float(np.median(ring_radii)) * math.tan(math.radians(min_arm_deg)), 1e-3)

    origin_rk = axis_xy_rk + platter_z_rk * axis_rk

    # 2. Resolve metric scale honestly (explicit > LiDAR depth > unscaled RK nominal meters)
    scale_source = "unscaled_rk"
    resolved_scale = 1000.0
    if scale_mm_per_unit is not None:
        resolved_scale = float(scale_mm_per_unit)
        scale_source = "explicit_scale"
    elif depth_samples_mm is not None:
        ratios: List[float] = []
        if isinstance(depth_samples_mm, dict):
            d_exact: Dict[str, float] = {}
            d_base: Dict[str, float] = {}
            d_stem: Dict[str, float] = {}
            for dk, dv in depth_samples_mm.items():
                raw_d = dv.get("depth_mm") if isinstance(dv, dict) else dv
                df = _to_finite_float(raw_d)
                if df is None or not (10.0 <= df <= 10_000.0):
                    continue
                d_exact[str(dk)] = df
                dp = Path(str(dk))
                d_base[dp.name.lower()] = df
                d_stem[dp.stem.lower()] = df
            d_lookup = (d_exact, d_base, d_stem)
            for item in paired:
                dm = _lookup_key_value(d_lookup, item["entry"])
                if dm is None:
                    continue
                d_rk = float(np.linalg.norm(item["pos_rk"] - origin_rk))
                if d_rk > 1e-6:
                    ratios.append(float(dm) / d_rk)
        elif isinstance(depth_samples_mm, (list, tuple)):
            for item, dv in zip(paired, depth_samples_mm, strict=False):
                raw_d = dv.get("depth_mm") if isinstance(dv, dict) else dv
                df = _to_finite_float(raw_d)
                if df is None or not (10.0 <= df <= 10_000.0):
                    continue
                d_rk = float(np.linalg.norm(item["pos_rk"] - origin_rk))
                if d_rk > 1e-6:
                    ratios.append(float(df) / d_rk)

        if len(ratios) >= 3:
            med_ratio = float(np.median(ratios))
            if math.isfinite(med_ratio) and med_ratio > 0.0:
                resolved_scale = med_ratio
                scale_source = "lidar_depth"

    # 3. Convert to platter-aligned millimeter T_mat_to_cam observations and run solve_rig_kinematics
    obs_list: List[Dict[str, Any]] = []
    for item in paired:
        cam_pos_mm = resolved_scale * (R_rk_to_mat @ (item["pos_rk"] - origin_rk))
        R_cv = item.get("R_cv_to_rk")
        if R_cv is not None:
            R_c2m = _project_so3(R_rk_to_mat @ R_cv)
            R_m2c = R_c2m.T
            t_m2c = -(R_m2c @ cam_pos_mm)
            T = np.eye(4, dtype=np.float64)
            T[:3, :3] = R_m2c
            T[:3, 3] = t_m2c
            obs_list.append({
                "turntable_deg": item["turntable_deg"],
                "arm_deg": item["arm_deg"],
                "T_mat_to_cam": T.tolist(),
            })
        else:
            obs_list.append({
                "turntable_deg": item["turntable_deg"],
                "arm_deg": item["arm_deg"],
                "camera_center_mm": cam_pos_mm.tolist(),
            })

    cal = solve_rig_kinematics(obs_list, device_fingerprint=device_fingerprint)
    cal["calibration_source"] = "mat_free_rk_poses"
    cal["scale_source"] = scale_source
    cal["scale_mm_per_unit"] = round(float(resolved_scale), 6)
    cal["reprojection_rms_mm"] = cal["rms_mm"]
    cal["rk_pose_count"] = len(obs_list)
    cal["azimuth_span_deg"] = round(float(az_span_deg), 2)
    cal["R_rk_to_mat"] = [[round(float(x), 7) for x in row] for row in R_rk_to_mat.tolist()]
    cal["origin_rk"] = [round(float(x), 6) for x in origin_rk.tolist()]
    return cal


def _norm_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    s = str(val).strip().lower()
    return s if s else None


def _to_finite_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def check_calibration_compatibility(
    saved_cal: Optional[Dict[str, Any]],
    current_fingerprint: Optional[Dict[str, Any]],
    *,
    zoom_tol: float = _DEFAULT_ZOOM_TOL,
    focus_tol: float = _DEFAULT_FOCUS_TOL,
) -> Dict[str, Any]:
    """Return detailed compatibility report comparing a saved rig calibration against current device/optics."""
    reasons: List[str] = []
    mismatched_fields: List[str] = []

    if not isinstance(saved_cal, dict) or not saved_cal:
        return {"compatible": False, "reasons": ["No saved rig calibration present."], "mismatched_fields": ["calibration"]}

    if saved_cal.get("valid") is False or saved_cal.get("status") == "fail":
        reasons.append(f"Saved rig calibration failed quality gate (status={saved_cal.get('status')}).")
        mismatched_fields.append("status")

    saved_fp = saved_cal.get("device_fingerprint")
    if not isinstance(saved_fp, dict) or not saved_fp:
        reasons.append("Saved rig calibration is missing device_fingerprint metadata.")
        mismatched_fields.append("device_fingerprint")
        return {"compatible": False, "reasons": reasons, "mismatched_fields": mismatched_fields}

    if not isinstance(current_fingerprint, dict) or not current_fingerprint:
        reasons.append("Current device fingerprint is missing.")
        mismatched_fields.append("device_fingerprint")
        return {"compatible": False, "reasons": reasons, "mismatched_fields": mismatched_fields}

    for field in ("phone_model", "lens", "rig_profile"):
        sv = _norm_str(saved_fp.get(field))
        cv = _norm_str(current_fingerprint.get(field))
        if sv is None or cv is None or sv != cv:
            mismatched_fields.append(field)
            reasons.append(f"{field} mismatch: calibrated='{saved_fp.get(field)}' vs current='{current_fingerprint.get(field)}'.")

    s_zoom = _to_finite_float(saved_fp.get("zoom_factor"))
    c_zoom = _to_finite_float(current_fingerprint.get("zoom_factor"))
    if s_zoom is None or c_zoom is None or abs(s_zoom - c_zoom) > float(zoom_tol):
        mismatched_fields.append("zoom_factor")
        reasons.append(f"zoom_factor mismatch: calibrated={s_zoom} vs current={c_zoom}.")

    # Optional focus_position: if either side specifies a locked focus position, enforce match within tolerance
    s_focus = _to_finite_float(saved_fp.get("focus_position"))
    c_focus = _to_finite_float(current_fingerprint.get("focus_position"))
    if s_focus is not None or c_focus is not None:
        if s_focus is None or c_focus is None or abs(s_focus - c_focus) > float(focus_tol):
            mismatched_fields.append("focus_position")
            reasons.append(f"focus_position mismatch: calibrated={s_focus} vs current={c_focus}.")

    return {
        "compatible": len(reasons) == 0,
        "reasons": reasons,
        "mismatched_fields": mismatched_fields,
    }


def is_calibration_compatible(
    saved_cal: Optional[Dict[str, Any]],
    current_fingerprint: Optional[Dict[str, Any]],
    *,
    zoom_tol: float = _DEFAULT_ZOOM_TOL,
    focus_tol: float = _DEFAULT_FOCUS_TOL,
) -> bool:
    """Return True iff `saved_cal` is valid and matches `current_fingerprint` optics & rig profile."""
    return bool(
        check_calibration_compatibility(
            saved_cal,
            current_fingerprint,
            zoom_tol=zoom_tol,
            focus_tol=focus_tol,
        )["compatible"]
    )
