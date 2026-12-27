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
import threading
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
_MAX_DEPTH_BIN_BYTES = 64 * 1024 * 1024
_ALLOWED_DEPTH_SOURCES = frozenset({"truedepth", "lidar", "mvs"})
LIDAR_MAT_FIT_MAX_MEDIAN_REL_ERR = 0.010
_LIDAR_MAT_MIN_PIXELS = 60
_LIDAR_MAT_PRIMARY_RING_MM = (125.0, 205.0)
_LIDAR_MAT_FALLBACK_RING_MM = (95.0, 245.0)
_MAX_SILHOUETTE_INDEX_BYTES = 2 * 1024 * 1024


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
    if isinstance(rig_calibration, dict) and rig_calibration and rig_calibration.get("valid") is not False:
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


def _read_image_upright_size_and_exif(abs_img_path: Path) -> Tuple[Optional[int], Optional[int], int]:
    """Read staged image upright `(width, height)` and EXIF orientation tag (1..8) without full pixel decode."""
    try:
        with Image.open(abs_img_path) as im:
            raw_w, raw_h = im.size
            ori = 1
            try:
                raw_ori = im.getexif().get(274, 1)
                if isinstance(raw_ori, (int, np.integer)) and 1 <= int(raw_ori) <= 8:
                    ori = int(raw_ori)
            except Exception:
                ori = 1
            if ori in (5, 6, 7, 8):
                return int(raw_h), int(raw_w), ori
            return int(raw_w), int(raw_h), ori
    except Exception:
        return None, None, 1


def _rescale_k_for_dims(K: np.ndarray, src_w: float, src_h: float, dst_w: int, dst_h: int) -> np.ndarray:
    """Rescale pinhole intrinsics matrix `K` from `(src_w, src_h)` to `(dst_w, dst_h)`."""
    if not (math.isfinite(src_w) and math.isfinite(src_h) and src_w > 0.0 and src_h > 0.0):
        return K
    if int(round(src_w)) == dst_w and int(round(src_h)) == dst_h:
        return K
    sx = float(dst_w) / src_w
    sy = float(dst_h) / src_h
    out = K.copy()
    out[0, 0] *= sx
    out[0, 2] *= sx
    out[1, 1] *= sy
    out[1, 2] *= sy
    return out


def _resolve_intrinsics_and_size(
    frame: Dict[str, Any],
    abs_img_path: Path,
    lens_profile: Optional[Dict[str, Any]] = None,
) -> Tuple[int, int, np.ndarray]:
    """Determine `(width, height, K)` in pixels for a frame, rescaling calibrated K cleanly if needed."""
    img_w, img_h, _ = _read_image_upright_size_and_exif(abs_img_path)
    fw = frame.get("width")
    fh = frame.get("height")
    frame_w = int(fw) if (isinstance(fw, (int, float)) and not isinstance(fw, bool) and int(fw) > 0) else None
    frame_h = int(fh) if (isinstance(fh, (int, float)) and not isinstance(fh, bool) and int(fh) > 0) else None

    if img_w is not None and img_h is not None and img_w > 0 and img_h > 0:
        width, height = int(img_w), int(img_h)
    elif frame_w is not None and frame_h is not None:
        width, height = frame_w, frame_h
    else:
        raise ValueError(f"Unable to read image dimensions for frame '{frame.get('image_path') or frame.get('filename')}'")

    K: Optional[np.ndarray] = None
    if frame.get("K") is not None:
        K_cand = np.asarray(frame["K"], dtype=np.float64)
        if K_cand.shape == (3, 3) and np.all(np.isfinite(K_cand)) and K_cand[0, 0] > 0.0 and K_cand[1, 1] > 0.0:
            K = K_cand.copy()
            if frame_w is not None and frame_h is not None and (frame_w != width or frame_h != height):
                K = _rescale_k_for_dims(K, float(frame_w), float(frame_h), width, height)
            elif K[0, 2] > 0.0 and K[1, 2] > 0.0 and abs(2.0 * float(K[0, 2]) - width) / float(width) > 0.08:
                K = _rescale_k_for_dims(K, 2.0 * float(K[0, 2]), 2.0 * float(K[1, 2]), width, height)

    if K is None:
        K = _extract_av_calibration_k(frame, width, height)

    if K is None and isinstance(frame.get("analysis"), dict):
        pose_d = frame["analysis"].get("pose")
        if isinstance(pose_d, dict) and pose_d.get("K") is not None:
            K_cand = np.asarray(pose_d["K"], dtype=np.float64)
            if K_cand.shape == (3, 3) and np.all(np.isfinite(K_cand)) and K_cand[0, 0] > 0.0 and K_cand[1, 1] > 0.0:
                K = K_cand.copy()
                src_w = pose_d.get("image_width")
                src_h = pose_d.get("image_height")
                if (src_w is None or src_h is None) and isinstance(pose_d.get("image_size"), (list, tuple)):
                    sz_p = pose_d["image_size"]
                    if len(sz_p) == 2:
                        src_w, src_h = sz_p[0], sz_p[1]
                if src_w is not None and src_h is not None:
                    K = _rescale_k_for_dims(K, float(src_w), float(src_h), width, height)
                elif frame_w is not None and frame_h is not None and (frame_w != width or frame_h != height):
                    K = _rescale_k_for_dims(K, float(frame_w), float(frame_h), width, height)
                elif K[0, 2] > 0.0 and K[1, 2] > 0.0 and abs(2.0 * float(K[0, 2]) - width) / float(width) > 0.08:
                    K = _rescale_k_for_dims(K, 2.0 * float(K[0, 2]), 2.0 * float(K[1, 2]), width, height)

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
                    K = _rescale_k_for_dims(K, float(cal_w), float(cal_h), width, height)

    if K is None:
        exif = frame.get("exif") if isinstance(frame.get("exif"), dict) else None
        if exif is None and isinstance(frame.get("analysis"), dict) and isinstance(frame["analysis"].get("exif"), dict):
            exif = frame["analysis"]["exif"]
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


def _orient_array_exif(arr: np.ndarray, orientation: int) -> np.ndarray:
    """Apply EXIF orientation (1..8) to a 2D array without interpolation."""
    if orientation == 2:
        return np.fliplr(arr)
    if orientation == 3:
        return np.rot90(arr, 2)
    if orientation == 4:
        return np.flipud(arr)
    if orientation == 5:
        return np.fliplr(np.rot90(arr, -1))
    if orientation == 6:
        return np.rot90(arr, -1)
    if orientation == 7:
        return np.fliplr(np.rot90(arr, 1))
    if orientation == 8:
        return np.rot90(arr, 1)
    return arr


def _read_depth_orientation(
    input_root: Path,
    depth_path: Path,
    img_path: Path,
    dw: int,
    dh: int,
    img_w: int,
    img_h: int,
) -> Tuple[int, Dict[str, Any]]:
    """Determine EXIF orientation tag to turn a raw depth array upright, plus sidecar metadata."""
    meta_out: Dict[str, Any] = {}
    meta_path = depth_path.with_suffix(".json")
    ori: Optional[int] = None
    if not meta_path.is_symlink():
        try:
            meta_resolved = ensure_within_dir(input_root, meta_path)
            if meta_resolved.is_file() and meta_resolved.stat().st_size <= _MAX_DEPTH_JSON_BYTES:
                parsed = json.loads(meta_resolved.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    meta_out = dict(parsed)
                    raw_ori = parsed.get("orientation")
                    if isinstance(raw_ori, (int, np.integer)) and not isinstance(raw_ori, bool) and 1 <= int(raw_ori) <= 8:
                        ori = int(raw_ori)
        except Exception:
            pass
    if ori is None:
        _, _, ori = _read_image_upright_size_and_exif(img_path)
    if ori in (5, 6, 7, 8) and (dw > dh) == (img_w > img_h):
        ori = 1
    return int(ori), meta_out


def calibrate_lidar_depth_maps_to_mat_plane(
    views: List[Dict[str, Any]],
    input_root: Path,
    *,
    max_median_rel_err: float = LIDAR_MAT_FIT_MAX_MEDIAN_REL_ERR,
) -> Dict[str, Any]:
    """Calibrate raw LiDAR depth maps against the known Z=0 calibration mat plane.

    Fits a robust session-wide affine + horizontal-tilt model:
        `Z_corr = s_i * (a * Z_lidar + b + c_u * x_n * Z_lidar)`
    on interior platter pixels (`r in [125, 205] mm`, fallback `[95, 245] mm`,
    excluding foreground mask pixels when available). Note: `c_v * y_n` is intentionally
    excluded because `y_n` is confounded with `1/Z` on a tilted platter.

    NEVER overwrites staged `.bin` files in place (which may be hard links to `frames/`);
    always writes calibrated outputs atomically to `<stem>_matcal.bin` + `<stem>_matcal.json`
    under `input_root` with pre-resolve symlink & containment guards.
    """
    _reject_symlink(input_root, "input_root")
    input_resolved = input_root.resolve()
    candidates: List[Dict[str, Any]] = []
    attempted = 0
    rejected = 0

    for view in views:
        depth_rel = view.get("depth_bin_path")
        if not depth_rel:
            continue
        d_src = str(view.get("depth_source") or "").strip().lower()
        if d_src not in ("", "lidar"):
            continue
        dw_raw, dh_raw = view.get("depth_width"), view.get("depth_height")
        if not (isinstance(dw_raw, int) and isinstance(dh_raw, int) and dw_raw > 0 and dh_raw > 0):
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            attempted += 1
            continue

        attempted += 1
        try:
            valid_d_rel = _validate_rel_file(input_resolved, depth_rel, "depth_bin_path", required=True)
            assert valid_d_rel is not None
            depth_path = ensure_within_dir(input_resolved, input_resolved / valid_d_rel)
            if depth_path.stat().st_size != dw_raw * dh_raw * 4 or depth_path.stat().st_size > _MAX_DEPTH_BIN_BYTES:
                raise ValueError("unexpected depth bin byte size")
            img_rel = _validate_rel_file(input_resolved, view.get("image_path"), "image_path", required=True)
            assert img_rel is not None
            img_path = ensure_within_dir(input_resolved, input_resolved / img_rel)
            z_raw_m = np.fromfile(depth_path, dtype="<f4")
            if z_raw_m.size != dw_raw * dh_raw:
                raise ValueError("depth element count mismatch")
            z_raw_mm = z_raw_m.reshape(dh_raw, dw_raw).astype(np.float64) * 1000.0
        except Exception:
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            continue

        img_w = int(view["width"])
        img_h = int(view["height"])
        ori, sidecar_meta = _read_depth_orientation(input_resolved, depth_path, img_path, dw_raw, dh_raw, img_w, img_h)
        idx_grid = np.arange(dw_raw * dh_raw, dtype=np.int32).reshape(dh_raw, dw_raw)
        z_up = _orient_array_exif(z_raw_mm, ori)
        idx_up = _orient_array_exif(idx_grid, ori)
        eff_h, eff_w = z_up.shape

        K = np.asarray(view["K"], dtype=np.float64)
        sx = float(eff_w) / float(img_w)
        sy = float(eff_h) / float(img_h)
        fx_d = float(K[0, 0]) * sx
        fy_d = float(K[1, 1]) * sy
        cx_d = float(K[0, 2]) * sx
        cy_d = float(K[1, 2]) * sy
        if not (fx_d > 0.0 and fy_d > 0.0):
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            continue

        R = np.asarray(view["R_world_to_cam"], dtype=np.float64)
        t = np.asarray(view["t_world_to_cam_mm"], dtype=np.float64)
        C = -R.T @ t
        if not (np.all(np.isfinite(R)) and np.all(np.isfinite(C)) and C[2] > 5.0):
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            continue

        uu, vv = np.meshgrid(np.arange(eff_w, dtype=np.float64) + 0.5, np.arange(eff_h, dtype=np.float64) + 0.5)
        x_n = (uu - cx_d) / fx_d
        y_n = (vv - cy_d) / fy_d
        rays_c = np.stack([x_n, y_n, np.ones_like(x_n)], axis=-1)
        rays_w = rays_c @ R
        rz = rays_w[..., 2]
        down_mask = rz < -1e-3
        z_pnp = np.zeros_like(z_up)
        z_pnp[down_mask] = -C[2] / rz[down_mask]
        p_x = C[0] + rays_w[..., 0] * z_pnp
        p_y = C[1] + rays_w[..., 1] * z_pnp
        rad = np.hypot(p_x, p_y)

        fg_mask = np.zeros((eff_h, eff_w), dtype=bool)
        if view.get("mask_path"):
            try:
                m_rel = _validate_rel_file(input_resolved, view["mask_path"], "mask_path", required=False)
                if m_rel:
                    m_path = ensure_within_dir(input_resolved, input_resolved / m_rel)
                    with Image.open(m_path) as mim:
                        m_arr = np.asarray(mim.convert("L").resize((eff_w, eff_h), Image.Resampling.NEAREST), dtype=np.uint8)
                        fg_mask = m_arr >= 128
            except Exception:
                fg_mask = np.zeros((eff_h, eff_w), dtype=bool)

        base_ok = (
            down_mask
            & np.isfinite(z_up)
            & (z_up > 50.0)
            & (z_up < 5000.0)
            & (z_pnp > 50.0)
            & (z_pnp < 5000.0)
            & (~fg_mask)
        )
        base_ok &= np.abs(z_up - z_pnp) < 0.12 * z_pnp

        k_mask = base_ok & (rad >= _LIDAR_MAT_PRIMARY_RING_MM[0]) & (rad <= _LIDAR_MAT_PRIMARY_RING_MM[1])
        if int(np.sum(k_mask)) < 80:
            k_mask = base_ok & (rad >= _LIDAR_MAT_FALLBACK_RING_MM[0]) & (rad <= _LIDAR_MAT_FALLBACK_RING_MM[1])
        if int(np.sum(k_mask)) < _LIDAR_MAT_MIN_PIXELS:
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            continue

        x_n_raw_flat = np.zeros(dw_raw * dh_raw, dtype=np.float64)
        x_n_raw_flat[idx_up.ravel()] = x_n.ravel()
        x_n_raw = x_n_raw_flat.reshape(dh_raw, dw_raw)

        z_l_pts = z_up[k_mask]
        z_p_pts = z_pnp[k_mask]
        x_n_pts = x_n[k_mask]
        candidates.append({
            "view": view,
            "depth_path": depth_path,
            "sidecar_meta": sidecar_meta,
            "ori": ori,
            "dw": dw_raw,
            "dh": dh_raw,
            "z_raw_mm": z_raw_mm,
            "x_n_raw": x_n_raw,
            "z_l_pts": z_l_pts,
            "z_p_pts": z_p_pts,
            "x_n_pts": x_n_pts,
        })

    if not candidates:
        return {
            "attempted": attempted,
            "calibrated": 0,
            "rejected": rejected,
            "affine_a": 1.0,
            "affine_b_mm": 0.0,
            "tilt_cu": 0.0,
            "median_residual_pct": None,
        }

    # Session-wide robust affine + horizontal-tilt fit (when depth span is well-conditioned)
    a_fit, b_fit, cu_fit = 1.0, 0.0, 0.0
    if len(candidates) >= 4:
        sub_zl: List[np.ndarray] = []
        sub_zp: List[np.ndarray] = []
        sub_xn: List[np.ndarray] = []
        for cand in candidates:
            n_p = len(cand["z_l_pts"])
            step = max(1, n_p // 400)
            sub_zl.append(cand["z_l_pts"][::step][:400])
            sub_zp.append(cand["z_p_pts"][::step][:400])
            sub_xn.append(cand["x_n_pts"][::step][:400])
        pool_zl = np.concatenate(sub_zl)
        pool_zp = np.concatenate(sub_zp)
        pool_xn = np.concatenate(sub_xn)
        z_span = float(np.percentile(pool_zl, 90) - np.percentile(pool_zl, 10))
        if len(pool_zl) >= 240 and z_span >= 50.0:
            def _mat_res(p: np.ndarray) -> np.ndarray:
                pa, pb, pcu = float(p[0]), float(p[1]), float(p[2])
                data_r = (pa * pool_zl + pb + pcu * pool_xn * pool_zl) - pool_zp
                return np.concatenate([data_r, np.array([0.02 * pb, 5.0 * pcu], dtype=np.float64)])

            try:
                opt = least_squares(
                    _mat_res,
                    np.array([1.0, 0.0, 0.0], dtype=np.float64),
                    bounds=(np.array([0.88, -35.0, -0.05]), np.array([1.12, 35.0, 0.05])),
                    method="trf",
                    loss="soft_l1",
                    f_scale=2.0,
                    max_nfev=120,
                )
                if opt.x is not None and np.all(np.isfinite(opt.x)):
                    a_fit, b_fit, cu_fit = float(opt.x[0]), float(opt.x[1]), float(opt.x[2])
            except Exception:
                a_fit, b_fit, cu_fit = 1.0, 0.0, 0.0

    calibrated = 0
    med_res_pcts: List[float] = []
    for cand in candidates:
        view = cand["view"]
        z_l = cand["z_l_pts"]
        z_p = cand["z_p_pts"]
        xn_p = cand["x_n_pts"]
        z_stage1_p = a_fit * z_l + b_fit + cu_fit * xn_p * z_l
        if np.any(~np.isfinite(z_stage1_p)) or np.median(z_stage1_p) <= 10.0:
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            continue
        pos_s1 = z_stage1_p > 10.0
        if int(np.sum(pos_s1)) < _LIDAR_MAT_MIN_PIXELS:
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            continue
        q = z_p[pos_s1] / z_stage1_p[pos_s1]
        s_i = float(np.median(q))
        inl = np.abs(q / max(s_i, 1e-9) - 1.0) < 0.02
        if int(np.sum(inl)) >= _LIDAR_MAT_MIN_PIXELS // 2:
            s_i = float(np.median(q[inl]))
        z_corr_p = s_i * z_stage1_p[pos_s1]
        eff_scale = float(np.median(z_corr_p / z_l[pos_s1]))
        med_rel = float(np.median(np.abs(z_corr_p - z_p[pos_s1]) / z_p[pos_s1]))

        if (
            not (math.isfinite(s_i) and 0.90 <= s_i <= 1.10)
            or not (math.isfinite(eff_scale) and 0.88 <= eff_scale <= 1.12)
            or not (math.isfinite(med_rel) and med_rel <= max_median_rel_err)
        ):
            view["depth_bin_path"] = None
            view["depth_width"] = None
            view["depth_height"] = None
            rejected += 1
            continue

        z_raw_mm = cand["z_raw_mm"]
        x_n_raw = cand["x_n_raw"]
        valid_raw = np.isfinite(z_raw_mm) & (z_raw_mm > 0.0)
        z_corr_raw_m = np.zeros_like(z_raw_mm, dtype="<f4")
        corr_vals_m = (s_i * (a_fit * z_raw_mm[valid_raw] + b_fit + cu_fit * x_n_raw[valid_raw] * z_raw_mm[valid_raw])) / 1000.0
        corr_vals_m = np.where(np.isfinite(corr_vals_m) & (corr_vals_m > 0.0), corr_vals_m, 0.0)
        z_corr_raw_m[valid_raw] = corr_vals_m.astype("<f4")

        depth_path: Path = cand["depth_path"]
        out_stem = f"{depth_path.stem}_matcal"
        raw_out_bin = depth_path.parent / f"{out_stem}.bin"
        raw_out_json = depth_path.parent / f"{out_stem}.json"
        _reject_symlink(raw_out_bin, "matcal depth bin")
        _reject_symlink(raw_out_json, "matcal depth json")
        out_bin = ensure_within_dir(input_resolved, raw_out_bin)
        out_json = ensure_within_dir(input_resolved, raw_out_json)

        pid_tid = f"{os.getpid()}.{threading.get_ident()}"
        tmp_bin = out_bin.parent / f".{out_bin.name}.{pid_tid}.tmp"
        tmp_json = out_json.parent / f".{out_json.name}.{pid_tid}.tmp"
        _reject_symlink(tmp_bin, "temp matcal depth bin")
        _reject_symlink(tmp_json, "temp matcal depth json")
        z_corr_raw_m.tofile(tmp_bin)
        os.replace(tmp_bin, out_bin)

        meta_out = dict(cand["sidecar_meta"])
        meta_out["width"] = int(cand["dw"])
        meta_out["height"] = int(cand["dh"])
        meta_out["orientation"] = int(cand["ori"])
        meta_out["mat_calibrated"] = True
        tmp_json.write_text(json.dumps(meta_out, indent=2), encoding="utf-8")
        os.replace(tmp_json, out_json)

        view["depth_bin_path"] = out_bin.relative_to(input_resolved).as_posix()
        calibrated += 1
        med_res_pcts.append(med_rel * 100.0)

    return {
        "attempted": attempted,
        "calibrated": calibrated,
        "rejected": rejected,
        "affine_a": round(a_fit, 6),
        "affine_b_mm": round(b_fit, 4),
        "tilt_cu": round(cu_fit, 6),
        "median_residual_pct": round(float(np.median(med_res_pcts)), 4) if med_res_pcts else None,
    }


def evaluate_hypermesh_silhouette_coverage(
    mesh_path: Path,
    poses_json_path: Path,
    silhouette_dir: Path,
    *,
    min_median_coverage: float = 0.85,
) -> Optional[Dict[str, Any]]:
    """Verify a finished HyperMesh mesh projects onto sampled Vision foreground masks.

    Returns `None` when `silhouette_samples/index.json` is absent (no masks recorded).
    """
    sil_raw = Path(silhouette_dir)
    _reject_symlink(sil_raw, "silhouette_dir")
    if not sil_raw.is_dir():
        return None
    sil_root = sil_raw.resolve()
    raw_idx = sil_root / "index.json"
    _reject_symlink(raw_idx, "silhouette index.json")
    if not raw_idx.is_file():
        return None
    idx_path = ensure_within_dir(sil_root, raw_idx)
    if idx_path.stat().st_size > _MAX_SILHOUETTE_INDEX_BYTES:
        raise ValueError("silhouette_samples/index.json exceeds 2 MiB limit")

    _reject_symlink(Path(poses_json_path), "rig_poses.json")
    _reject_symlink(Path(mesh_path), "hypermesh output mesh")
    idx_data = json.loads(idx_path.read_text(encoding="utf-8"))
    samples = idx_data.get("samples") if isinstance(idx_data, dict) else None
    if not isinstance(samples, list) or not samples:
        return None

    poses_data = json.loads(Path(poses_json_path).read_text(encoding="utf-8"))
    views = poses_data.get("views") if isinstance(poses_data, dict) else None
    if not isinstance(views, list) or not views:
        return None

    import trimesh

    mesh = trimesh.load(mesh_path, force="mesh")
    if mesh is None or len(getattr(mesh, "vertices", ())) == 0 or len(getattr(mesh, "faces", ())) == 0:
        return {"passed": False, "median_coverage": 0.0, "min_coverage": 0.0, "views_checked": 0, "threshold": float(min_median_coverage)}

    max_pts = 40_000
    try:
        pts, _ = trimesh.sample.sample_surface(mesh, max_pts, seed=42)
        pts = np.asarray(pts, dtype=np.float64)
    except Exception:
        verts = np.asarray(mesh.vertices, dtype=np.float64)
        cents = np.asarray(mesh.triangles_center, dtype=np.float64)
        pts = np.vstack([verts, cents])
        if len(pts) > max_pts:
            pts = pts[:: max(1, len(pts) // max_pts)][:max_pts]

    covs: List[float] = []
    for entry in samples:
        if not isinstance(entry, dict):
            continue
        vi = entry.get("view_index")
        mask_name = entry.get("mask")
        if isinstance(vi, bool) or not isinstance(vi, int) or not (0 <= vi < len(views)):
            continue
        rel_mask = _validate_rel_file(sil_root, mask_name, "silhouette sample mask", required=False)
        if not rel_mask:
            continue
        mask_path = ensure_within_dir(sil_root, sil_root / rel_mask)
        with Image.open(mask_path) as im:
            raw_mask = np.asarray(im.convert("L"), dtype=np.uint8)
        fg_full = (raw_mask >= 128).astype(np.uint8) * 255
        dil_px = int(round(float(entry.get("dilate_px") or 0.0)))
        if dil_px > 0:
            k_rad = min(dil_px, 48)
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k_rad + 1, 2 * k_rad + 1))
            eroded = cv2.erode(fg_full, kernel)
            if int(np.count_nonzero(eroded)) >= 50:
                fg_full = eroded

        mh, mw = fg_full.shape[:2]
        scale = min(1.0, 256.0 / float(max(mw, mh)))
        ws = max(16, int(round(mw * scale)))
        hs = max(16, int(round(mh * scale)))
        fg_s = cv2.resize(fg_full, (ws, hs), interpolation=cv2.INTER_NEAREST) >= 128
        fg_count = int(np.count_nonzero(fg_s))
        if fg_count < 20:
            continue

        v = views[vi]
        R = np.asarray(v["R_world_to_cam"], dtype=np.float64)
        t = np.asarray(v["t_world_to_cam_mm"], dtype=np.float64)
        K = np.asarray(v["K"], dtype=np.float64)
        sx = float(ws) / float(v["width"])
        sy = float(hs) / float(v["height"])
        p_cam = (pts @ R.T) + t
        in_front = p_cam[:, 2] > 1.0
        if not np.any(in_front):
            covs.append(0.0)
            continue
        p_f = p_cam[in_front]
        u = np.round((K[0, 0] * sx) * (p_f[:, 0] / p_f[:, 2]) + (K[0, 2] * sx)).astype(np.int32)
        vv = np.round((K[1, 1] * sy) * (p_f[:, 1] / p_f[:, 2]) + (K[1, 2] * sy)).astype(np.int32)
        ok = (u >= 0) & (u < ws) & (vv >= 0) & (vv < hs)
        hit = np.zeros((hs, ws), dtype=np.uint8)
        hit[vv[ok], u[ok]] = 255
        hit = cv2.dilate(hit, np.ones((3, 3), dtype=np.uint8), iterations=1) >= 128
        covs.append(float(np.count_nonzero(hit & fg_s)) / float(fg_count))

    if not covs:
        return None
    med_cov = float(np.median(covs))
    min_cov = float(np.min(covs))
    thr = float(min_median_coverage)
    return {
        "passed": med_cov >= thr,
        "median_coverage": round(med_cov, 4),
        "min_coverage": round(min_cov, 4),
        "views_checked": len(covs),
        "threshold": thr,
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
    calibrate_lidar_to_mat: bool = True,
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

    lidar_mat_cal: Optional[Dict[str, Any]] = None
    if calibrate_lidar_to_mat:
        lidar_mat_cal = calibrate_lidar_depth_maps_to_mat_plane(views, input_root)

    resolved_bounds = _validate_bounds_mm(bounds_mm) if bounds_mm is not None else _compute_default_bounds_mm(views)

    manifest: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "units": "mm",
        "world_frame": "z_up",
        "bounds_mm": resolved_bounds,
        "voxel_size_mm": round(vox, 4),
        "views": views,
    }
    if lidar_mat_cal is not None:
        manifest["lidar_mat_calibration"] = lidar_mat_cal

    tmp_path = out_path.parent / f".{out_path.name}.{os.getpid()}.tmp"
    _reject_symlink(tmp_path, "temp rig_poses manifest")
    tmp_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(tmp_path, out_path)
    return manifest
