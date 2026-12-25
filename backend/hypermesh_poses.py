# SPDX-License-Identifier: AGPL-3.0-or-later
"""HyperMesh `rig_poses.json` v1 manifest builder & O(N) sparse neighbor pose BA.

Builds the strictly-validated `rig_poses.json` v1 camera-pose manifest consumed
by the native Metal HyperMesh reconstruction engine (OpenCV pinhole convention:
`X_cam = R_world_to_cam @ X_world_mm + t_world_to_cam_mm`), supports single-volume
Pass A + Pass B camera fusion via rigid `SE(3)` flip transforms, and provides an
O(N) sparse SciPy `least_squares` neighbor pose polish that absorbs stepper gear
backlash to `< 0.1°`.
"""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from PIL import Image
from scipy.optimize import least_squares
from scipy.sparse import lil_matrix

from backend import rig_kinematics
from backend.security import ensure_within_dir
from backend.vision_pipeline import estimate_camera_matrix

SCHEMA_VERSION = 1
_MAX_MATCHES_PER_PAIR = 256
_MAX_DEPTH_JSON_BYTES = 2 * 1024 * 1024
_ALLOWED_DEPTH_SOURCES = frozenset({"truedepth", "lidar", "mvs"})


def led_mask_to_dir_cam(
    mask: int,
    ring_radius_mm: float = 100.0,
    working_dist_mm: float = 300.0,
) -> List[float]:
    """Map an ESP32 4-LED bitmask (`1`=Top, `2`=Right, `4`=Bot, `8`=Left) to an OpenCV unit light vector.

    OpenCV camera frame (`+X` right, `+Y` down, `+Z` forward; visible surface normals point `-Z`):
    returns the unit vector pointing from the surface toward the active LED(s) on the ring.
    """
    if isinstance(mask, bool) or not isinstance(mask, (int, np.integer)):
        raise ValueError(f"led_mask must be an integer bitmask in 1..15, got {mask!r}")
    mask_int = int(mask)
    if mask_int < 1 or mask_int > 15:
        raise ValueError(f"led_mask must be a non-zero 4-bit mask in 1..15, got {mask_int}")

    if isinstance(ring_radius_mm, bool) or isinstance(working_dist_mm, bool):
        raise ValueError("ring_radius_mm and working_dist_mm must be positive finite floats")
    r = float(ring_radius_mm)
    d = float(working_dist_mm)
    if not (math.isfinite(r) and math.isfinite(d) and r > 0.0 and d > 0.0):
        raise ValueError(
            f"ring_radius_mm and working_dist_mm must be positive finite numbers (got r={r}, d={d})"
        )

    hyp = math.hypot(r, d)
    sin_t = r / hyp
    cos_t = d / hyp

    basis = (
        (1, np.array([0.0, -sin_t, -cos_t], dtype=np.float64)),  # Top
        (2, np.array([+sin_t, 0.0, -cos_t], dtype=np.float64)),  # Right
        (4, np.array([0.0, +sin_t, -cos_t], dtype=np.float64)),  # Bot
        (8, np.array([-sin_t, 0.0, -cos_t], dtype=np.float64)),  # Left
    )
    vec = np.zeros(3, dtype=np.float64)
    for bit, b_dir in basis:
        if mask_int & bit:
            vec += b_dir
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm <= 1e-12:
        raise ValueError(f"Degenerate LED direction vector for mask={mask_int}")
    vec /= norm
    return [round(float(x), 8) for x in vec.tolist()]


def _normalize_depth_source(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if not val:
        return None
    if val not in _ALLOWED_DEPTH_SOURCES:
        raise ValueError(
            f"Unsupported depth_source {raw!r}; expected one of {sorted(_ALLOWED_DEPTH_SOURCES)} or None"
        )
    return val


def _normalize_ps_group_id(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    val = str(raw).strip()
    if not val:
        return None
    if len(val) > 128 or any(ord(ch) < 32 for ch in val) or "/" in val or "\\" in val:
        raise ValueError(f"Invalid ps_group_id: {raw!r}")
    return val


def _reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path.name}")


def _validate_rel_file(
    input_root: Path,
    raw_rel: Any,
    label: str,
    *,
    required: bool = True,
) -> Optional[str]:
    """Validate that `raw_rel` is a safe relative file inside `input_root` with zero `..` or symlinks."""
    if raw_rel is None or str(raw_rel).strip() == "":
        if required:
            raise ValueError(f"Missing required relative path for {label}")
        return None

    rel_str = str(raw_rel).strip()
    if "\x00" in rel_str or "\\" in rel_str or rel_str.startswith("/"):
        raise ValueError(f"Unsafe path for {label}: {rel_str!r}")

    rel_path = Path(rel_str)
    if rel_path.is_absolute():
        raise ValueError(f"Absolute path refused for {label}: {rel_str!r}")

    parts = rel_path.parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Path traversal or invalid segments refused for {label}: {rel_str!r}")

    # Walk each component under input_root and reject ANY symlink along the chain
    cur = input_root
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Refusing symlink along {label}: {rel_str!r}")

    resolved = ensure_within_dir(input_root, cur)
    if not resolved.is_file():
        if required:
            raise FileNotFoundError(f"File not found for {label}: {rel_str!r}")
        return None
    return rel_path.as_posix()


def _project_so3(M: np.ndarray) -> np.ndarray:
    U, _, Vt = np.linalg.svd(np.asarray(M, dtype=np.float64).reshape(3, 3))
    R = U @ Vt
    if float(np.linalg.det(R)) < 0.0:
        U[:, -1] *= -1.0
        R = U @ Vt
    return R


def _so3_exp(omega: np.ndarray) -> np.ndarray:
    """Rodrigues exponential map from rotation vector `omega` (3,) in radians to SO(3)."""
    w = np.asarray(omega, dtype=np.float64).reshape(3)
    theta = float(np.linalg.norm(w))
    if theta < 1e-12:
        K = np.array([[0.0, -w[2], w[1]], [w[2], 0.0, -w[0]], [-w[1], w[0], 0.0]], dtype=np.float64)
        return np.eye(3, dtype=np.float64) + K
    axis = w / theta
    c = math.cos(theta)
    s = math.sin(theta)
    K = np.array([[0.0, -axis[2], axis[1]], [axis[2], 0.0, -axis[0]], [-axis[1], axis[0], 0.0]], dtype=np.float64)
    return np.eye(3, dtype=np.float64) + s * K + (1.0 - c) * (K @ K)


def _extract_world_to_cam(
    frame: Dict[str, Any],
    rig_calibration: Optional[Dict[str, Any]] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Resolve OpenCV `(R_world_to_cam, t_world_to_cam_mm)` from frame pose or rig kinematics."""
    # 1. Explicit R_world_to_cam + t_world_to_cam_mm on frame
    if frame.get("R_world_to_cam") is not None and frame.get("t_world_to_cam_mm") is not None:
        R = _project_so3(np.asarray(frame["R_world_to_cam"], dtype=np.float64))
        t = np.asarray(frame["t_world_to_cam_mm"], dtype=np.float64).reshape(3)
        if np.all(np.isfinite(R)) and np.all(np.isfinite(t)):
            return R, t

    # 2. Check ArUco PnP pose dicts (top-level, `aruco_pose`, or `analysis.pose`)
    pose_candidates: List[Dict[str, Any]] = [frame]
    if isinstance(frame.get("aruco_pose"), dict):
        pose_candidates.append(frame["aruco_pose"])
    if isinstance(frame.get("analysis"), dict) and isinstance(frame["analysis"].get("pose"), dict):
        pose_candidates.append(frame["analysis"]["pose"])

    for pdict in pose_candidates:
        if pdict.get("pose_valid") is False:
            continue
        if pdict.get("T_mat_to_cam") is not None:
            T = np.asarray(pdict["T_mat_to_cam"], dtype=np.float64)
            if T.shape == (4, 4) and np.all(np.isfinite(T)):
                return _project_so3(T[:3, :3]), T[:3, 3].copy()
        if pdict.get("rvec") is not None and (pdict.get("tvec_mm") is not None or pdict.get("tvec") is not None):
            rvec = np.asarray(pdict["rvec"], dtype=np.float64).reshape(3, 1)
            tvec = np.asarray(
                pdict["tvec_mm"] if pdict.get("tvec_mm") is not None else pdict["tvec"],
                dtype=np.float64,
            ).reshape(3)
            if np.all(np.isfinite(rvec)) and np.all(np.isfinite(tvec)):
                R_cv, _ = cv2.Rodrigues(rvec)
                return _project_so3(R_cv), tvec

    # 3. Fallback / primary kinematic prediction from `rig_calibration` + `rig_pose` angles
    if isinstance(rig_calibration, dict) and rig_calibration:
        rp = frame.get("rig_pose") if isinstance(frame.get("rig_pose"), dict) else frame
        tt_val = rp.get("turntable_deg") if isinstance(rp, dict) else None
        if tt_val is not None:
            arm_val = rp.get("arm_deg")
            if arm_val is None:
                arm_val = rp.get("elevation_deg", 0.0)
            pred = rig_kinematics.predict_camera_pose(rig_calibration, float(tt_val), float(arm_val))
            if pred.get("T_mat_to_cam") is not None:
                T = np.asarray(pred["T_mat_to_cam"], dtype=np.float64)
                if T.shape == (4, 4) and np.all(np.isfinite(T)):
                    return _project_so3(T[:3, :3]), T[:3, 3].copy()

    raise ValueError(f"Frame '{frame.get('image_path') or frame.get('filename') or '?'}' has no resolvable 6-DoF pose")


def _apply_pass_b_flip_to_pose(
    R_b: np.ndarray,
    t_b: np.ndarray,
    T_b_to_a: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """Transform a Pass B camera `(R_b, t_b)` into Pass A's millimeter world frame.

    Given `X_a = R_ba @ X_b + t_ba`, we have `X_b = R_ba^T @ (X_a - t_ba)`, so:
        `X_cam = R_b @ X_b + t_b = (R_b @ R_ba^T) @ X_a + (t_b - R_b @ R_ba^T @ t_ba)`.
    """
    T = np.asarray(T_b_to_a, dtype=np.float64)
    if T.shape != (4, 4) or not np.all(np.isfinite(T)):
        raise ValueError("pass_b_flip_T must be a finite 4x4 SE(3) matrix")
    R_ba = _project_so3(T[:3, :3])
    t_ba = T[:3, 3]
    R_a = _project_so3(R_b @ R_ba.T)
    t_a = t_b - (R_a @ t_ba)
    return R_a, t_a


def _extract_av_calibration_k(
    frame: Dict[str, Any],
    width: int,
    height: int,
) -> Optional[np.ndarray]:
    """Extract and rescale native iOS `AVCameraCalibrationData` intrinsics if valid."""
    sources: List[Dict[str, Any]] = []
    if isinstance(frame.get("camera_meta"), dict):
        sources.append(frame["camera_meta"])
    sources.append(frame)

    for src in sources:
        raw_k = src.get("calibration_intrinsics")
        raw_dims = src.get("calibration_ref_dims")
        if raw_k is None or raw_dims is None:
            continue
        try:
            k_arr = np.asarray(raw_k, dtype=np.float64)
            if k_arr.size != 9:
                continue
            k_mat = k_arr.reshape(3, 3).copy()
            if not np.all(np.isfinite(k_mat)):
                continue
            fx, fy = float(k_mat[0, 0]), float(k_mat[1, 1])
            cx, cy = float(k_mat[0, 2]), float(k_mat[1, 2])
            if fx <= 0.0 or fy <= 0.0 or cx < 0.0 or cy < 0.0:
                continue

            if isinstance(raw_dims, dict):
                ref_w = float(raw_dims.get("width", 0.0))
                ref_h = float(raw_dims.get("height", 0.0))
            else:
                dims_arr = np.asarray(raw_dims, dtype=np.float64).reshape(-1)
                if len(dims_arr) != 2:
                    continue
                ref_w, ref_h = float(dims_arr[0]), float(dims_arr[1])

            if not (math.isfinite(ref_w) and math.isfinite(ref_h) and ref_w > 0.0 and ref_h > 0.0):
                continue

            sx = float(width) / ref_w
            sy = float(height) / ref_h
            return np.array(
                [
                    [fx * sx, 0.0, cx * sx],
                    [0.0, fy * sy, cy * sy],
                    [0.0, 0.0, 1.0],
                ],
                dtype=np.float64,
            )
        except (TypeError, ValueError):
            continue
    return None


def _resolve_intrinsics_and_size(
    frame: Dict[str, Any],
    abs_img_path: Path,
    lens_profile: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int, np.ndarray]:
    """Determine `(width, height, K)` in pixels for a frame, rescaling calibrated K cleanly if needed."""
    w = frame.get("width")
    h = frame.get("height")
    if not (isinstance(w, (int, float)) and isinstance(h, (int, float)) and int(w) > 0 and int(h) > 0):
        with Image.open(abs_img_path) as im:
            w, h = im.size
    width, height = int(w), int(h)

    K: Optional[np.ndarray] = None
    if frame.get("K") is not None:
        K_cand = np.asarray(frame["K"], dtype=np.float64)
        if K_cand.shape == (3, 3) and np.all(np.isfinite(K_cand)) and K_cand[0, 0] > 0.0 and K_cand[1, 1] > 0.0:
            K = K_cand.copy()

    if K is None:
        K = _extract_av_calibration_k(frame, width, height)

    if K is None and isinstance(frame.get("analysis"), dict):
        pose_d = frame["analysis"].get("pose")
        if isinstance(pose_d, dict) and pose_d.get("K") is not None:
            K_cand = np.asarray(pose_d["K"], dtype=np.float64)
            if K_cand.shape == (3, 3) and np.all(np.isfinite(K_cand)) and K_cand[0, 0] > 0.0 and K_cand[1, 1] > 0.0:
                K = K_cand.copy()

    if K is None and isinstance(lens_profile, dict):
        k_raw = lens_profile.get("K") if lens_profile.get("K") is not None else lens_profile.get("camera_matrix")
        if k_raw is not None:
            K_cand = np.asarray(k_raw, dtype=np.float64)
            if K_cand.shape == (3, 3) and np.all(np.isfinite(K_cand)):
                K = K_cand.copy()
                cal_w = lens_profile.get("image_width")
                cal_h = lens_profile.get("image_height")
                if (cal_w is None or cal_h is None) and isinstance(lens_profile.get("image_size"), (list, tuple)):
                    sz = lens_profile["image_size"]
                    if len(sz) == 2:
                        cal_w, cal_h = sz[0], sz[1]
                if cal_w and cal_h and (int(cal_w) != width or int(cal_h) != height):
                    sx = float(width) / float(cal_w)
                    sy = float(height) / float(cal_h)
                    K[0, 0] *= sx
                    K[0, 2] *= sx
                    K[1, 1] *= sy
                    K[1, 2] *= sy

    if K is None:
        exif = frame.get("exif") if isinstance(frame.get("exif"), dict) else None
        K = estimate_camera_matrix(width, height, exif=exif)

    # Enforce strict pinhole upper-triangular structure
    K_clean = np.array(
        [
            [float(K[0, 0]), 0.0, float(K[0, 2])],
            [0.0, float(K[1, 1]), float(K[1, 2])],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    if K_clean[0, 0] <= 0.0 or K_clean[1, 1] <= 0.0 or not np.all(np.isfinite(K_clean)):
        raise ValueError(f"Invalid camera intrinsics K for frame '{frame.get('image_path') or frame.get('filename')}'")
    return width, height, K_clean


def _resolve_depth_dims(
    input_root: Path,
    depth_rel: Optional[str],
    frame: Dict[str, Any],
) -> Tuple[Optional[int], Optional[int]]:
    if depth_rel is None:
        return None, None
    dw = frame.get("depth_width")
    dh = frame.get("depth_height")
    if isinstance(dw, (int, float)) and isinstance(dh, (int, float)) and int(dw) > 0 and int(dh) > 0:
        return int(dw), int(dh)
    # Try sibling `<stem>.json` (strictly non-symlink, size-capped)
    depth_path = ensure_within_dir(input_root, input_root / depth_rel)
    meta_path = depth_path.with_suffix(".json")
    if meta_path.is_file() and not meta_path.is_symlink():
        try:
            if meta_path.stat().st_size <= _MAX_DEPTH_JSON_BYTES:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(meta, dict):
                    mw, mh = meta.get("width"), meta.get("height")
                    if isinstance(mw, (int, float)) and isinstance(mh, (int, float)) and int(mw) > 0 and int(mh) > 0:
                        return int(mw), int(mh)
        except Exception:
            pass
    return None, None


def _parse_neighbor_pair_matches(
    entry: Dict[str, Any],
    id_to_idx: Dict[int, int],
) -> Optional[Tuple[int, int, np.ndarray, np.ndarray]]:
    """Parse one neighbor-match entry into `(idx_i, idx_j, pts_i_px, pts_j_px)`."""
    if not isinstance(entry, dict):
        return None
    vi_raw = entry.get("view_i")
    if vi_raw is None:
        vi_raw = entry.get("src_id", entry.get("i"))
    vj_raw = entry.get("view_j")
    if vj_raw is None:
        vj_raw = entry.get("dst_id", entry.get("j"))
    if vi_raw is None or vj_raw is None:
        return None
    idx_i = id_to_idx.get(int(vi_raw))
    idx_j = id_to_idx.get(int(vj_raw))
    if idx_i is None or idx_j is None or idx_i == idx_j:
        return None

    pts_i = entry.get("pts_i") if entry.get("pts_i") is not None else entry.get("kpts_i")
    pts_j = entry.get("pts_j") if entry.get("pts_j") is not None else entry.get("kpts_j")
    if pts_i is None or pts_j is None:
        matches = entry.get("matches")
        if matches is not None:
            m_arr = np.asarray(matches, dtype=np.float64)
            if m_arr.ndim == 2 and m_arr.shape[1] >= 4:
                pts_i = m_arr[:, :2]
                pts_j = m_arr[:, 2:4]
    if pts_i is None or pts_j is None:
        return None

    pi = np.asarray(pts_i, dtype=np.float64).reshape(-1, 2)
    pj = np.asarray(pts_j, dtype=np.float64).reshape(-1, 2)
    if len(pi) == 0 or len(pi) != len(pj):
        return None
    valid = np.all(np.isfinite(pi), axis=1) & np.all(np.isfinite(pj), axis=1)
    pi = pi[valid]
    pj = pj[valid]
    if len(pi) < 5:
        return None
    if len(pi) > _MAX_MATCHES_PER_PAIR:
        step = np.linspace(0, len(pi) - 1, _MAX_MATCHES_PER_PAIR, dtype=np.int64)
        pi = pi[step]
        pj = pj[step]
    return idx_i, idx_j, pi, pj


def polish_neighbor_poses_ba(
    views: Sequence[Dict[str, Any]],
    neighbor_matches: Optional[Sequence[Dict[str, Any]]],
    *,
    prior_rot_sigma_deg: float = 0.5,
    prior_trans_sigma_mm: float = 1.0,
    reproj_sigma_px: float = 1.0,
    max_nfev: int = 80,
) -> List[Dict[str, Any]]:
    """Lightweight O(N) sparse SciPy least-squares pose polish absorbing gear backlash to < 0.1°.

    Uses exact pixel-space Sampson epipolar residuals between neighboring views combined
    with soft kinematic rotation/camera-center priors. Parameterizing `(omega_k, dC_k)`
    around each camera's prior optical center decouples rotational gear backlash from
    translational displacement. Gracefully returns a copy of `views` untouched when
    `neighbor_matches` is empty or unavailable.
    """
    out_views = copy.deepcopy(list(views))
    n_views = len(out_views)
    if n_views < 2 or not neighbor_matches:
        return out_views

    id_to_idx: Dict[int, int] = {}
    R0_list: List[np.ndarray] = []
    C0_list: List[np.ndarray] = []
    Kinv_list: List[np.ndarray] = []

    for idx, v in enumerate(out_views):
        vid = int(v.get("id", idx))
        id_to_idx[vid] = idx
        R0 = _project_so3(np.asarray(v["R_world_to_cam"], dtype=np.float64))
        t0 = np.asarray(v["t_world_to_cam_mm"], dtype=np.float64).reshape(3)
        C0 = (-R0.T @ t0).reshape(3)
        K = np.asarray(v["K"], dtype=np.float64).reshape(3, 3)
        Kinv = np.linalg.inv(K)
        R0_list.append(R0)
        C0_list.append(C0)
        Kinv_list.append(Kinv)

    parsed_pairs: List[Tuple[int, int, np.ndarray, np.ndarray]] = []
    for entry in neighbor_matches:
        parsed = _parse_neighbor_pair_matches(entry, id_to_idx)
        if parsed is not None:
            parsed_pairs.append(parsed)

    if not parsed_pairs:
        return out_views

    # Precompute homogeneous pixel coordinates (M, 3) and total residual dimension
    pair_hom: List[Tuple[int, int, np.ndarray, np.ndarray]] = []
    total_epipolar = 0
    for idx_i, idx_j, pi, pj in parsed_pairs:
        ones = np.ones((len(pi), 1), dtype=np.float64)
        pair_hom.append((idx_i, idx_j, np.hstack([pi, ones]), np.hstack([pj, ones])))
        total_epipolar += len(pi)

    n_params = 6 * n_views
    n_res = total_epipolar + n_params

    # Build sparse Jacobian structure (O(N) block-sparse: each match row touches only 12 vars!)
    sparsity = lil_matrix((n_res, n_params), dtype=np.int8)
    row = 0
    for idx_i, idx_j, pi_h, _ in pair_hom:
        m = len(pi_h)
        sparsity[row : row + m, 6 * idx_i : 6 * idx_i + 6] = 1
        sparsity[row : row + m, 6 * idx_j : 6 * idx_j + 6] = 1
        row += m
    for k in range(n_views):
        sparsity[row : row + 6, 6 * k : 6 * k + 6] = 1
        row += 6
    sparsity_csc = sparsity.tocsc()

    inv_rot_sig = 1.0 / max(math.radians(float(prior_rot_sigma_deg)), 1e-6)
    inv_trans_sig = 1.0 / max(float(prior_trans_sigma_mm), 1e-6)
    inv_reproj_sig = 1.0 / max(float(reproj_sigma_px), 1e-6)

    def _residuals(x: np.ndarray) -> np.ndarray:
        R_cur: List[np.ndarray] = []
        t_cur: List[np.ndarray] = []
        for k in range(n_views):
            w_k = x[6 * k : 6 * k + 3]
            dC_k = x[6 * k + 3 : 6 * k + 6]
            Rk = _so3_exp(w_k) @ R0_list[k]
            Ck = C0_list[k] + dC_k
            tk = -(Rk @ Ck)
            R_cur.append(Rk)
            t_cur.append(tk)

        res = np.empty(n_res, dtype=np.float64)
        r_ptr = 0
        for idx_i, idx_j, pi_h, pj_h in pair_hom:
            Ri, ti = R_cur[idx_i], t_cur[idx_i]
            Rj, tj = R_cur[idx_j], t_cur[idx_j]
            R_ji = Rj @ Ri.T
            t_ji = tj - R_ji @ ti
            tx = np.array(
                [
                    [0.0, -t_ji[2], t_ji[1]],
                    [t_ji[2], 0.0, -t_ji[0]],
                    [-t_ji[1], t_ji[0], 0.0],
                ],
                dtype=np.float64,
            )
            E_ji = tx @ R_ji
            F_ji = Kinv_list[idx_j].T @ E_ji @ Kinv_list[idx_i]

            lj = pi_h @ F_ji.T  # (M, 3): epipolar line in view j
            li = pj_h @ F_ji    # (M, 3): epipolar line in view i
            num = np.sum(pj_h * lj, axis=1)
            denom = np.sqrt(
                lj[:, 0] ** 2 + lj[:, 1] ** 2 + li[:, 0] ** 2 + li[:, 1] ** 2 + 1e-12
            )
            m = len(pi_h)
            res[r_ptr : r_ptr + m] = (num / denom) * inv_reproj_sig
            r_ptr += m

        # Soft kinematic priors on rotation (rad) and camera-center displacement (mm)
        for k in range(n_views):
            res[r_ptr : r_ptr + 3] = x[6 * k : 6 * k + 3] * inv_rot_sig
            res[r_ptr + 3 : r_ptr + 6] = x[6 * k + 3 : 6 * k + 6] * inv_trans_sig
            r_ptr += 6
        return res

    x0 = np.zeros(n_params, dtype=np.float64)
    opt = least_squares(
        _residuals,
        x0,
        jac_sparsity=sparsity_csc,
        method="trf",
        loss="soft_l1",
        f_scale=2.0,
        ftol=1e-7,
        xtol=1e-7,
        gtol=1e-7,
        max_nfev=int(max_nfev),
    )

    if opt.x is None or not np.all(np.isfinite(opt.x)):
        return out_views

    x_sol = opt.x
    for k, v in enumerate(out_views):
        w_k = x_sol[6 * k : 6 * k + 3]
        dC_k = x_sol[6 * k + 3 : 6 * k + 6]
        Rk = _project_so3(_so3_exp(w_k) @ R0_list[k])
        Ck = C0_list[k] + dC_k
        tk = -(Rk @ Ck)
        v["R_world_to_cam"] = [[round(float(val), 8) for val in row_r] for row_r in Rk.tolist()]
        v["t_world_to_cam_mm"] = [round(float(val), 5) for val in tk.tolist()]
    return out_views


def _compute_default_bounds_mm(views: Sequence[Dict[str, Any]]) -> Dict[str, List[float]]:
    """Estimate conservative millimeter world bounds centered on the turntable origin."""
    radii: List[float] = []
    cam_zs: List[float] = []
    max_z = 120.0
    for v in views:
        R = np.asarray(v["R_world_to_cam"], dtype=np.float64)
        t = np.asarray(v["t_world_to_cam_mm"], dtype=np.float64)
        C = -R.T @ t
        radii.append(float(math.hypot(C[0], C[1])))
        cam_zs.append(float(C[2]))
        if C[2] > 20.0:
            max_z = max(max_z, float(C[2]) * 0.85)
    med_r = float(np.median(radii)) if radii else 220.0
    half_xy = float(np.clip(med_r * 0.55, 60.0, 260.0))
    top_z = float(np.clip(max_z, 80.0, 320.0))
    # Single-pass turntable parts rest on Z = 0.0; clamp min_z to 0.0 unless a dual-pass camera
    # actually observes from below Z = 0.0 (avoiding a solid -5 mm underground slab!).
    min_cam_z = min(cam_zs) if cam_zs else 0.0
    min_z = -5.0 if min_cam_z < 0.0 else 0.0
    return {
        "min": [round(-half_xy, 2), round(-half_xy, 2), round(min_z, 2)],
        "max": [round(half_xy, 2), round(half_xy, 2), round(top_z, 2)],
    }


def _validate_bounds_mm(bounds_mm: Dict[str, Any]) -> Dict[str, List[float]]:
    if not isinstance(bounds_mm, dict) or "min" not in bounds_mm or "max" not in bounds_mm:
        raise ValueError("bounds_mm must be a dict with 'min' and 'max' 3-element lists")
    bmin = np.asarray(bounds_mm["min"], dtype=np.float64).reshape(3)
    bmax = np.asarray(bounds_mm["max"], dtype=np.float64).reshape(3)
    if not (np.all(np.isfinite(bmin)) and np.all(np.isfinite(bmax)) and np.all(bmax > bmin)):
        raise ValueError("bounds_mm must contain finite coordinates with max > min on all axes")
    return {
        "min": [round(float(x), 4) for x in bmin.tolist()],
        "max": [round(float(x), 4) for x in bmax.tolist()],
    }


def build_hypermesh_poses_manifest(
    frames: Sequence[Dict[str, Any]],
    input_dir: Path,
    output_path: Path,
    *,
    rig_calibration: Optional[Dict[str, Any]] = None,
    lens_profile: Optional[Dict[str, Any]] = None,
    voxel_size_mm: float = 0.25,
    bounds_mm: Optional[Dict[str, Any]] = None,
    neighbor_matches: Optional[Sequence[Dict[str, Any]]] = None,
    pass_b_flip_T: Optional[Any] = None,
    led_ring_radius_mm: float = 100.0,
    led_working_dist_mm: float = 300.0,
) -> Dict[str, Any]:
    """Build and atomically write a locked `rig_poses.json` v1 manifest for HyperMesh."""
    in_raw = Path(input_dir)
    _reject_symlink(in_raw, "input_dir")
    if not in_raw.is_dir():
        raise FileNotFoundError(f"input_dir does not exist: {in_raw}")
    input_root = in_raw.resolve()

    out_path = Path(output_path)
    _reject_symlink(out_path, "output_path")
    _reject_symlink(out_path.parent, "output_path parent")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    vox = float(voxel_size_mm)
    if not math.isfinite(vox) or vox <= 0.0 or vox > 20.0:
        raise ValueError(f"voxel_size_mm must be in (0, 20], got {voxel_size_mm}")

    flip_T_arr: Optional[np.ndarray] = None
    if pass_b_flip_T is not None:
        flip_T_arr = np.asarray(pass_b_flip_T, dtype=np.float64)
        if flip_T_arr.shape != (4, 4) or not np.all(np.isfinite(flip_T_arr)):
            raise ValueError("pass_b_flip_T must be a finite 4x4 SE(3) matrix")

    if not frames:
        raise ValueError("Cannot build rig_poses.json v1 with zero frames")

    views: List[Dict[str, Any]] = []
    for idx, frame in enumerate(frames):
        if not isinstance(frame, dict):
            raise ValueError(f"Frame at index {idx} must be a dict")
        raw_img = frame.get("image_path") if frame.get("image_path") is not None else frame.get("filename")
        img_rel = _validate_rel_file(input_root, raw_img, f"frame[{idx}].image_path", required=True)
        assert img_rel is not None
        abs_img = ensure_within_dir(input_root, input_root / img_rel)

        mask_rel = _validate_rel_file(input_root, frame.get("mask_path"), f"frame[{idx}].mask_path", required=False)
        depth_rel = _validate_rel_file(
            input_root, frame.get("depth_bin_path"), f"frame[{idx}].depth_bin_path", required=False
        )
        normal_rel = _validate_rel_file(
            input_root, frame.get("normal_bin_path"), f"frame[{idx}].normal_bin_path", required=False
        )
        depth_w, depth_h = _resolve_depth_dims(input_root, depth_rel, frame)
        depth_source = _normalize_depth_source(frame.get("depth_source"))
        ps_group_id = _normalize_ps_group_id(frame.get("ps_group_id"))

        width, height, K = _resolve_intrinsics_and_size(frame, abs_img, lens_profile=lens_profile)
        R_w2c, t_w2c = _extract_world_to_cam(frame, rig_calibration=rig_calibration)

        is_pass_b = bool(frame.get("is_pass_b")) or str(frame.get("pass") or "").strip().lower() in (
            "b",
            "pass_b",
            "passb",
            "2",
        )
        if is_pass_b and flip_T_arr is not None:
            R_w2c, t_w2c = _apply_pass_b_flip_to_pose(R_w2c, t_w2c, flip_T_arr)

        led_mask_out: Optional[int] = None
        if frame.get("led_mask") is not None:
            raw_lm = frame["led_mask"]
            # Validate mask via led_mask_to_dir_cam even if explicit led_dir_cam overrides it
            derived_led = led_mask_to_dir_cam(
                raw_lm,
                ring_radius_mm=float(frame.get("led_ring_radius_mm", led_ring_radius_mm)),
                working_dist_mm=float(frame.get("led_working_dist_mm", led_working_dist_mm)),
            )
            led_mask_out = int(raw_lm)
        else:
            derived_led = None

        led_dir_out: Optional[List[float]] = None
        if frame.get("led_dir_cam") is not None:
            led = np.asarray(frame["led_dir_cam"], dtype=np.float64).reshape(3)
            ln = float(np.linalg.norm(led))
            if not np.all(np.isfinite(led)) or ln <= 1e-8:
                raise ValueError(f"Invalid led_dir_cam for frame[{idx}]")
            led_dir_out = [round(float(x), 6) for x in (led / ln).tolist()]
        elif derived_led is not None:
            led_dir_out = [round(float(x), 6) for x in derived_led]

        vid = int(frame["id"]) if isinstance(frame.get("id"), int) else idx
        views.append({
            "id": vid,
            "image_path": img_rel,
            "mask_path": mask_rel,
            "depth_bin_path": depth_rel,
            "depth_width": depth_w,
            "depth_height": depth_h,
            "depth_source": depth_source,
            "normal_bin_path": normal_rel,
            "width": width,
            "height": height,
            "K": [[round(float(x), 6) for x in row] for row in K.tolist()],
            "R_world_to_cam": [[round(float(x), 8) for x in row] for row in R_w2c.tolist()],
            "t_world_to_cam_mm": [round(float(x), 5) for x in t_w2c.tolist()],
            "ps_group_id": ps_group_id,
            "led_mask": led_mask_out,
            "led_dir_cam": led_dir_out,
        })

    if neighbor_matches:
        views = polish_neighbor_poses_ba(views, neighbor_matches)

    resolved_bounds = _validate_bounds_mm(bounds_mm) if bounds_mm is not None else _compute_default_bounds_mm(views)

    manifest: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "units": "mm",
        "world_frame": "z_up",
        "bounds_mm": resolved_bounds,
        "voxel_size_mm": round(vox, 4),
        "views": views,
    }

    tmp_path = out_path.parent / f".{out_path.name}.{os.getpid()}.tmp"
    _reject_symlink(tmp_path, "temp rig_poses manifest")
    tmp_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(tmp_path, out_path)
    return manifest
