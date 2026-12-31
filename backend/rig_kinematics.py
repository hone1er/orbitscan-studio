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
_WIDE_SENSOR_CROP_ZOOM_MIN = 0.95
_WIDE_SENSOR_CROP_ZOOM_MAX = 2.05
_WIDE_LENS_LABELS = frozenset({"wide", "wide_1x", "rear_48mp", "rear48mp", "main"})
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


def _rodrigues_vec(R: np.ndarray) -> np.ndarray:
    """Return 3-element Rodrigues rotation vector for proper 3x3 rotation matrix `R`."""
    rv, _ = cv2.Rodrigues(_project_so3(R))
    return np.asarray(rv, dtype=np.float64).reshape(3)


def _gram_schmidt_perp_frame(u_vec: np.ndarray, ref_e1: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Build smooth orthonormal tangent vectors `(e1, e2)` perpendicular to unit `u_vec`."""
    u = np.asarray(u_vec, dtype=np.float64).reshape(3)
    e1 = np.asarray(ref_e1, dtype=np.float64).reshape(3)
    e1 = e1 - float(np.dot(e1, u)) * u
    n = float(np.linalg.norm(e1))
    if n < 1e-8:
        e1_fb, e2_fb, _ = _orthonormal_basis_from_z(u)
        return e1_fb, e2_fb
    e1 /= n
    e2 = np.cross(u, e1)
    e2 /= max(float(np.linalg.norm(e2)), 1e-12)
    return e1, e2


def _effective_arm_angle_deg(
    arm_deg: float,
    angle_scale: float = 1.0,
    sag_cos_deg: float = 0.0,
) -> float:
    """Return effective elevation angle (deg) with linear scaling + cosine gravity-sag release."""
    a = float(arm_deg)
    return float(angle_scale) * a + float(sag_cos_deg) * (math.cos(math.radians(a)) - 1.0)


def _is_arm_mapping_monotonic(angle_scale: float, sag_cos_deg: float) -> bool:
    """Ensure d(arm_eff)/d(arm_deg) stays strongly positive across the full travel range."""
    if not (math.isfinite(angle_scale) and math.isfinite(sag_cos_deg)):
        return False
    scale_rad = math.pi / 180.0
    for a in (15.0, 30.0, 45.0, 60.0, 75.0, 85.0):
        deriv = float(angle_scale) - float(sag_cos_deg) * scale_rad * math.sin(math.radians(a))
        if deriv < 0.45:
            return False
    return True


def _arm_rot_axis(
    arm_axis_unit: np.ndarray,
    turntable_axis_unit: np.ndarray,
    rot_axis_az_offset_deg: float = 0.0,
) -> np.ndarray:
    """Rotate the elevation arm's orientation axis around the turntable axis by `rot_axis_az_offset_deg`."""
    u = np.asarray(arm_axis_unit, dtype=np.float64).reshape(3)
    u = u / max(float(np.linalg.norm(u)), 1e-12)
    az_deg = float(rot_axis_az_offset_deg)
    if not math.isfinite(az_deg) or abs(az_deg) < 1e-9:
        return u
    a = np.asarray(turntable_axis_unit, dtype=np.float64).reshape(3)
    a = a / max(float(np.linalg.norm(a)), 1e-12)
    u_rot = _rodrigues_matrix(a, math.radians(az_deg)) @ u
    return u_rot / max(float(np.linalg.norm(u_rot)), 1e-12)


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
    arm_angle_scale: float = 1.0,
    arm_sag_cos_deg: float = 0.0,
) -> np.ndarray:
    """Compute predicted camera centers in the rotating mat frame for all observations."""
    n = len(turntable_deg)
    preds = np.empty((n, 3), dtype=np.float64)
    for i in range(n):
        eff_arm = _effective_arm_angle_deg(float(arm_deg[i]), arm_angle_scale, arm_sag_cos_deg)
        R_arm = _rodrigues_matrix(arm_axis_unit, arm_sign * math.radians(eff_arm))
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

    valid_rot_ring_keys = [
        k for k in ring_keys_sorted if any(rotations[i] is not None for i in ring_bins[k])
    ]
    use_rot_coupling = bool(n_elevs >= 2 and len(valid_rot_ring_keys) >= 2)
    arm_angle_scale_init = 1.0
    rot_arm_axis_init: Optional[np.ndarray] = None

    if use_rot_coupling:
        ring_rots: Dict[int, np.ndarray] = {}
        for k in valid_rot_ring_keys:
            samples_k = [
                _rodrigues_matrix(axis_init, -best_tt_sign * math.radians(float(tt_deg[i]))) @ rotations[i]
                for i in ring_bins[k]
                if rotations[i] is not None
            ]
            if samples_k:
                ring_rots[k] = _project_so3(np.mean(samples_k, axis=0))
        if len(ring_rots) >= 2:
            k_lo = min(ring_rots.keys())
            k_hi = max(ring_rots.keys())
            d_arm_deg = (k_hi - k_lo) / 10.0
            R_rel = ring_rots[k_hi] @ ring_rots[k_lo].T
            rv_rel = _rodrigues_vec(R_rel)
            theta_rel = float(np.linalg.norm(rv_rel))
            if theta_rel > 1e-4 and abs(d_arm_deg) > 1e-3:
                rot_arm_axis_init = rv_rel / theta_rel
                arm_angle_scale_init = float(np.clip(math.degrees(theta_rel) / abs(d_arm_deg), 0.85, 1.15))
            else:
                use_rot_coupling = False
        else:
            use_rot_coupling = False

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
        best_arm_sign = 1.0
        if use_rot_coupling and rot_arm_axis_init is not None:
            arm_axis_init = rot_arm_axis_init.copy()
            best_arm_sign = 1.0
            a_e1, a_e2, _ = _orthonormal_basis_from_z(arm_axis_init)
            p_arm_2d = np.column_stack([ring_means @ a_e1, ring_means @ a_e2])
            c_arm_2d, _ = _fit_circle_2d(p_arm_2d)
            u_proj = float(np.mean(ring_means @ arm_axis_init))
            pivot_init = c_arm_2d[0] * a_e1 + c_arm_2d[1] * a_e2 + u_proj * arm_axis_init
            unrot_offsets = np.array(
                [
                    _rodrigues_matrix(
                        arm_axis_init,
                        -best_arm_sign * math.radians(arm_angle_scale_init * float(ring_arms[k])),
                    )
                    @ (ring_means[k] - pivot_init)
                    for k in range(n_elevs)
                ],
                dtype=np.float64,
            )
            cam_offset_init = unrot_offsets.mean(axis=0)
        else:
            # Fit 2D circle in the arm plane
            a_e1, a_e2, _ = _orthonormal_basis_from_z(arm_axis_init)
            p_arm_2d = np.column_stack([ring_means @ a_e1, ring_means @ a_e2])
            c_arm_2d, _ = _fit_circle_2d(p_arm_2d)
            # Keep out-of-plane coordinate at mean projection along arm_axis_init
            u_proj = float(np.mean(ring_means @ arm_axis_init))
            pivot_init = c_arm_2d[0] * a_e1 + c_arm_2d[1] * a_e2 + u_proj * arm_axis_init
            # Detect arm rotation sign (+1 vs -1)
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
        if use_rot_coupling and rot_arm_axis_init is not None:
            arm_axis_init = rot_arm_axis_init.copy()
            best_arm_sign = 1.0
        else:
            # Two distinct elevations: construct arm plane from (center_init, ring_means[0], ring_means[1])
            v0 = ring_means[0] - center_init
            v1 = ring_means[1] - center_init
            u_raw = np.cross(v0, v1)
            u_orth = u_raw - float(np.dot(u_raw, axis_init)) * axis_init
            if float(np.linalg.norm(u_orth)) < 1e-6:
                u_orth = np.cross(axis_init, v0)
            if float(np.linalg.norm(u_orth)) < 1e-6:
                u_orth = e2.copy()
            arm_axis_init = u_orth / float(np.linalg.norm(u_orth))
            best_arm_sign = 1.0
        # Exact 2-point arc center for known angle separation dphi
        dphi_rad = math.radians(arm_angle_scale_init * float(ring_arms[1] - ring_arms[0]))
        chord = ring_means[1] - ring_means[0]
        mid = 0.5 * (ring_means[0] + ring_means[1])
        if abs(math.sin(0.5 * dphi_rad)) > 1e-4:
            # Perpendicular bisector direction in arm plane
            perp = np.cross(arm_axis_init, chord)
            perp_len = float(np.linalg.norm(perp))
            if perp_len > 1e-6:
                perp_u = perp / perp_len
                h_dist = 0.5 * float(np.linalg.norm(chord)) / math.tan(0.5 * dphi_rad)
                if use_rot_coupling:
                    pivot_init = mid + h_dist * perp_u
                else:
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
            arm_axis_init,
            -best_arm_sign * math.radians(arm_angle_scale_init * float(ring_arms[0])),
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

    # Canonicalize cam_offset_init perpendicular to arm_axis_init for n_elevs >= 2
    # (eliminates the 1-DoF redundant slide along arm_axis_init).
    ax_e1, ax_e2, ax_z0 = _orthonormal_basis_from_z(axis_init)
    ar_e1, ar_e2, ar_z0 = _orthonormal_basis_from_z(arm_axis_init)
    if n_elevs >= 2:
        par = float(np.dot(cam_offset_init, ar_z0))
        pivot_init = pivot_init + par * ar_z0
        cam_offset_init = cam_offset_init - par * ar_z0
    o1_init = float(np.dot(cam_offset_init, ar_e1))
    o2_init = float(np.dot(cam_offset_init, ar_e2))

    # Initialize R_cam_to_arm when rotation coupling is active
    R_c2a_init = np.eye(3, dtype=np.float64)
    if use_rot_coupling:
        c2a_samples: List[np.ndarray] = []
        for i, R_c2m in enumerate(rotations):
            if R_c2m is None:
                continue
            R_tt_inv = _rodrigues_matrix(axis_init, -best_tt_sign * math.radians(float(tt_deg[i])))
            R_arm_inv = _rodrigues_matrix(
                arm_axis_init,
                -best_arm_sign * math.radians(arm_angle_scale_init * float(arm_deg[i])),
            )
            c2a_samples.append(R_arm_inv @ R_tt_inv @ R_c2m)
        if c2a_samples:
            R_c2a_init = _project_so3(np.mean(c2a_samples, axis=0))

    # 5. SciPy nonlinear least-squares polish (two-stage sag_cos_deg gating kills collinear hallucination)
    allow_sag = bool(n_elevs >= 4 and use_rot_coupling)
    rot_weight_mm_per_rad = 150.0
    valid_rot_indices = [i for i, r in enumerate(rotations) if r is not None]

    def _solve_stage(enable_sag: bool):
        use_sag = bool(enable_sag and allow_sag)

        def _unpack(
            x: np.ndarray,
        ) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float, np.ndarray, float]:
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
                cur_e1, cur_e2 = _gram_schmidt_perp_frame(u_vec, ar_e1)
                off_vec = float(x[9]) * cur_e1 + float(x[10]) * cur_e2
                if use_rot_coupling:
                    a_scale = float(x[11])
                    cr = np.array([float(x[12]), float(x[13]), float(x[14])], dtype=np.float64)
                    cn = float(np.linalg.norm(cr))
                    R_c2a = R_c2a_init @ (_rodrigues_matrix(cr / cn, cn) if cn > 1e-12 else np.eye(3, dtype=np.float64))
                    sag_cos = float(x[15]) if use_sag else 0.0
                else:
                    a_scale = 1.0
                    R_c2a = R_c2a_init
                    sag_cos = 0.0
            else:
                p_vec = c_vec.copy()
                u_vec = ar_z0.copy()
                off_vec = np.array([float(x[4]), float(x[5]), float(x[6])], dtype=np.float64)
                a_scale = 1.0
                R_c2a = R_c2a_init
                sag_cos = 0.0
            return c_vec, a_vec, p_vec, u_vec, off_vec, a_scale, R_c2a, sag_cos

        if n_elevs >= 2 and use_rot_coupling:
            x0_list = [
                center_init[0], center_init[1], 0.0, 0.0,
                pivot_init[0], pivot_init[1], pivot_init[2], 0.0, 0.0,
                o1_init, o2_init,
                float(np.clip(arm_angle_scale_init, 0.76, 1.24)),
                0.0, 0.0, 0.0,
            ]
            lb_list = [-np.inf, -np.inf, -1.0, -1.0, -np.inf, -np.inf, -np.inf, -1.0, -1.0, -np.inf, -np.inf, 0.75, -1.0, -1.0, -1.0]
            ub_list = [np.inf, np.inf, 1.0, 1.0, np.inf, np.inf, np.inf, 1.0, 1.0, np.inf, np.inf, 1.25, 1.0, 1.0, 1.0]
            if use_sag:
                x0_list.append(0.0)
                lb_list.append(-25.0)
                ub_list.append(25.0)
            x0 = np.array(x0_list, dtype=np.float64)
            lb = np.array(lb_list, dtype=np.float64)
            ub = np.array(ub_list, dtype=np.float64)
        elif n_elevs >= 2:
            x0 = np.array(
                [
                    center_init[0], center_init[1], 0.0, 0.0,
                    pivot_init[0], pivot_init[1], pivot_init[2], 0.0, 0.0,
                    o1_init, o2_init,
                ],
                dtype=np.float64,
            )
            lb = np.full(len(x0), -np.inf, dtype=np.float64)
            ub = np.full(len(x0), np.inf, dtype=np.float64)
        else:
            x0 = np.array(
                [
                    center_init[0], center_init[1], 0.0, 0.0,
                    cam_offset_init[0], cam_offset_init[1], cam_offset_init[2],
                ],
                dtype=np.float64,
            )
            lb = np.full(len(x0), -np.inf, dtype=np.float64)
            ub = np.full(len(x0), np.inf, dtype=np.float64)

        def _residuals(x: np.ndarray) -> np.ndarray:
            c_vec, a_vec, p_vec, u_vec, off_vec, a_scale, R_c2a, sag_cos = _unpack(x)
            pred = _forward_camera_centers(
                tt_deg, arm_deg, c_vec, a_vec, best_tt_sign, p_vec, u_vec, best_arm_sign, off_vec, a_scale, sag_cos
            )
            parts: List[np.ndarray] = [(pred - pts).reshape(-1)]
            if use_rot_coupling:
                rot_res = np.empty(len(valid_rot_indices) * 3, dtype=np.float64)
                for j, idx in enumerate(valid_rot_indices):
                    R_tt = _rodrigues_matrix(a_vec, best_tt_sign * math.radians(float(tt_deg[idx])))
                    eff_arm = _effective_arm_angle_deg(float(arm_deg[idx]), a_scale, sag_cos)
                    R_arm = _rodrigues_matrix(u_vec, best_arm_sign * math.radians(eff_arm))
                    R_pred = R_tt @ R_arm @ R_c2a
                    rot_res[j * 3 : (j + 1) * 3] = rot_weight_mm_per_rad * _rodrigues_vec(R_pred.T @ rotations[idx])
                parts.append(rot_res)
                if n_elevs >= 2:
                    parts.append(np.array([15.0 * float(np.dot(u_vec, a_vec))], dtype=np.float64))
                if use_sag:
                    parts.append(np.array([0.10 * sag_cos], dtype=np.float64))
            return np.concatenate(parts)

        opt = least_squares(_residuals, x0, bounds=(lb, ub), method="trf", ftol=1e-11, xtol=1e-11, gtol=1e-11, max_nfev=400)
        x_sol = opt.x if (opt.x is not None and np.all(np.isfinite(opt.x))) else x0
        unpacked = _unpack(x_sol)
        c_s, a_s, p_s, u_s, off_s, s_s, _R_s, sag_s = unpacked
        if not _is_arm_mapping_monotonic(s_s, sag_s):
            sag_s = 0.0
        sign_s = best_tt_sign
        if a_s[2] < 0:
            a_s = -a_s
            sign_s = -sign_s
        pred_s = _forward_camera_centers(
            tt_deg, arm_deg, c_s, a_s, sign_s, p_s, u_s, best_arm_sign, off_s, s_s, sag_s
        )
        rms_s = float(np.sqrt(np.mean(np.sum((pred_s - pts) ** 2, axis=1))))
        return rms_s, (c_s, a_s, p_s, u_s, off_s, s_s, sag_s, sign_s), _unpack, _residuals, x_sol, lb, ub

    rms_nosag, params_stage, _unpack, _residuals, x_sol, lb, ub = _solve_stage(enable_sag=False)
    if allow_sag:
        rms_sag, params_sag, unpack_sag, res_sag, x_sag, lb_sag, ub_sag = _solve_stage(enable_sag=True)
        if math.isfinite(rms_sag) and rms_sag < rms_nosag * 0.95:
            params_stage, _unpack, _residuals, x_sol, lb, ub = (
                params_sag, unpack_sag, res_sag, x_sag, lb_sag, ub_sag
            )

    center_mm, axis_unit, pivot_mm, arm_axis_unit, cam_offset_mm, arm_angle_scale, arm_sag_cos_deg, best_tt_sign = params_stage

    pred_pts = _forward_camera_centers(
        tt_deg, arm_deg, center_mm, axis_unit, best_tt_sign, pivot_mm, arm_axis_unit, best_arm_sign, cam_offset_mm, arm_angle_scale, arm_sag_cos_deg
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
            bounds=(lb, ub),
            method="trf",
            loss="soft_l1",
            f_scale=1.0,
            ftol=1e-11,
            xtol=1e-11,
            gtol=1e-11,
            max_nfev=400,
        )
        if opt_rob.x is not None and np.all(np.isfinite(opt_rob.x)):
            c_r, a_r, p_r, u_r, off_r, s_r, _R_r, sag_r = _unpack(opt_rob.x)
            if not _is_arm_mapping_monotonic(s_r, sag_r):
                sag_r = 0.0
            sign_r = best_tt_sign
            if a_r[2] < 0:
                a_r = -a_r
                sign_r = -sign_r
            pred_r = _forward_camera_centers(tt_deg, arm_deg, c_r, a_r, sign_r, p_r, u_r, best_arm_sign, off_r, s_r, sag_r)
            errs_r = np.linalg.norm(pred_r - pts, axis=1)
            med_r = float(np.median(errs_r))
            thr_r = max(1.5, 3.0 * med_r)
            mask_r = errs_r <= thr_r
            inliers_r = int(np.sum(mask_r))
            if inliers_r >= 6:
                inlier_rms_r = float(np.sqrt(np.mean(errs_r[mask_r] ** 2)))
                if inlier_rms_r <= all_obs_rms_mm:
                    center_mm, axis_unit, best_tt_sign = c_r, a_r, sign_r
                    pivot_mm, arm_axis_unit, cam_offset_mm, arm_angle_scale, arm_sag_cos_deg = p_r, u_r, off_r, s_r, sag_r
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
        eff_arm_i = _effective_arm_angle_deg(float(arm_deg[i]), arm_angle_scale, arm_sag_cos_deg)
        R_arm_inv = _rodrigues_matrix(
            arm_axis_unit,
            -best_arm_sign * math.radians(eff_arm_i),
        )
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
            "angle_scale": round(float(arm_angle_scale), 6),
            "sag_cos_deg": round(float(arm_sag_cos_deg), 4),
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


def _normalize_calibration_correspondences(
    frame_entries: Sequence[Dict[str, Any]],
) -> Tuple[int, int, List[Dict[str, Any]]]:
    """Validate and rescale mixed-resolution calibration correspondences sharing an aspect ratio."""
    by_aspect: Dict[float, List[Dict[str, Any]]] = {}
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
        aspect_key = round(float(w) / float(h), 2)
        by_aspect.setdefault(aspect_key, []).append(
            {
                "rig_pose": rp,
                "obj": obj_arr,
                "img": img_arr,
                "w": w,
                "h": h,
                "K_init": K_init,
                "marker_polarity": entry.get("marker_polarity"),
                "mat_layout": entry.get("mat_layout"),
                "frame_id": entry.get("frame_id"),
                "detected_markers": entry.get("detected_markers"),
            }
        )

    if not by_aspect:
        return 0, 0, []

    _, raw_group = max(
        by_aspect.items(),
        key=lambda kv: (len(kv[1]), sum(len(x["obj"]) for x in kv[1])),
    )
    size_counts: Dict[Tuple[int, int], int] = {}
    for x in raw_group:
        sz = (x["w"], x["h"])
        size_counts[sz] = size_counts.get(sz, 0) + 1
    (w_ref, h_ref), _ = max(
        size_counts.items(),
        key=lambda kv: (kv[1], kv[0][0] * kv[0][1]),
    )

    normalized: List[Dict[str, Any]] = []
    for x in raw_group:
        sx = float(w_ref) / float(x["w"])
        sy = float(h_ref) / float(x["h"])
        img_scaled = x["img"].copy()
        K_scaled = x["K_init"].copy()
        if abs(sx - 1.0) > 1e-9 or abs(sy - 1.0) > 1e-9:
            img_scaled[:, 0] *= sx
            img_scaled[:, 1] *= sy
            K_scaled[0, :] *= sx
            K_scaled[1, :] *= sy
        normalized.append(
            {
                "rig_pose": x["rig_pose"],
                "obj": x["obj"],
                "img": img_scaled,
                "K_init": K_scaled,
                "marker_polarity": x["marker_polarity"],
                "mat_layout": x["mat_layout"],
                "frame_id": x["frame_id"],
                "detected_markers": x["detected_markers"],
            }
        )
    return int(w_ref), int(h_ref), normalized


def refine_calibration_observations_with_joint_intrinsics(
    frame_entries: Sequence[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Jointly solve scalar focal length + `(k1, k2)` across multi-angle planar calibration frames
    and re-solve each frame's 6-DoF `T_mat_to_cam` pose using the refined intrinsics.

    Each entry in `frame_entries` contains `rig_pose`, `obj_pts_mm`, `img_pts_px`,
    `image_size` `(W, H)`, `K_init` `(3, 3)`, and optional `marker_polarity`, `mat_layout`,
    `frame_id`, `detected_markers`.
    """
    w, h, group = _normalize_calibration_correspondences(frame_entries)
    if not group:
        return [], None
    total_corners = sum(len(x["obj"]) for x in group)
    if len(group) < 4 or total_corners < 48:
        return [], None

    f0 = float(np.median([float(x["K_init"][0, 0]) for x in group]))
    K_guess_center = np.array([[f0, 0.0, w / 2.0], [0.0, f0, h / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    cx_vals = [float(x["K_init"][0, 2]) for x in group if math.isfinite(float(x["K_init"][0, 2]))]
    cy_vals = [float(x["K_init"][1, 2]) for x in group if math.isfinite(float(x["K_init"][1, 2]))]
    cx_init = float(np.median(cx_vals)) if cx_vals else (w / 2.0)
    cy_init = float(np.median(cy_vals)) if cy_vals else (h / 2.0)
    cx_init = min(0.58 * w, max(0.42 * w, cx_init))
    cy_init = min(0.58 * h, max(0.42 * h, cy_init))
    K_guess_pp = np.array([[f0, 0.0, cx_init], [0.0, f0, cy_init], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist_guess = np.zeros((5, 1), dtype=np.float64)

    use_k3 = bool(len(group) >= 12 and total_corners >= 160)
    base_flags = (
        cv2.CALIB_USE_INTRINSIC_GUESS
        | cv2.CALIB_FIX_ASPECT_RATIO
        | cv2.CALIB_ZERO_TANGENT_DIST
    )
    obj_list = [x["obj"].astype(np.float32) for x in group]
    img_list = [x["img"].astype(np.float32) for x in group]

    def _run_cam_cal(enable_k3: bool, free_pp: bool = False, objs=None, imgs=None):
        f_use = base_flags
        if not free_pp:
            f_use = f_use | cv2.CALIB_FIX_PRINCIPAL_POINT
        if not enable_k3:
            f_use = f_use | cv2.CALIB_FIX_K3
        k_init_use = K_guess_pp if free_pp else K_guess_center
        use_objs = obj_list if objs is None else objs
        use_imgs = img_list if imgs is None else imgs
        rms_c, K_c, dist_c, rvecs_c, tvecs_c = cv2.calibrateCamera(
            use_objs, use_imgs, (w, h), k_init_use.copy(), dist_guess.copy(), flags=f_use
        )
        df = np.asarray(dist_c, dtype=np.float64).reshape(-1)
        fx_c = float(K_c[0, 0])
        cx_c = float(K_c[0, 2])
        cy_c = float(K_c[1, 2])
        k1_c = float(df[0]) if len(df) >= 1 else 0.0
        k2_c = float(df[1]) if len(df) >= 2 else 0.0
        k3_c = float(df[4]) if len(df) >= 5 else 0.0
        ok_c = (
            np.all(np.isfinite(K_c))
            and np.all(np.isfinite(df))
            and math.isfinite(rms_c)
            and 0.65 * f0 <= fx_c <= 1.45 * f0
            and abs(cx_c - w / 2.0) <= 0.08 * w
            and abs(cy_c - h / 2.0) <= 0.08 * h
            and abs(k1_c) < 0.8
            and abs(k2_c) < 1.5
            and abs(k3_c) < 2.0
        )
        return ok_c, rms_c, K_c, dist_c, df, rvecs_c, tvecs_c

    cal_ok = False
    used_k3 = False
    used_free_pp = False
    rms_px, K_cal, dist_cal, d_flat = 0.0, K_guess_center, dist_guess, np.zeros(5, dtype=np.float64)
    rvecs_cal: List[Any] = []
    tvecs_cal: List[Any] = []
    if use_k3:
        try:
            cal_ok, rms_px, K_cal, dist_cal, d_flat, rvecs_cal, tvecs_cal = _run_cam_cal(True, free_pp=False)
            if cal_ok:
                used_k3 = True
        except Exception:
            cal_ok = False
    if not cal_ok:
        try:
            cal_ok, rms_px, K_cal, dist_cal, d_flat, rvecs_cal, tvecs_cal = _run_cam_cal(False, free_pp=False)
            used_k3 = False
        except Exception:
            return [], None
    if not cal_ok:
        return [], None
    if use_k3:
        for try_k3 in (True, False):
            try:
                ok_pp, rms_pp, K_pp, dist_pp, df_pp, rv_pp, tv_pp = _run_cam_cal(try_k3, free_pp=True)
            except Exception:
                continue
            if ok_pp and rms_pp < rms_px:
                rms_px, K_cal, dist_cal, d_flat, rvecs_cal, tvecs_cal = rms_pp, K_pp, dist_pp, df_pp, rv_pp, tv_pp
                used_k3 = try_k3
                used_free_pp = True
                break

    # 1-pass per-corner spike pruning for glare/border mis-cornering outliers
    pruned_corner_count = 0
    pruned_obj_eval = [x["obj"] for x in group]
    pruned_img_eval = [x["img"] for x in group]
    if len(group) >= 8 and len(rvecs_cal) == len(group) and len(tvecs_cal) == len(group):
        frame_errs: List[np.ndarray] = []
        all_errs_parts: List[np.ndarray] = []
        for i in range(len(group)):
            proj_i, _ = cv2.projectPoints(group[i]["obj"], rvecs_cal[i], tvecs_cal[i], K_cal, dist_cal)
            errs_i = np.linalg.norm(proj_i.reshape(-1, 2) - group[i]["img"], axis=1)
            frame_errs.append(errs_i)
            all_errs_parts.append(errs_i)
        all_errs = np.concatenate(all_errs_parts) if all_errs_parts else np.zeros(0, dtype=np.float64)
        if len(all_errs) >= 48:
            med_c = float(np.median(all_errs))
            corner_thr = max(6.0, 3.0 * med_c)
            cand_objs_f32: List[np.ndarray] = []
            cand_imgs_f32: List[np.ndarray] = []
            cand_objs_f64: List[np.ndarray] = []
            cand_imgs_f64: List[np.ndarray] = []
            n_pruned = 0
            for i in range(len(group)):
                mask_i = frame_errs[i] <= corner_thr
                if int(np.sum(mask_i)) >= 12 and int(np.sum(mask_i)) < len(mask_i):
                    n_pruned += int(len(mask_i) - int(np.sum(mask_i)))
                    o_f64 = group[i]["obj"][mask_i]
                    im_f64 = group[i]["img"][mask_i]
                else:
                    o_f64 = group[i]["obj"]
                    im_f64 = group[i]["img"]
                cand_objs_f64.append(o_f64)
                cand_imgs_f64.append(im_f64)
                cand_objs_f32.append(o_f64.astype(np.float32))
                cand_imgs_f32.append(im_f64.astype(np.float32))
            if n_pruned > 0:
                try:
                    ok_p, rms_p, K_p, dist_p, df_p, _rv_p, _tv_p = _run_cam_cal(
                        used_k3, free_pp=used_free_pp, objs=cand_objs_f32, imgs=cand_imgs_f32
                    )
                    if ok_p and rms_p < rms_px:
                        rms_px, K_cal, dist_cal, d_flat = rms_p, K_p, dist_p, df_p
                        pruned_obj_eval = cand_objs_f64
                        pruned_img_eval = cand_imgs_f64
                        pruned_corner_count = n_pruned
                except Exception:
                    pass
    fx = float(K_cal[0, 0])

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
    for i, x in enumerate(group):
        obj_np = pruned_obj_eval[i]
        img_np = pruned_img_eval[i]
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
        "pruned_corner_count": pruned_corner_count,
        "marker_polarity": dom_polarity,
        "mat_layout": dom_layout,
    }
    return refined_obs, solved_intrinsics


def _evaluate_kinematic_2d_metrics(
    group: List[Dict[str, Any]],
    *,
    w_ref: int,
    h_ref: int,
    center_mm: np.ndarray,
    axis_unit: np.ndarray,
    tt_sign: float,
    pivot_mm: np.ndarray,
    arm_axis_unit: np.ndarray,
    arm_sign: float,
    angle_scale: float,
    cam_offset_mm: np.ndarray,
    R_c2a: np.ndarray,
    fx: float,
    k1: float,
    k2: float,
    k3: float = 0.0,
    sag_cos_deg: float = 0.0,
    cx: Optional[float] = None,
    cy: Optional[float] = None,
    rot_axis_az_offset_deg: float = 0.0,
) -> Dict[str, Any]:
    """Project all observed 2D ArUco corners through the rigid kinematic model via OpenCV."""
    cx_eff = float(w_ref / 2.0) if cx is None else float(cx)
    cy_eff = float(h_ref / 2.0) if cy is None else float(cy)
    K = np.array([[fx, 0.0, cx_eff], [0.0, fx, cy_eff], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist = np.array([k1, k2, 0.0, 0.0, k3], dtype=np.float64)
    u_rot = _arm_rot_axis(arm_axis_unit, axis_unit, rot_axis_az_offset_deg)

    sq_px_list: List[np.ndarray] = []
    sq_surf_list: List[np.ndarray] = []
    sq_ang_list: List[np.ndarray] = []
    frame_reproj_px: Dict[str, float] = {}

    for i, x in enumerate(group):
        rp = x["rig_pose"]
        tt_val = float(rp["turntable_deg"])
        arm_val = float(rp.get("arm_deg", 0.0) or 0.0)
        eff_arm = _effective_arm_angle_deg(arm_val, angle_scale, sag_cos_deg)
        R_arm_pos = _rodrigues_matrix(arm_axis_unit, arm_sign * math.radians(eff_arm))
        R_arm_rot = _rodrigues_matrix(u_rot, arm_sign * math.radians(eff_arm))
        R_tt = _rodrigues_matrix(axis_unit, tt_sign * math.radians(tt_val))
        cam_pos = center_mm + R_tt @ ((pivot_mm + R_arm_pos @ cam_offset_mm) - center_mm)
        R_c2m = R_tt @ R_arm_rot @ R_c2a
        R_m2c = R_c2m.T
        t_m2c = -R_m2c @ cam_pos
        rvec, _ = cv2.Rodrigues(R_m2c)
        obj = x["obj"]
        img = x["img"]
        proj, _ = cv2.projectPoints(obj, rvec, t_m2c, K, dist)
        diff = proj.reshape(-1, 2) - img
        err_sq = np.sum(diff * diff, axis=1)
        sq_px_list.append(err_sq)
        err_px = np.sqrt(err_sq)
        ang_rad = err_px / max(fx, 1e-6)
        sq_ang_list.append(ang_rad * ang_rad)
        P_cam = (R_m2c @ obj.T).T + t_m2c
        pos_mask = P_cam[:, 2] > 5.0
        if np.any(pos_mask):
            surf_mm = ang_rad[pos_mask] * P_cam[pos_mask, 2]
            sq_surf_list.append(surf_mm * surf_mm)
        fid = str(x["frame_id"]) if x.get("frame_id") is not None else f"idx_{i}"
        frame_reproj_px[fid] = round(float(np.sqrt(np.mean(err_sq))), 3)

    all_sq_px = np.concatenate(sq_px_list) if sq_px_list else np.zeros(1, dtype=np.float64)
    all_sq_ang = np.concatenate(sq_ang_list) if sq_ang_list else np.zeros(1, dtype=np.float64)
    all_sq_surf = np.concatenate(sq_surf_list) if sq_surf_list else np.zeros(1, dtype=np.float64)
    rms_px = float(np.sqrt(np.mean(all_sq_px)))
    scale_4k = 4032.0 / float(max(w_ref, h_ref))
    return {
        "kinematic_reproj_rms_px": rms_px,
        "kinematic_reproj_rms_4k_px": rms_px * scale_4k,
        "kinematic_surface_rms_mm": float(np.sqrt(np.mean(all_sq_surf))),
        "kinematic_angular_rms_deg": math.degrees(float(np.sqrt(np.mean(all_sq_ang)))),
        "frame_reproj_px": frame_reproj_px,
    }


def refine_rig_kinematics_bundle(
    calibration: Dict[str, Any],
    frame_entries: Sequence[Dict[str, Any]],
    solved_intrinsics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Direct 2D-corner kinematic bundle adjustment refining rigid rig parameters + `(fx, k1, k2)`.

    Minimizes 2D reprojection error of every observed ArUco corner directly through the
    turntable + elevation-arm kinematic model with canonical `cam_offset ⟂ arm_axis`.
    Rejects updates that violate physical sanity bounds or worsen 2D reprojection error,
    while always attaching exact kinematic 2D metrics and multi-gate pass/fail grading.
    """
    w_ref, h_ref, group = _normalize_calibration_correspondences(frame_entries)
    if len(group) < 4 or w_ref <= 0 or h_ref <= 0:
        return dict(calibration)

    out = json.loads(json.dumps(calibration))
    tt_d = out["turntable"]
    arm_d = out["elevation_arm"]
    ext_d = out["camera_to_arm_extrinsic"]

    center0 = np.asarray(tt_d["center_mm"], dtype=np.float64).reshape(3)
    center0[2] = 0.0
    axis0 = np.asarray(tt_d["axis_unit"], dtype=np.float64).reshape(3)
    axis0 /= max(float(np.linalg.norm(axis0)), 1e-12)
    tt_sign = float(tt_d.get("rotation_sign", 1.0))

    pivot0 = np.asarray(arm_d["pivot_mm"], dtype=np.float64).reshape(3)
    arm_axis0 = np.asarray(arm_d["axis_unit"], dtype=np.float64).reshape(3)
    arm_axis0 /= max(float(np.linalg.norm(arm_axis0)), 1e-12)
    arm_sign = float(arm_d.get("rotation_sign", 1.0))
    angle_scale0 = float(arm_d.get("angle_scale", 1.0))
    sag_cos0_raw = float(arm_d.get("sag_cos_deg", 0.0))

    off0 = np.asarray(ext_d["offset_mm"], dtype=np.float64).reshape(3)
    par0 = float(np.dot(off0, arm_axis0))
    pivot0 = pivot0 + par0 * arm_axis0
    off0 = off0 - par0 * arm_axis0

    if ext_d.get("rotation_3x3") is not None:
        R_c2a0 = _project_so3(np.asarray(ext_d["rotation_3x3"], dtype=np.float64).reshape(3, 3))
    else:
        R_c2a0 = np.eye(3, dtype=np.float64)

    fx0 = float(np.median([float(x["K_init"][0, 0]) for x in group]))
    cx0, cy0 = w_ref / 2.0, h_ref / 2.0
    k1_0, k2_0, k3_0 = 0.0, 0.0, 0.0
    if isinstance(solved_intrinsics, dict) and solved_intrinsics.get("K") is not None:
        K_si = np.asarray(solved_intrinsics["K"], dtype=np.float64).reshape(3, 3)
        sz_si = solved_intrinsics.get("image_size")
        has_sz = isinstance(sz_si, (list, tuple)) and len(sz_si) == 2 and float(sz_si[0]) > 0 and float(sz_si[1]) > 0
        sx_si = (float(w_ref) / float(sz_si[0])) if has_sz else 1.0
        sy_si = (float(h_ref) / float(sz_si[1])) if has_sz else 1.0
        if math.isfinite(float(K_si[0, 0])) and float(K_si[0, 0]) > 0.0:
            fx0 = float(K_si[0, 0]) * sx_si
        cx_si = float(K_si[0, 2]) * sx_si
        cy_si = float(K_si[1, 2]) * sy_si
        if (
            math.isfinite(cx_si)
            and math.isfinite(cy_si)
            and abs(cx_si - w_ref / 2.0) <= 0.08 * w_ref
            and abs(cy_si - h_ref / 2.0) <= 0.08 * h_ref
        ):
            cx0, cy0 = cx_si, cy_si
        d_si = solved_intrinsics.get("dist_coeffs") or []
        if len(d_si) >= 1 and math.isfinite(float(d_si[0])):
            k1_0 = float(d_si[0])
        if len(d_si) >= 2 and math.isfinite(float(d_si[1])):
            k2_0 = float(d_si[1])
        if len(d_si) >= 5 and math.isfinite(float(d_si[4])):
            k3_0 = float(d_si[4])

    n_elevs = len({int(round(float(x["rig_pose"].get("arm_deg", 0.0) or 0.0) * 10.0)) for x in group})
    use_k3 = bool(len(group) >= 12)
    use_pp = bool(len(group) >= 12 and n_elevs >= 2)
    use_rot_az = bool(n_elevs >= 3 and len(group) >= 12)
    k3_init = k3_0 if use_k3 else 0.0
    rot_az0 = float(arm_d.get("rot_axis_az_offset_deg", 0.0) or 0.0)
    if not math.isfinite(rot_az0):
        rot_az0 = 0.0
    rot_az0 = max(-5.5, min(5.5, rot_az0))

    # Per-corner spike pruning before BA so isolated glare/border mis-cornering snags don't pull BA
    ba_group: List[Dict[str, Any]] = list(group)
    ba_pruned_corners = 0
    if len(group) >= 8:
        K0 = np.array([[fx0, 0.0, cx0], [0.0, fx0, cy0], [0.0, 0.0, 1.0]], dtype=np.float64)
        dist0 = np.array([k1_0, k2_0, 0.0, 0.0, k3_init], dtype=np.float64)
        free_errs: List[Optional[np.ndarray]] = []
        all_free_parts: List[np.ndarray] = []
        for x in group:
            obj_i, img_i = x["obj"], x["img"]
            ok_i, rv_i, tv_i = cv2.solvePnP(obj_i, img_i, K0, dist0, flags=cv2.SOLVEPNP_ITERATIVE)
            if not ok_i:
                ok_i, rv_i, tv_i = cv2.solvePnP(obj_i, img_i, K0, dist0, flags=cv2.SOLVEPNP_EPNP)
            if ok_i:
                try:
                    rv_i, tv_i = cv2.solvePnPRefineLM(obj_i, img_i, K0, dist0, rv_i, tv_i)
                except Exception:
                    pass
                p_i, _ = cv2.projectPoints(obj_i, rv_i, tv_i, K0, dist0)
                e_i = np.linalg.norm(p_i.reshape(-1, 2) - img_i, axis=1)
                free_errs.append(e_i)
                all_free_parts.append(e_i)
            else:
                free_errs.append(None)
        if all_free_parts:
            all_fe = np.concatenate(all_free_parts)
            med_fe = float(np.median(all_fe))
            thr_fe = max(6.0, 3.0 * med_fe)
            filtered_group: List[Dict[str, Any]] = []
            for x, e_i in zip(group, free_errs, strict=True):
                if e_i is not None:
                    mask_i = e_i <= thr_fe
                    if int(np.sum(mask_i)) >= 12 and int(np.sum(mask_i)) < len(mask_i):
                        ba_pruned_corners += int(len(mask_i) - int(np.sum(mask_i)))
                        xc = dict(x)
                        xc["obj"] = x["obj"][mask_i]
                        xc["img"] = x["img"][mask_i]
                        filtered_group.append(xc)
                        continue
                filtered_group.append(x)
            ba_group = filtered_group

    ax_e1, ax_e2, ax_z0 = _orthonormal_basis_from_z(axis0)
    ar_e1, ar_e2, ar_z0 = _orthonormal_basis_from_z(arm_axis0)
    o1_0 = float(np.dot(off0, ar_e1))
    o2_0 = float(np.dot(off0, ar_e2))

    tt_vals = [float(x["rig_pose"]["turntable_deg"]) for x in ba_group]
    arm_vals = [float(x["rig_pose"].get("arm_deg", 0.0) or 0.0) for x in ba_group]
    obj_list = [x["obj"] for x in ba_group]
    img_list = [x["img"] for x in ba_group]

    def _run_ba_pass(enable_sag: bool):
        use_sag_pass = bool(enable_sag and n_elevs >= 4)
        sag_init_pass = sag_cos0_raw if use_sag_pass else 0.0
        before_pass = _evaluate_kinematic_2d_metrics(
            ba_group,
            w_ref=w_ref,
            h_ref=h_ref,
            center_mm=center0,
            axis_unit=axis0,
            tt_sign=tt_sign,
            pivot_mm=pivot0,
            arm_axis_unit=arm_axis0,
            arm_sign=arm_sign,
            angle_scale=angle_scale0,
            cam_offset_mm=off0,
            R_c2a=R_c2a0,
            fx=fx0,
            k1=k1_0,
            k2=k2_0,
            k3=k3_init,
            sag_cos_deg=sag_init_pass,
            cx=cx0,
            cy=cy0,
            rot_axis_az_offset_deg=rot_az0 if use_rot_az else 0.0,
        )

        def _unpack(x: np.ndarray):
            c_vec = np.array([float(x[0]), float(x[1]), 0.0], dtype=np.float64)
            a_vec = ax_z0 + float(x[2]) * ax_e1 + float(x[3]) * ax_e2
            a_vec /= max(float(np.linalg.norm(a_vec)), 1e-12)
            p_vec = np.array([float(x[4]), float(x[5]), float(x[6])], dtype=np.float64)
            u_vec = ar_z0 + float(x[7]) * ar_e1 + float(x[8]) * ar_e2
            u_vec /= max(float(np.linalg.norm(u_vec)), 1e-12)
            a_scale = float(x[9])
            cur_e1, cur_e2 = _gram_schmidt_perp_frame(u_vec, ar_e1)
            off_vec = float(x[10]) * cur_e1 + float(x[11]) * cur_e2
            cr = np.array([float(x[12]), float(x[13]), float(x[14])], dtype=np.float64)
            cn = float(np.linalg.norm(cr))
            R_c2a = R_c2a0 @ (_rodrigues_matrix(cr / cn, cn) if cn > 1e-12 else np.eye(3, dtype=np.float64))
            fx = float(x[15])
            k1 = float(x[16])
            k2 = float(x[17])
            idx_opt = 18
            if use_k3:
                k3 = float(x[idx_opt])
                idx_opt += 1
            else:
                k3 = 0.0
            if use_sag_pass:
                sag_cos = float(x[idx_opt])
                idx_opt += 1
            else:
                sag_cos = 0.0
            if use_pp:
                cx_v = float(x[idx_opt])
                cy_v = float(x[idx_opt + 1])
                idx_opt += 2
            else:
                cx_v, cy_v = cx0, cy0
            rot_az_v = float(x[idx_opt]) if use_rot_az else 0.0
            return c_vec, a_vec, p_vec, u_vec, a_scale, off_vec, R_c2a, fx, k1, k2, k3, sag_cos, cx_v, cy_v, rot_az_v

        def _residuals(x: np.ndarray) -> np.ndarray:
            c_vec, a_vec, p_vec, u_vec, a_scale, off_vec, R_c2a, fx, k1, k2, k3, sag_cos, cx_v, cy_v, rot_az_v = _unpack(x)
            u_rot = _arm_rot_axis(u_vec, a_vec, rot_az_v)
            parts: List[np.ndarray] = []
            for tt_v, arm_v, obj, img in zip(tt_vals, arm_vals, obj_list, img_list, strict=True):
                eff_arm = _effective_arm_angle_deg(arm_v, a_scale, sag_cos)
                R_arm_pos = _rodrigues_matrix(u_vec, arm_sign * math.radians(eff_arm))
                R_arm_rot = _rodrigues_matrix(u_rot, arm_sign * math.radians(eff_arm))
                R_tt = _rodrigues_matrix(a_vec, tt_sign * math.radians(tt_v))
                cam_pos = c_vec + R_tt @ ((p_vec + R_arm_pos @ off_vec) - c_vec)
                R_c2m = R_tt @ R_arm_rot @ R_c2a
                R_m2c = R_c2m.T
                t_m2c = -R_m2c @ cam_pos
                P_cam = (R_m2c @ obj.T).T + t_m2c
                z_safe = np.where(P_cam[:, 2] > 1.0, P_cam[:, 2], 1.0)
                xn = P_cam[:, 0] / z_safe
                yn = P_cam[:, 1] / z_safe
                r2 = xn * xn + yn * yn
                r4 = r2 * r2
                rad = 1.0 + k1 * r2 + k2 * r4 + k3 * r4 * r2
                u_pred = fx * xn * rad + cx_v
                v_pred = fx * yn * rad + cy_v
                pred = np.column_stack([u_pred, v_pred])
                diff = pred - img
                behind = P_cam[:, 2] <= 1.0
                if np.any(behind):
                    diff[behind] += 500.0
                parts.append(diff.reshape(-1))
            if n_elevs >= 2:
                parts.append(np.array([30.0 * float(np.dot(u_vec, a_vec))], dtype=np.float64))
            if use_k3:
                parts.append(np.array([0.25 * k3], dtype=np.float64))
            if use_sag_pass:
                parts.append(np.array([0.10 * sag_cos], dtype=np.float64))
            if use_pp:
                parts.append(np.array([
                    0.05 * (cx_v - w_ref / 2.0) / max(0.08 * w_ref, 1.0),
                    0.05 * (cy_v - h_ref / 2.0) / max(0.08 * h_ref, 1.0),
                ], dtype=np.float64))
            if use_rot_az:
                parts.append(np.array([0.5 * rot_az_v], dtype=np.float64))
            return np.concatenate(parts)

        lb_list = [-np.inf, -np.inf, -0.8, -0.8, -np.inf, -np.inf, -np.inf, -0.8, -0.8, 0.75, -np.inf, -np.inf, -1.0, -1.0, -1.0, 0.75 * fx0, -0.6, -1.2]
        ub_list = [np.inf, np.inf, 0.8, 0.8, np.inf, np.inf, np.inf, 0.8, 0.8, 1.25, np.inf, np.inf, 1.0, 1.0, 1.0, 1.30 * fx0, 0.6, 1.2]
        x0_list = [center0[0], center0[1], 0.0, 0.0, pivot0[0], pivot0[1], pivot0[2], 0.0, 0.0, angle_scale0, o1_0, o2_0, 0.0, 0.0, 0.0, fx0, k1_0, k2_0]
        if use_k3:
            lb_list.append(-1.5)
            ub_list.append(1.5)
            x0_list.append(k3_init)
        if use_sag_pass:
            lb_list.append(-25.0)
            ub_list.append(25.0)
            x0_list.append(sag_init_pass)
        if use_pp:
            lb_list.extend([0.42 * w_ref, 0.42 * h_ref])
            ub_list.extend([0.58 * w_ref, 0.58 * h_ref])
            x0_list.extend([cx0, cy0])
        if use_rot_az:
            lb_list.append(-6.0)
            ub_list.append(6.0)
            x0_list.append(rot_az0)
        lb = np.array(lb_list, dtype=np.float64)
        ub = np.array(ub_list, dtype=np.float64)
        x0_raw = np.array(x0_list, dtype=np.float64)
        eps = 1e-6
        x0 = np.where(np.isfinite(lb), np.maximum(x0_raw, lb + eps), x0_raw)
        x0 = np.where(np.isfinite(ub), np.minimum(x0, ub - eps), x0)

        fallback_params = (
            center0, axis0, pivot0, arm_axis0, angle_scale0, off0, R_c2a0, fx0, k1_0, k2_0, k3_init, sag_init_pass, cx0, cy0, rot_az0 if use_rot_az else 0.0, tt_sign
        )
        try:
            x_warm = x0
            opt_lin = least_squares(
                _residuals,
                x0,
                bounds=(lb, ub),
                method="trf",
                loss="linear",
                ftol=1e-7,
                xtol=1e-7,
                gtol=1e-7,
                max_nfev=80,
            )
            if opt_lin.x is not None and np.all(np.isfinite(opt_lin.x)):
                x_warm = opt_lin.x
            opt = least_squares(
                _residuals,
                x_warm,
                bounds=(lb, ub),
                method="trf",
                loss="soft_l1",
                f_scale=3.0,
                ftol=1e-9,
                xtol=1e-9,
                gtol=1e-9,
                max_nfev=400,
            )
            if opt.x is not None and np.all(np.isfinite(opt.x)):
                c_c, a_c, p_c, u_c, s_c, off_c, R_c, fx_c, k1_c, k2_c, k3_c, sag_c, cx_c, cy_c, rot_az_c, = _unpack(opt.x)
                arm_r_c = float(np.linalg.norm(off_c))
                if (
                    80.0 <= arm_r_c <= 700.0
                    and _is_arm_mapping_monotonic(s_c, sag_c)
                    and np.all(np.isfinite(c_c))
                    and np.all(np.isfinite(p_c))
                    and np.all(np.isfinite(off_c))
                ):
                    if a_c[2] < 0:
                        a_c = -a_c
                        tt_sign_c = -tt_sign
                        rot_az_c = -rot_az_c
                    else:
                        tt_sign_c = tt_sign
                    cand_metrics = _evaluate_kinematic_2d_metrics(
                        ba_group,
                        w_ref=w_ref,
                        h_ref=h_ref,
                        center_mm=c_c,
                        axis_unit=a_c,
                        tt_sign=tt_sign_c,
                        pivot_mm=p_c,
                        arm_axis_unit=u_c,
                        arm_sign=arm_sign,
                        angle_scale=s_c,
                        cam_offset_mm=off_c,
                        R_c2a=R_c,
                        fx=fx_c,
                        k1=k1_c,
                        k2=k2_c,
                        k3=k3_c,
                        sag_cos_deg=sag_c,
                        cx=cx_c,
                        cy=cy_c,
                        rot_axis_az_offset_deg=rot_az_c,
                    )
                    if cand_metrics["kinematic_reproj_rms_px"] <= before_pass["kinematic_reproj_rms_px"] * 1.02:
                        return True, (
                            c_c, a_c, p_c, u_c, s_c, off_c, R_c, fx_c, k1_c, k2_c, k3_c, sag_c, cx_c, cy_c, rot_az_c, tt_sign_c
                        ), cand_metrics
        except Exception:
            pass
        return False, fallback_params, before_pass

    ba_accepted, params_fin, metrics_fin = _run_ba_pass(enable_sag=False)
    if n_elevs >= 4:
        sag_ok, sag_params, sag_metrics = _run_ba_pass(enable_sag=True)
        if sag_ok and sag_metrics["kinematic_reproj_rms_px"] < metrics_fin["kinematic_reproj_rms_px"] * 0.95:
            ba_accepted, params_fin, metrics_fin = sag_ok, sag_params, sag_metrics

    c_fin, a_fin, p_fin, u_fin, s_fin, off_fin, R_fin, fx_fin, k1_fin, k2_fin, k3_fin, sag_fin, cx_fin, cy_fin, rot_az_fin, tt_sign = params_fin
    u_rot_fin = _arm_rot_axis(u_fin, a_fin, rot_az_fin)

    # Re-evaluate per-frame refined PnP poses against final (K_fin, dist_fin) for honest 3D & rot metrics
    K_fin = np.array([[fx_fin, 0.0, cx_fin], [0.0, fx_fin, cy_fin], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist_fin = np.array([k1_fin, k2_fin, 0.0, 0.0, k3_fin], dtype=np.float64)
    pos_errs: List[float] = []
    rot_errs: List[float] = []
    pnp_reproj: List[Optional[float]] = []
    pnp_cam_pos: List[Optional[List[float]]] = []
    fids: List[str] = []

    for i, x in enumerate(ba_group):
        fid = str(x["frame_id"]) if x.get("frame_id") is not None else f"idx_{i}"
        fids.append(fid)
        rp = x["rig_pose"]
        tt_v = float(rp["turntable_deg"])
        arm_v = float(rp.get("arm_deg", 0.0) or 0.0)
        eff_arm_f = _effective_arm_angle_deg(arm_v, s_fin, sag_fin)
        R_arm_pos = _rodrigues_matrix(u_fin, arm_sign * math.radians(eff_arm_f))
        R_arm_rot = _rodrigues_matrix(u_rot_fin, arm_sign * math.radians(eff_arm_f))
        R_tt = _rodrigues_matrix(a_fin, tt_sign * math.radians(tt_v))
        pred_pos = c_fin + R_tt @ ((p_fin + R_arm_pos @ off_fin) - c_fin)
        pred_R_c2m = R_tt @ R_arm_rot @ R_fin
        pred_R_m2c = pred_R_c2m.T
        pred_t_m2c = -pred_R_m2c @ pred_pos

        obj = x["obj"]
        img = x["img"]
        init_rv, _ = cv2.Rodrigues(pred_R_m2c)
        ok, rv, tv = cv2.solvePnP(obj, img, K_fin, dist_fin, rvec=init_rv, tvec=pred_t_m2c.reshape(3, 1), useExtrinsicGuess=True, flags=cv2.SOLVEPNP_ITERATIVE)
        if not ok:
            ok, rv, tv = cv2.solvePnP(obj, img, K_fin, dist_fin, flags=cv2.SOLVEPNP_EPNP)
        if ok:
            try:
                rv, tv = cv2.solvePnPRefineLM(obj, img, K_fin, dist_fin, rv, tv)
                proj0, _ = cv2.projectPoints(obj, rv, tv, K_fin, dist_fin)
                errs0 = np.linalg.norm(proj0.reshape(-1, 2) - img, axis=1)
                med_e0 = float(np.median(errs0))
                inliers0 = errs0 <= max(4.0, 2.5 * med_e0)
                if 8 <= int(np.sum(inliers0)) < len(obj):
                    rv, tv = cv2.solvePnPRefineLM(obj[inliers0], img[inliers0], K_fin, dist_fin, rv, tv)
            except Exception:
                pass
            R_m2c_f, _ = cv2.Rodrigues(rv)
            t_m2c_f = tv.reshape(3)
            cam_pos_f = (-R_m2c_f.T @ t_m2c_f).reshape(3)
            if cam_pos_f[2] > 5.0 and np.all(np.isfinite(cam_pos_f)):
                pos_errs.append(float(np.linalg.norm(cam_pos_f - pred_pos)))
                R_diff = pred_R_c2m.T @ _project_so3(R_m2c_f.T)
                cos_th = max(-1.0, min(1.0, 0.5 * (float(np.trace(R_diff)) - 1.0)))
                rot_errs.append(math.degrees(math.acos(cos_th)))
                proj_f, _ = cv2.projectPoints(obj, rv, tv, K_fin, dist_fin)
                pnp_reproj.append(float(np.sqrt(np.mean(np.sum((proj_f.reshape(-1, 2) - img) ** 2, axis=1)))))
                pnp_cam_pos.append([float(cam_pos_f[0]), float(cam_pos_f[1]), float(cam_pos_f[2])])
                continue
        pos_errs.append(float("nan"))
        rot_errs.append(float("nan"))
        pnp_reproj.append(None)
        pnp_cam_pos.append(None)

    valid_idx = [i for i, e in enumerate(pos_errs) if math.isfinite(e)]
    if valid_idx:
        arr_e = np.array([pos_errs[i] for i in valid_idx], dtype=np.float64)
        arr_r = np.array([rot_errs[i] for i in valid_idx], dtype=np.float64)
        all_obs_rms_mm = float(np.sqrt(np.mean(arr_e * arr_e)))
        max_err_mm = float(np.max(arr_e))
        med_e = float(np.median(arr_e))
        if len(arr_e) >= 8 and max_err_mm > max(2.5, 2.5 * med_e):
            inl_local = arr_e <= max(1.5, 3.0 * med_e)
            if int(np.sum(inl_local)) < 6:
                inl_local = np.ones(len(arr_e), dtype=bool)
        else:
            inl_local = np.ones(len(arr_e), dtype=bool)
        inlier_set = {valid_idx[j] for j, flag in enumerate(inl_local) if bool(flag)}
        inlier_count = len(inlier_set)
        outlier_count = len(group) - inlier_count
        rms_mm = float(np.sqrt(np.mean(arr_e[inl_local] ** 2)))
        rot_rms_deg = float(np.sqrt(np.mean(arr_r[inl_local] ** 2)))
    else:
        inlier_set = set()
        inlier_count = 0
        outlier_count = len(group)
        all_obs_rms_mm = float(out.get("all_obs_rms_mm") or 999.0)
        max_err_mm = float(out.get("max_error_mm") or 999.0)
        rms_mm = float(out.get("rms_mm") or 999.0)
        rot_rms_deg = float(out.get("rotation_rms_deg") or 999.0)

    surf_mm = float(metrics_fin["kinematic_surface_rms_mm"])
    reproj_4k = float(metrics_fin["kinematic_reproj_rms_4k_px"])
    ang_deg = float(metrics_fin["kinematic_angular_rms_deg"])

    if inlier_count >= 6 and surf_mm <= 0.35 and rot_rms_deg <= 0.25 and reproj_4k <= 3.0 and rms_mm <= 0.60:
        status = "green"
    elif inlier_count >= 6 and surf_mm <= 0.85 and rot_rms_deg <= 0.50 and reproj_4k <= 6.5 and rms_mm <= 1.75:
        status = "amber"
    else:
        status = "fail"

    T_c2a = np.eye(4, dtype=np.float64)
    T_c2a[:3, :3] = R_fin
    T_c2a[:3, 3] = off_fin

    diag_px = math.hypot(float(w_ref), float(h_ref))
    focal_35mm = (fx_fin / max(diag_px, 1e-6)) * 43.2666

    out["valid"] = status != "fail"
    out["status"] = status
    out["bundle_adjusted"] = ba_accepted
    out["rms_mm"] = round(rms_mm, 5)
    out["reprojection_rms_mm"] = round(surf_mm, 5)
    out["kinematic_surface_rms_mm"] = round(surf_mm, 5)
    out["kinematic_reproj_rms_px"] = round(float(metrics_fin["kinematic_reproj_rms_px"]), 4)
    out["kinematic_reproj_rms_4k_px"] = round(reproj_4k, 4)
    out["kinematic_angular_rms_deg"] = round(ang_deg, 5)
    out["all_obs_rms_mm"] = round(all_obs_rms_mm, 5)
    out["max_error_mm"] = round(max_err_mm, 5)
    out["rotation_rms_deg"] = round(rot_rms_deg, 4)
    out["observation_count"] = len(group)
    out["pose_count"] = len(group)
    out["inlier_count"] = inlier_count
    out["outlier_count"] = outlier_count
    out["elevation_count"] = n_elevs
    out["turntable"] = {
        "center_mm": [round(float(v), 5) for v in c_fin.tolist()],
        "axis_unit": [round(float(v), 7) for v in a_fin.tolist()],
        "rotation_sign": float(tt_sign),
    }
    out["elevation_arm"] = {
        "pivot_mm": [round(float(v), 5) for v in p_fin.tolist()],
        "axis_unit": [round(float(v), 7) for v in u_fin.tolist()],
        "rotation_sign": float(arm_sign),
        "angle_scale": round(float(s_fin), 6),
        "sag_cos_deg": round(float(sag_fin), 4),
        "rot_axis_az_offset_deg": round(float(rot_az_fin), 4),
        "arm_radius_mm": round(float(np.linalg.norm(off_fin)), 4),
    }
    out["camera_to_arm_extrinsic"] = {
        "offset_mm": [round(float(v), 5) for v in off_fin.tolist()],
        "rotation_3x3": [[round(float(v), 7) for v in row] for row in R_fin.tolist()],
        "T_cam_to_arm_4x4": [[round(float(v), 7) for v in row] for row in T_c2a.tolist()],
    }
    si_out = dict(out.get("solved_intrinsics") or solved_intrinsics or {})
    si_out["K"] = [[round(float(v), 6) for v in row] for row in K_fin.tolist()]
    si_out["dist_coeffs"] = [round(float(v), 8) for v in dist_fin.tolist()]
    si_out["image_size"] = [int(w_ref), int(h_ref)]
    si_out["reproj_rms_px"] = round(float(metrics_fin["kinematic_reproj_rms_px"]), 4)
    si_out["focal_35mm_equiv"] = round(float(focal_35mm), 3)
    si_out["frame_count"] = len(group)
    si_out["refined_pose_count"] = len(valid_idx)
    si_out["pruned_corner_count"] = int(ba_pruned_corners)
    out["solved_intrinsics"] = si_out

    if abs(s_fin - 1.0) >= 0.02 or abs(sag_fin) >= 1.0 or abs(rot_az_fin) >= 0.25:
        out["arm_scale_note"] = (
            f"Compensated {(s_fin - 1.0) * 100.0:+.1f}% elevation arm travel scaling "
            f"(angle_scale={s_fin:.4f}, sag_cos_deg={sag_fin:+.2f}°, rot_axis_az_offset_deg={rot_az_fin:+.2f}°)."
        )

    per_frame_map: Dict[str, Dict[str, Any]] = {}
    for i, fid in enumerate(fids):
        err_val = pos_errs[i] if i < len(pos_errs) and math.isfinite(pos_errs[i]) else None
        rot_val = rot_errs[i] if i < len(rot_errs) and math.isfinite(rot_errs[i]) else None
        cp = pnp_cam_pos[i] if i < len(pnp_cam_pos) else None
        if cp is not None:
            r_xy = math.hypot(cp[0], cp[1])
            az_deg = (math.degrees(math.atan2(cp[1], cp[0])) + 360.0) % 360.0
            el_deg = math.degrees(math.atan2(cp[2], max(1e-6, r_xy)))
            cp_out: Optional[List[float]] = [round(cp[0], 2), round(cp[1], 2), round(cp[2], 2)]
            r_xy_out: Optional[float] = round(r_xy, 2)
            z_out: Optional[float] = round(cp[2], 2)
            az_out: Optional[float] = round(az_deg, 2)
            el_out: Optional[float] = round(el_deg, 2)
        else:
            cp_out = None
            r_xy_out = None
            z_out = None
            az_out = None
            el_out = None
        per_frame_map[fid] = {
            "reproj_error_px": round(pnp_reproj[i], 3) if pnp_reproj[i] is not None else None,
            "kinematic_reproj_px": metrics_fin["frame_reproj_px"].get(fid),
            "residual_mm": round(err_val, 4) if err_val is not None else None,
            "rot_err_deg": round(rot_val, 3) if rot_val is not None else None,
            "camera_pos_mm": cp_out,
            "r_xy_mm": r_xy_out,
            "z_mm": z_out,
            "azimuth_deg": az_out,
            "elevation_deg": el_out,
            "inlier": i in inlier_set,
        }
    out["_per_frame_map"] = per_frame_map
    return out


def detect_turntable_step_slips(
    per_frame_diagnostics: Sequence[Dict[str, Any]],
    *,
    slip_threshold_deg: float = 1.5,
) -> Dict[str, Any]:
    """Audit within-ring turntable step deltas for skipped steps or mechanical slippage."""
    thr = max(0.25, float(slip_threshold_deg))
    rows_by_ring: Dict[int, List[Dict[str, Any]]] = {}
    for row in per_frame_diagnostics:
        if not isinstance(row, dict):
            continue
        arm_raw = row.get("arm_deg")
        tt_raw = row.get("tt_deg")
        if arm_raw is None or tt_raw is None or isinstance(arm_raw, bool) or isinstance(tt_raw, bool):
            continue
        try:
            arm_f = float(arm_raw)
            tt_f = float(tt_raw)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(arm_f) and math.isfinite(tt_f)):
            continue
        ring_key = int(round(arm_f * 10.0))
        rows_by_ring.setdefault(ring_key, []).append(row)

    slips: List[Dict[str, Any]] = []
    max_abs_slip = 0.0

    for _rk, ring_rows in sorted(rows_by_ring.items()):
        pairs: List[Tuple[Dict[str, Any], float, float]] = []
        sign_votes = 0
        for prev, curr in zip(ring_rows, ring_rows[1:], strict=False):
            d_az_raw = curr.get("d_az_deg")
            if d_az_raw is None or isinstance(d_az_raw, bool):
                continue
            try:
                cmd_delta = ((float(curr["tt_deg"]) - float(prev["tt_deg"]) + 180.0) % 360.0) - 180.0
                meas_delta = float(d_az_raw)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(cmd_delta) and math.isfinite(meas_delta)) or abs(cmd_delta) < 1.0:
                continue
            pairs.append((curr, cmd_delta, meas_delta))
            if abs(meas_delta) > 1.0:
                sign_votes += 1 if (meas_delta * cmd_delta) >= 0.0 else -1

        dom_sign = 1.0 if sign_votes >= 0 else -1.0
        for curr, cmd_delta, meas_delta in pairs:
            expected_step = dom_sign * cmd_delta
            slip_deg = meas_delta - expected_step
            if abs(slip_deg) > thr:
                abs_slip = abs(slip_deg)
                if abs_slip > max_abs_slip:
                    max_abs_slip = abs_slip
                slips.append({
                    "pair_id": curr.get("pair_id"),
                    "arm_deg": curr.get("arm_deg"),
                    "tt_deg": curr.get("tt_deg"),
                    "commanded_step_deg": round(expected_step, 2),
                    "measured_step_deg": round(meas_delta, 2),
                    "slip_deg": round(slip_deg, 2),
                })

    warning: Optional[str] = None
    if slips:
        worst = max(slips, key=lambda s: abs(float(s["slip_deg"])))
        warning = (
            f"Turntable step slip detected on {len(slips)} move(s) "
            f"(worst: {worst.get('pair_id')} moved {worst['measured_step_deg']:+.2f}° vs "
            f"{worst['commanded_step_deg']:+.2f}° commanded, slip {worst['slip_deg']:+.2f}°). "
            "Check the 16T pinion M3 set-screw, platter roller drag, turntable TMC2209 Vref/heat, "
            "and flash the gentle XL turntable firmware profile."
        )

    return {
        "detected": bool(slips),
        "slip_count": len(slips),
        "max_slip_deg": round(max_abs_slip, 2),
        "slip_threshold_deg": round(thr, 2),
        "slips": slips,
        "warning": warning,
    }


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
    arm_angle_scale = float(arm.get("angle_scale", 1.0))
    arm_sag_cos_deg = float(arm.get("sag_cos_deg", 0.0))
    arm_rot_az_deg = float(arm.get("rot_axis_az_offset_deg", 0.0))

    cam_offset = np.asarray(ext["offset_mm"], dtype=np.float64)
    eff_arm = _effective_arm_angle_deg(float(arm_deg), arm_angle_scale, arm_sag_cos_deg)
    arm_rot_axis = _arm_rot_axis(arm_axis, axis_unit, arm_rot_az_deg)
    R_arm_pos = _rodrigues_matrix(arm_axis, arm_sign * math.radians(eff_arm))
    R_arm_rot = _rodrigues_matrix(arm_rot_axis, arm_sign * math.radians(eff_arm))
    R_tt = _rodrigues_matrix(axis_unit, tt_sign * math.radians(float(turntable_deg)))

    p_rig = pivot_mm + R_arm_pos @ cam_offset
    cam_pos_mm = center_mm + R_tt @ (p_rig - center_mm)

    R_c2a = ext.get("rotation_3x3")
    T_mat_to_cam: Optional[List[List[float]]] = None
    if R_c2a is not None:
        R_c2m = R_tt @ R_arm_rot @ np.asarray(R_c2a, dtype=np.float64)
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


def _physical_lens_band(zoom: float) -> str:
    """Classify a rear-camera zoom factor into its physical optical module band."""
    if zoom < _WIDE_SENSOR_CROP_ZOOM_MIN:
        return "ultra_wide"
    if zoom <= _WIDE_SENSOR_CROP_ZOOM_MAX:
        return "wide_main"
    return "telephoto"


def _is_wide_lens_label(lens_val: Optional[str]) -> bool:
    """Return True when a lens label is absent or refers to the primary Wide 1x camera."""
    return lens_val is None or lens_val in _WIDE_LENS_LABELS


def check_calibration_compatibility(
    saved_cal: Optional[Dict[str, Any]],
    current_fingerprint: Optional[Dict[str, Any]],
    *,
    zoom_tol: float = _DEFAULT_ZOOM_TOL,
    focus_tol: float = _DEFAULT_FOCUS_TOL,
    allow_wide_sensor_crop: bool = True,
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
    zoom_ok = False
    if s_zoom is not None and c_zoom is not None:
        if abs(s_zoom - c_zoom) <= float(zoom_tol):
            zoom_ok = True
        elif (
            allow_wide_sensor_crop
            and _physical_lens_band(s_zoom) == "wide_main"
            and _physical_lens_band(c_zoom) == "wide_main"
            and _is_wide_lens_label(_norm_str(saved_fp.get("lens")))
            and _is_wide_lens_label(_norm_str(current_fingerprint.get("lens")))
        ):
            zoom_ok = True
    if not zoom_ok:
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
    allow_wide_sensor_crop: bool = True,
) -> bool:
    """Return True iff `saved_cal` is valid and matches `current_fingerprint` optics & rig profile."""
    return bool(
        check_calibration_compatibility(
            saved_cal,
            current_fingerprint,
            zoom_tol=zoom_tol,
            focus_tol=focus_tol,
            allow_wide_sensor_crop=allow_wide_sensor_crop,
        )["compatible"]
    )
