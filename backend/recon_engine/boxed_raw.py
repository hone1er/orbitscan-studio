# SPDX-License-Identifier: AGPL-3.0-or-later
"""2-pass boxed RealityKit `.raw` oriented bounding box (OBB) geometry helper.

Fits a robust Sim(3) transform between RealityKit Pass-1 `.poses` and known
millimeter camera poses (ArUco mat poses or calibrated rig kinematics), maps
the Pass-1 sparse `.pointCloud` into the platter millimeter frame, derives a
tight platter-aligned `OrientedBoundingBox` covering the part above the mat
(`z in [z_platter + 0.5 mm, z_top + margin]`, XY tightly bounded inside mat
radius + safety margin), and serializes `--bbox-json` for Pass-2 RealityKit
`.raw` reconstruction.

Returns `None` cleanly whenever poses, point cloud, or Sim(3) registration
cannot produce a high-confidence bounding box so callers safely fall back to
unboxed reconstruction.
"""

from __future__ import annotations

import importlib
import json
import math
import os
import struct
import uuid
from itertools import combinations
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

REALITYKIT_CUSTOM_POLY_CEILING = 250_000

DEFAULT_Z_FLOOR_CLEARANCE_MM = 0.5
DEFAULT_XY_MARGIN_MM = 12.0
DEFAULT_Z_TOP_MARGIN_MM = 12.0
DEFAULT_XY_SAFETY_MARGIN_MM = 15.0
DEFAULT_MIN_MATCHED_POSES = 4
DEFAULT_MIN_PART_POINTS = 24
DEFAULT_MAX_ARUCO_RMS_MM = 2.0
DEFAULT_MAX_RIG_RMS_MM = 3.5

MAX_RK_POSES_BYTES = 16 * 1024 * 1024
MAX_POINT_CLOUD_BYTES = 128 * 1024 * 1024

# Fallback platter radii (mm) if backend.calibration_mat cannot be imported
_FALLBACK_MAT_RADII_MM: Dict[str, float] = {
    "standard": 92.0,
    "macro": 56.0,
    "xl_450": 242.0,
}

_PLY_TYPE_STRUCT: Dict[str, Tuple[str, int]] = {
    "char": ("b", 1),
    "int8": ("b", 1),
    "uchar": ("B", 1),
    "uint8": ("B", 1),
    "short": ("h", 2),
    "int16": ("h", 2),
    "ushort": ("H", 2),
    "uint16": ("H", 2),
    "int": ("i", 4),
    "int32": ("i", 4),
    "uint": ("I", 4),
    "uint32": ("I", 4),
    "float": ("f", 4),
    "float32": ("f", 4),
    "double": ("d", 8),
    "float64": ("d", 8),
}


def _is_symlink_or_parent_symlink(path: Path) -> bool:
    try:
        return path.is_symlink() or path.parent.is_symlink()
    except OSError:
        return True


def _rodrigues_to_matrix(rvec: np.ndarray) -> np.ndarray:
    """Convert a 3-element Rodrigues rotation vector to a 3x3 rotation matrix."""
    v = np.asarray(rvec, dtype=np.float64).reshape(3)
    theta = float(np.linalg.norm(v))
    if theta < 1e-12:
        return np.eye(3, dtype=np.float64)
    k = v / theta
    K = np.array(
        [
            [0.0, -k[2], k[1]],
            [k[2], 0.0, -k[0]],
            [-k[1], k[0], 0.0],
        ],
        dtype=np.float64,
    )
    return np.eye(3, dtype=np.float64) + math.sin(theta) * K + (1.0 - math.cos(theta)) * (K @ K)


def rotation_matrix_to_quat_xyzw(R: np.ndarray) -> List[float]:
    """Convert a proper 3x3 rotation matrix (`det == +1`) to a unit `[qx, qy, qz, qw]` quaternion."""
    M = np.asarray(R, dtype=np.float64).reshape(3, 3)
    # Re-orthonormalize via SVD to guard against floating-point drift
    U, _, Vt = np.linalg.svd(M)
    S = np.eye(3, dtype=np.float64)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0.0:
        S[2, 2] = -1.0
    M = U @ S @ Vt

    trace = float(M[0, 0] + M[1, 1] + M[2, 2])
    if trace > 0.0:
        s = 2.0 * math.sqrt(trace + 1.0)
        qw = 0.25 * s
        qx = (M[2, 1] - M[1, 2]) / s
        qy = (M[0, 2] - M[2, 0]) / s
        qz = (M[1, 0] - M[0, 1]) / s
    elif M[0, 0] >= M[1, 1] and M[0, 0] >= M[2, 2]:
        s = 2.0 * math.sqrt(max(1e-16, 1.0 + M[0, 0] - M[1, 1] - M[2, 2]))
        qw = (M[2, 1] - M[1, 2]) / s
        qx = 0.25 * s
        qy = (M[0, 1] + M[1, 0]) / s
        qz = (M[0, 2] + M[2, 0]) / s
    elif M[1, 1] >= M[2, 2]:
        s = 2.0 * math.sqrt(max(1e-16, 1.0 + M[1, 1] - M[0, 0] - M[2, 2]))
        qw = (M[0, 2] - M[2, 0]) / s
        qx = (M[0, 1] + M[1, 0]) / s
        qy = 0.25 * s
        qz = (M[1, 2] + M[2, 1]) / s
    else:
        s = 2.0 * math.sqrt(max(1e-16, 1.0 + M[2, 2] - M[0, 0] - M[1, 1]))
        qw = (M[1, 0] - M[0, 1]) / s
        qx = (M[0, 2] + M[2, 0]) / s
        qy = (M[1, 2] + M[2, 1]) / s
        qz = 0.25 * s

    q = np.array([qx, qy, qz, qw], dtype=np.float64)
    norm = float(np.linalg.norm(q))
    if not math.isfinite(norm) or norm < 1e-12:
        return [0.0, 0.0, 0.0, 1.0]
    q /= norm
    # Canonical sign so q and -q map consistently
    if q[3] < 0.0 or (abs(q[3]) < 1e-12 and (q[0] < 0.0 or (abs(q[0]) < 1e-12 and q[1] < 0.0))):
        q = -q
    return [float(q[0]), float(q[1]), float(q[2]), float(q[3])]


def quat_xyzw_to_rotation_matrix(quat_xyzw: Sequence[float]) -> np.ndarray:
    """Convert unit `[qx, qy, qz, qw]` quaternion to a 3x3 right-handed rotation matrix."""
    q = np.asarray(quat_xyzw, dtype=np.float64).reshape(4)
    norm = float(np.linalg.norm(q))
    if not math.isfinite(norm) or norm < 1e-12:
        raise ValueError("Quaternion has zero or non-finite norm")
    qx, qy, qz, qw = (q / norm).tolist()
    return np.array(
        [
            [1.0 - 2.0 * (qy * qy + qz * qz), 2.0 * (qx * qy - qz * qw), 2.0 * (qx * qz + qy * qw)],
            [2.0 * (qx * qy + qz * qw), 1.0 - 2.0 * (qx * qx + qz * qz), 2.0 * (qy * qz - qx * qw)],
            [2.0 * (qx * qz - qy * qw), 2.0 * (qy * qz + qx * qw), 1.0 - 2.0 * (qx * qx + qy * qy)],
        ],
        dtype=np.float64,
    )


def obb_corners_world(
    center: Sequence[float],
    extent: Sequence[float],
    rotation_quat_xyzw: Sequence[float],
) -> np.ndarray:
    """Return the 8 world-space corner points `(8, 3)` of an `OrientedBoundingBox`."""
    c = np.asarray(center, dtype=np.float64).reshape(3)
    h = 0.5 * np.asarray(extent, dtype=np.float64).reshape(3)
    R = quat_xyzw_to_rotation_matrix(rotation_quat_xyzw)
    signs = np.array(
        [
            [-1.0, -1.0, -1.0],
            [+1.0, -1.0, -1.0],
            [-1.0, +1.0, -1.0],
            [+1.0, +1.0, -1.0],
            [-1.0, -1.0, +1.0],
            [+1.0, -1.0, +1.0],
            [-1.0, +1.0, +1.0],
            [+1.0, +1.0, +1.0],
        ],
        dtype=np.float64,
    )
    local = signs * h[None, :]
    return c[None, :] + (local @ R.T)


def solve_umeyama_sim3(
    src_xyz: np.ndarray,
    dst_xyz: np.ndarray,
) -> Tuple[float, np.ndarray, np.ndarray, float, float]:
    """Solve optimal proper 3D similarity transform `dst = s * (R @ src) + t` (`det(R) == +1`)."""
    s_pts = np.asarray(src_xyz, dtype=np.float64).reshape(-1, 3)
    d_pts = np.asarray(dst_xyz, dtype=np.float64).reshape(-1, 3)
    if len(s_pts) < 3 or len(s_pts) != len(d_pts):
        raise ValueError("solve_umeyama_sim3 requires >= 3 matched 3D point pairs")
    if not (np.all(np.isfinite(s_pts)) and np.all(np.isfinite(d_pts))):
        return 1.0, np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), 999.0, 999.0

    src_mean = s_pts.mean(axis=0)
    dst_mean = d_pts.mean(axis=0)
    src_c = s_pts - src_mean
    dst_c = d_pts - dst_mean

    var_src = float(np.mean(np.sum(src_c ** 2, axis=1)))
    if var_src < 1e-12:
        return 1.0, np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), 999.0, 999.0

    cov = (dst_c.T @ src_c) / float(len(s_pts))
    U, D, Vt = np.linalg.svd(cov)
    S = np.eye(3, dtype=np.float64)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0.0:
        S[2, 2] = -1.0
    R = U @ S @ Vt
    scale = float(np.trace(np.diag(D) @ S) / var_src)
    if not math.isfinite(scale) or scale <= 0.0:
        return 1.0, np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), 999.0, 999.0

    t = dst_mean - scale * (R @ src_mean)
    pred = (scale * (s_pts @ R.T)) + t
    errs = np.linalg.norm(pred - d_pts, axis=1)
    rms = float(np.sqrt(np.mean(errs ** 2)))
    max_err = float(np.max(errs))
    return scale, R, t, rms, max_err


def extract_camera_center_mm(entry: Any) -> Optional[np.ndarray]:
    """Extract a 3D camera optical center in mat millimeter coordinates."""
    if not isinstance(entry, dict):
        return None
    if entry.get("pose_valid") is False:
        return None
    for key in ("camera_center_mm", "camera_pos_mm", "position_mm"):
        val = entry.get(key)
        if val is not None:
            try:
                arr = np.asarray(val, dtype=np.float64).reshape(-1)
                if len(arr) == 3 and bool(np.all(np.isfinite(arr))):
                    return arr
            except (TypeError, ValueError):
                pass
    if entry.get("rvec") is not None and (entry.get("tvec_mm") is not None or entry.get("tvec") is not None):
        try:
            rvec = np.asarray(entry["rvec"], dtype=np.float64).reshape(3)
            tvec = np.asarray(
                entry["tvec_mm"] if entry.get("tvec_mm") is not None else entry["tvec"],
                dtype=np.float64,
            ).reshape(3)
            if bool(np.all(np.isfinite(rvec))) and bool(np.all(np.isfinite(tvec))):
                R = _rodrigues_to_matrix(rvec)
                return (-R.T @ tvec).reshape(3)
        except (TypeError, ValueError):
            pass
    if entry.get("T_mat_to_cam") is not None:
        try:
            T = np.asarray(entry["T_mat_to_cam"], dtype=np.float64)
            if T.shape == (4, 4) and bool(np.all(np.isfinite(T))):
                R = T[:3, :3]
                t = T[:3, 3]
                return (-R.T @ t).reshape(3)
        except (TypeError, ValueError):
            pass
    return None


def _extract_rk_pose_position(pose_entry: Any) -> Optional[np.ndarray]:
    if not isinstance(pose_entry, dict):
        return None
    pos = pose_entry.get("position")
    if pos is not None:
        try:
            arr = np.asarray(pos, dtype=np.float64).reshape(-1)
            if len(arr) == 3 and bool(np.all(np.isfinite(arr))):
                return arr
        except (TypeError, ValueError):
            pass
    if pose_entry.get("transform_4x4") is not None:
        try:
            T = np.asarray(pose_entry["transform_4x4"], dtype=np.float64)
            if T.shape == (4, 4) and bool(np.all(np.isfinite(T))):
                return T[:3, 3].copy()
        except (TypeError, ValueError):
            pass
    return None


def load_rk_poses(rk_poses_path: Path) -> List[Dict[str, Any]]:
    """Load Pass-1 RealityKit `.poses` JSON safely (refusing symlinks and oversized files)."""
    p = Path(rk_poses_path)
    if _is_symlink_or_parent_symlink(p) or not p.is_file():
        return []
    try:
        if p.stat().st_size > MAX_RK_POSES_BYTES:
            return []
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    poses_list = raw.get("poses") if isinstance(raw, dict) else (raw if isinstance(raw, list) else None)
    if not isinstance(poses_list, list):
        return []
    return [entry for entry in poses_list if isinstance(entry, dict)]


def _load_ply_points(path: Path) -> Optional[np.ndarray]:
    """Read vertex XYZ coordinates from an ASCII or binary_little_endian PLY file."""
    with path.open("rb") as fh:
        first = fh.readline().strip()
        if first != b"ply":
            return None
        fmt = ""
        vertex_count = 0
        in_vertex = False
        props: List[Tuple[str, str]] = []
        while True:
            line_b = fh.readline()
            if not line_b:
                return None
            line = line_b.decode("ascii", errors="replace").strip()
            if line == "end_header":
                break
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "format" and len(parts) >= 2:
                fmt = parts[1].lower()
            elif parts[0] == "element" and len(parts) >= 3:
                in_vertex = parts[1] == "vertex"
                if in_vertex:
                    vertex_count = int(parts[2])
            elif parts[0] == "property" and in_vertex and len(parts) >= 3:
                if parts[1] == "list":
                    return None
                props.append((parts[1].lower(), parts[2]))

        if vertex_count <= 0 or vertex_count > 5_000_000:
            return None
        prop_names = [name for _, name in props]
        if not all(axis in prop_names for axis in ("x", "y", "z")):
            return None
        ix, iy, iz = prop_names.index("x"), prop_names.index("y"), prop_names.index("z")

        if fmt == "ascii":
            coords: List[Tuple[float, float, float]] = []
            for _ in range(vertex_count):
                row = fh.readline()
                if not row:
                    break
                toks = row.decode("ascii", errors="replace").split()
                if len(toks) <= max(ix, iy, iz):
                    continue
                try:
                    x, y, z = float(toks[ix]), float(toks[iy]), float(toks[iz])
                    if math.isfinite(x) and math.isfinite(y) and math.isfinite(z):
                        coords.append((x, y, z))
                except ValueError:
                    continue
            return np.asarray(coords, dtype=np.float64).reshape(-1, 3) if coords else None

        if fmt == "binary_little_endian":
            fmt_chars = ["<"]
            stride = 0
            for ptype, _ in props:
                spec = _PLY_TYPE_STRUCT.get(ptype)
                if spec is None:
                    return None
                fmt_chars.append(spec[0])
                stride += spec[1]
            data = fh.read(vertex_count * stride)
            if len(data) < vertex_count * stride:
                return None
            # Fast path when x,y,z are the first three float32 properties
            if (
                ix == 0
                and iy == 1
                and iz == 2
                and props[0][0] in ("float", "float32")
                and props[1][0] in ("float", "float32")
                and props[2][0] in ("float", "float32")
            ):
                dtype_fields = []
                for idx, (ptype, pname) in enumerate(props):
                    sc = _PLY_TYPE_STRUCT[ptype][0]
                    dtype_fields.append((f"f{idx}_{pname}", f"<{sc}"))
                rec = np.frombuffer(data, dtype=np.dtype(dtype_fields), count=vertex_count)
                pts = np.column_stack(
                    [
                        rec[f"f0_{props[0][1]}"].astype(np.float64),
                        rec[f"f1_{props[1][1]}"].astype(np.float64),
                        rec[f"f2_{props[2][1]}"].astype(np.float64),
                    ]
                )
            else:
                st = struct.Struct("".join(fmt_chars))
                pts_list = []
                for rec_tuple in st.iter_unpack(data):
                    pts_list.append((float(rec_tuple[ix]), float(rec_tuple[iy]), float(rec_tuple[iz])))
                pts = np.asarray(pts_list, dtype=np.float64).reshape(-1, 3)
            finite = np.all(np.isfinite(pts), axis=1)
            pts = pts[finite]
            return pts if len(pts) > 0 else None

    return None


def load_point_cloud(point_cloud_path: Optional[Path]) -> Optional[np.ndarray]:
    """Load a Pass-1 RealityKit `.pointCloud` file (`.json` or `.ply`) as an `(N, 3)` float64 array."""
    if point_cloud_path is None:
        return None
    p = Path(point_cloud_path)
    if _is_symlink_or_parent_symlink(p) or not p.is_file():
        return None
    try:
        if p.stat().st_size > MAX_POINT_CLOUD_BYTES or p.stat().st_size == 0:
            return None
        if p.suffix.lower() == ".ply":
            return _load_ply_points(p)
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None

    pts_raw = raw.get("points") if isinstance(raw, dict) else (raw if isinstance(raw, list) else None)
    if not isinstance(pts_raw, list) or not pts_raw:
        return None
    try:
        arr = np.asarray(pts_raw, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] < 3:
            return None
        pts = arr[:, :3]
        finite = np.all(np.isfinite(pts), axis=1)
        pts = pts[finite]
        return pts if len(pts) > 0 else None
    except (TypeError, ValueError):
        return None


def _fit_sim3_against_targets(
    poses_list: List[Dict[str, Any]],
    ref_poses_mm: Dict[str, Dict[str, Any]],
    *,
    max_rms_mm: float,
    min_matches: int,
    source_label: str,
) -> Dict[str, Any]:
    if not poses_list or not isinstance(ref_poses_mm, dict) or not ref_poses_mm:
        return {"calibrated": False, "matched_poses": 0, "source": source_label, "reason": "poses_missing"}

    ref_exact: Dict[str, np.ndarray] = {}
    ref_base: Dict[str, np.ndarray] = {}
    ref_stem: Dict[str, np.ndarray] = {}
    for k, v in ref_poses_mm.items():
        center = extract_camera_center_mm(v)
        if center is None:
            continue
        ks = str(k)
        ref_exact[ks] = center
        kp = Path(ks)
        ref_base[kp.name.lower()] = center
        ref_stem[kp.stem.lower()] = center

    src_list: List[np.ndarray] = []
    dst_list: List[np.ndarray] = []
    for entry in poses_list:
        rk_pos = _extract_rk_pose_position(entry)
        if rk_pos is None:
            continue
        fname = str(entry.get("filename") or entry.get("id") or "")
        if not fname:
            continue
        fp = Path(fname)
        target = ref_exact.get(fname) if fname in ref_exact else ref_base.get(fp.name.lower())
        if target is None:
            target = ref_stem.get(fp.stem.lower())
        if target is not None:
            src_list.append(rk_pos)
            dst_list.append(target)

    n = len(src_list)
    if n < min_matches:
        return {
            "calibrated": False,
            "matched_poses": n,
            "source": source_label,
            "reason": f"only_{n}_matched_poses",
        }

    src = np.vstack(src_list)
    dst = np.vstack(dst_list)

    # Guard against degenerate (collinear or collapsed) camera constellations
    src_centered = src - src.mean(axis=0)
    dst_centered = dst - dst.mean(axis=0)
    src_sv = np.linalg.svd(src_centered, compute_uv=False)
    dst_sv = np.linalg.svd(dst_centered, compute_uv=False)
    if src_sv[0] < 1e-6 or src_sv[1] < 1e-4 * src_sv[0] or dst_sv[0] < 1.0 or dst_sv[1] < 1e-3 * dst_sv[0]:
        return {
            "calibrated": False,
            "matched_poses": n,
            "source": source_label,
            "reason": "degenerate_pose_geometry",
        }

    inlier_thresh_mm = max(2.5, float(max_rms_mm) * 1.5)
    best_inliers: Optional[np.ndarray] = None
    best_score: Tuple[int, float] = (-1, float("inf"))

    def _eval_subset(idxs: Sequence[int]) -> None:
        nonlocal best_inliers, best_score
        idx_arr = np.asarray(idxs, dtype=np.intp)
        try:
            s_c, R_c, t_c, _, _ = solve_umeyama_sim3(src[idx_arr], dst[idx_arr])
        except Exception:
            return
        if not math.isfinite(s_c) or s_c <= 0.0:
            return
        pred = (s_c * (src @ R_c.T)) + t_c
        errs = np.linalg.norm(pred - dst, axis=1)
        inl = errs <= inlier_thresh_mm
        cnt = int(np.sum(inl))
        if cnt < min_matches:
            return
        inl_rms = float(np.sqrt(np.mean(errs[inl] ** 2)))
        if cnt > best_score[0] or (cnt == best_score[0] and inl_rms < best_score[1]):
            best_score = (cnt, inl_rms)
            best_inliers = inl

    _eval_subset(list(range(n)))
    rng = np.random.default_rng(42)
    sample_k = 4 if n >= 5 else 3
    if n <= 10:
        for comb in combinations(range(n), sample_k):
            _eval_subset(list(comb))
    else:
        for _ in range(250):
            comb = rng.choice(n, size=sample_k, replace=False)
            _eval_subset(comb.tolist())

    inlier_mask = (
        best_inliers
        if (best_inliers is not None and int(np.sum(best_inliers)) >= min_matches)
        else np.ones(n, dtype=bool)
    )
    scale, R, t, rms_mm, max_mm = solve_umeyama_sim3(src[inlier_mask], dst[inlier_mask])

    all_pred = (scale * (src @ R.T)) + t
    all_errs = np.linalg.norm(all_pred - dst, axis=1)
    inlier_errs = all_errs[inlier_mask]
    med_err = float(np.median(inlier_errs))
    mad = float(np.median(np.abs(inlier_errs - med_err)))
    mad_thresh = max(1.5, min(inlier_thresh_mm, med_err + 3.0 * 1.4826 * mad))
    refined_mask = all_errs <= mad_thresh
    if int(np.sum(refined_mask)) >= min_matches:
        inlier_mask = refined_mask
        scale, R, t, rms_mm, max_mm = solve_umeyama_sim3(src[inlier_mask], dst[inlier_mask])

    inlier_count = int(np.sum(inlier_mask))
    inlier_ratio = float(inlier_count) / float(n)
    scale_ok = math.isfinite(scale) and (1.0 <= scale <= 100_000.0)
    rot_ok = bool(abs(float(np.linalg.det(R)) - 1.0) < 1e-3)
    ok = (
        inlier_count >= min_matches
        and inlier_ratio >= 0.45
        and scale_ok
        and rot_ok
        and math.isfinite(rms_mm)
        and rms_mm <= float(max_rms_mm)
    )
    reason = "ok"
    if not ok:
        if not scale_ok:
            reason = f"implausible_scale_{scale:.3f}"
        elif inlier_ratio < 0.45:
            reason = f"low_inlier_ratio_{inlier_count}_of_{n}"
        else:
            reason = f"rms_{rms_mm:.3f}mm_exceeds_{max_rms_mm:.1f}mm"

    return {
        "calibrated": bool(ok),
        "scale": float(scale),
        "R": R,
        "t": t,
        "rms_mm": float(rms_mm),
        "max_mm": float(max_mm),
        "matched_poses": n,
        "inlier_poses": inlier_count,
        "cam_centers_mat_mm": dst[inlier_mask],
        "source": source_label,
        "reason": reason,
    }


def fit_rk_to_mat_sim3(
    rk_poses_path: Path,
    frame_aruco_poses: Optional[Dict[str, Dict[str, Any]]] = None,
    rig_camera_poses_mm: Optional[Dict[str, Dict[str, Any]]] = None,
    *,
    max_aruco_rms_mm: float = DEFAULT_MAX_ARUCO_RMS_MM,
    max_rig_rms_mm: float = DEFAULT_MAX_RIG_RMS_MM,
    min_matches: int = DEFAULT_MIN_MATCHED_POSES,
) -> Dict[str, Any]:
    """Fit Sim(3) from RealityKit Pass-1 `.poses` to ArUco or rig camera poses in mat mm frame."""
    poses_list = load_rk_poses(rk_poses_path)
    if not poses_list:
        return {"calibrated": False, "matched_poses": 0, "source": "none", "reason": "rk_poses_missing_or_empty"}

    last_res: Dict[str, Any] = {
        "calibrated": False,
        "matched_poses": 0,
        "source": "none",
        "reason": "no_reference_poses",
    }
    if frame_aruco_poses:
        aruco_res = _fit_sim3_against_targets(
            poses_list,
            frame_aruco_poses,
            max_rms_mm=max_aruco_rms_mm,
            min_matches=min_matches,
            source_label="aruco",
        )
        if aruco_res.get("calibrated"):
            return aruco_res
        last_res = aruco_res

    if rig_camera_poses_mm:
        rig_res = _fit_sim3_against_targets(
            poses_list,
            rig_camera_poses_mm,
            max_rms_mm=max_rig_rms_mm,
            min_matches=min_matches,
            source_label="rig",
        )
        if rig_res.get("calibrated"):
            return rig_res
        last_res = rig_res

    return last_res


def get_mat_platter_radius_mm(
    preset_name: str = "standard",
    printer_scale_factor: float = 1.0,
) -> float:
    """Return the usable platter radius (mm) for the given calibration mat preset."""
    scale = float(printer_scale_factor) if math.isfinite(float(printer_scale_factor)) and float(printer_scale_factor) > 0 else 1.0
    key = str(preset_name or "standard").strip().lower()
    try:
        mat_mod = importlib.import_module("backend.calibration_mat")
        presets = getattr(mat_mod, "PRESETS", {})
        preset = presets.get(key) or presets.get("standard")
        if preset is not None:
            if getattr(preset, "layout_mode", "square") == "ring" and float(getattr(preset, "ring_radius_mm", 0.0)) > 0.0:
                return float(preset.ring_radius_mm) * scale
            outer_mm = float(getattr(preset, "outer_border_mm", 184.0))
            return 0.5 * outer_mm * scale
    except Exception:
        pass
    return _FALLBACK_MAT_RADII_MM.get(key, _FALLBACK_MAT_RADII_MM["standard"]) * scale


def collect_rig_camera_poses_mm(
    selected_frames: Sequence[Dict[str, Any]],
    staged_names: Dict[str, str],
    rig_calibration: Optional[Dict[str, Any]],
) -> Dict[str, Dict[str, List[float]]]:
    """Build `{staged_filename: {"camera_center_mm": [x, y, z]}}` from rig poses + calibration."""
    if not isinstance(rig_calibration, dict) or not rig_calibration or rig_calibration.get("valid") is False:
        return {}
    valid_rig_frames: List[Tuple[Dict[str, Any], float, float]] = []
    for f in selected_frames:
        rp = f.get("rig_pose")
        if not isinstance(rp, dict):
            continue
        tt_raw = rp.get("turntable_deg")
        arm_raw = rp.get("arm_deg")
        if tt_raw is None or arm_raw is None or isinstance(tt_raw, bool) or isinstance(arm_raw, bool):
            continue
        try:
            tt_v = float(tt_raw)
            arm_v = float(arm_raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(tt_v) and math.isfinite(arm_v):
            valid_rig_frames.append((f, tt_v, arm_v))
    if len(valid_rig_frames) < 4:
        return {}

    try:
        rk_mod = importlib.import_module("backend.rig_kinematics")
        predict_fn = getattr(rk_mod, "predict_camera_pose", None)
    except ImportError:
        return {}
    if not callable(predict_fn):
        return {}

    out: Dict[str, Dict[str, List[float]]] = {}
    for f, tt_v, arm_v in valid_rig_frames:
        fname = staged_names.get(str(f.get("id", "")), str(f.get("filename", "")))
        if not fname:
            continue
        try:
            pred = predict_fn(rig_calibration, tt_v, arm_v)
            c_arr: Optional[np.ndarray] = None
            if isinstance(pred, dict):
                if pred.get("camera_center_mm") is not None:
                    c_arr = np.asarray(pred["camera_center_mm"], dtype=np.float64).reshape(3)
                elif pred.get("T_mat_to_cam") is not None:
                    t_mat = np.asarray(pred["T_mat_to_cam"], dtype=np.float64).reshape(4, 4)
                    c_arr = -(t_mat[:3, :3].T @ t_mat[:3, 3])
            elif isinstance(pred, tuple) and len(pred) == 2:
                r_w2c = np.asarray(pred[0], dtype=np.float64).reshape(3, 3)
                t_w2c = np.asarray(pred[1], dtype=np.float64).reshape(3)
                c_arr = -(r_w2c.T @ t_w2c)
            if c_arr is not None and bool(np.all(np.isfinite(c_arr))):
                out[fname] = {"camera_center_mm": c_arr.tolist()}
        except Exception:
            continue
    return out


def compute_platter_aligned_obb(
    rk_poses_path: Path,
    *,
    point_cloud_path: Optional[Path] = None,
    point_cloud_rk: Optional[np.ndarray] = None,
    frame_aruco_poses: Optional[Dict[str, Dict[str, Any]]] = None,
    rig_camera_poses_mm: Optional[Dict[str, Dict[str, Any]]] = None,
    preset_name: str = "standard",
    printer_scale_factor: float = 1.0,
    mat_radius_mm: Optional[float] = None,
    z_platter_mm: float = 0.0,
    z_floor_clearance_mm: float = DEFAULT_Z_FLOOR_CLEARANCE_MM,
    xy_margin_mm: float = DEFAULT_XY_MARGIN_MM,
    z_top_margin_mm: float = DEFAULT_Z_TOP_MARGIN_MM,
    xy_safety_margin_mm: float = DEFAULT_XY_SAFETY_MARGIN_MM,
    max_aruco_rms_mm: float = DEFAULT_MAX_ARUCO_RMS_MM,
    max_rig_rms_mm: float = DEFAULT_MAX_RIG_RMS_MM,
    min_matches: int = DEFAULT_MIN_MATCHED_POSES,
    min_part_points: int = DEFAULT_MIN_PART_POINTS,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    """Derive a tight platter-aligned RealityKit OBB from Pass-1 poses + sparse point cloud.

    Returns `(obb_payload, diagnostics)` where `obb_payload` is `None` whenever high-confidence
    Sim(3) registration or part point-cloud bounds cannot be established.
    """
    sim3 = fit_rk_to_mat_sim3(
        rk_poses_path,
        frame_aruco_poses=frame_aruco_poses,
        rig_camera_poses_mm=rig_camera_poses_mm,
        max_aruco_rms_mm=max_aruco_rms_mm,
        max_rig_rms_mm=max_rig_rms_mm,
        min_matches=min_matches,
    )
    if not sim3.get("calibrated"):
        return None, {
            "ok": False,
            "reason": f"sim3_failed:{sim3.get('reason', 'unknown')}",
            "sim3_rms_mm": sim3.get("rms_mm"),
            "matched_poses": sim3.get("matched_poses", 0),
            "summary": None,
        }

    pts_rk = (
        np.asarray(point_cloud_rk, dtype=np.float64).reshape(-1, 3)
        if point_cloud_rk is not None
        else load_point_cloud(point_cloud_path)
    )
    if pts_rk is None or len(pts_rk) < min_part_points:
        return None, {
            "ok": False,
            "reason": "point_cloud_missing_or_sparse",
            "point_count": int(len(pts_rk)) if pts_rk is not None else 0,
            "summary": None,
        }
    finite_mask = np.all(np.isfinite(pts_rk), axis=1)
    pts_rk = pts_rk[finite_mask]
    if len(pts_rk) < min_part_points:
        return None, {
            "ok": False,
            "reason": "point_cloud_missing_or_sparse",
            "point_count": int(len(pts_rk)),
            "summary": None,
        }

    scale = float(sim3["scale"])
    R = np.asarray(sim3["R"], dtype=np.float64)
    t = np.asarray(sim3["t"], dtype=np.float64)

    pts_mat = (scale * (pts_rk @ R.T)) + t
    eff_mat_radius = (
        float(mat_radius_mm)
        if (mat_radius_mm is not None and math.isfinite(float(mat_radius_mm)) and float(mat_radius_mm) > 5.0)
        else get_mat_platter_radius_mm(preset_name=preset_name, printer_scale_factor=printer_scale_factor)
    )
    max_xy_bound = eff_mat_radius + max(0.0, float(xy_safety_margin_mm))

    cam_centers = sim3.get("cam_centers_mat_mm")
    cam_z_max = float(np.max(cam_centers[:, 2])) if isinstance(cam_centers, np.ndarray) and len(cam_centers) else 300.0
    z_ceiling_mm = min(1200.0, max(eff_mat_radius * 2.5, cam_z_max + 80.0))

    r_xy = np.hypot(pts_mat[:, 0], pts_mat[:, 1])
    z_vals = pts_mat[:, 2]

    # Exclude platter/mat surface noise when estimating the part's XY footprint & Z top,
    # falling back to z_floor_clearance_mm for very thin/flat parts (e.g., gaskets/coins).
    z_detect_min = float(z_platter_mm) + max(1.5, float(z_floor_clearance_mm))
    part_mask = (r_xy <= max_xy_bound) & (z_vals >= z_detect_min) & (z_vals <= z_ceiling_mm)
    if int(np.sum(part_mask)) < min_part_points:
        z_floor_only = float(z_platter_mm) + max(0.0, float(z_floor_clearance_mm))
        part_mask = (r_xy <= eff_mat_radius) & (z_vals >= z_floor_only) & (z_vals <= z_ceiling_mm)

    part_pts = pts_mat[part_mask]
    if len(part_pts) < min_part_points:
        return None, {
            "ok": False,
            "reason": f"insufficient_part_points:{len(part_pts)}",
            "point_count": int(len(pts_mat)),
            "part_point_count": int(len(part_pts)),
            "summary": None,
        }

    x_lo, x_hi = [float(v) for v in np.percentile(part_pts[:, 0], [0.5, 99.5])]
    y_lo, y_hi = [float(v) for v in np.percentile(part_pts[:, 1], [0.5, 99.5])]
    z_top = float(np.percentile(part_pts[:, 2], 99.5))

    span_xy = max(x_hi - x_lo, y_hi - y_lo)
    xy_pad = min(25.0, max(float(xy_margin_mm), 0.08 * max(1.0, span_xy)))
    z_pad = min(30.0, max(float(z_top_margin_mm), 0.08 * max(1.0, z_top - float(z_platter_mm))))

    x_min = max(-max_xy_bound, x_lo - xy_pad)
    x_max = min(+max_xy_bound, x_hi + xy_pad)
    y_min = max(-max_xy_bound, y_lo - xy_pad)
    y_max = min(+max_xy_bound, y_hi + xy_pad)
    z_min = float(z_platter_mm) + float(z_floor_clearance_mm)
    z_max = max(z_min + 3.0, z_top + z_pad)

    ex = x_max - x_min
    ey = y_max - y_min
    ez = z_max - z_min
    if not (
        math.isfinite(ex)
        and math.isfinite(ey)
        and math.isfinite(ez)
        and ex >= 5.0
        and ey >= 5.0
        and ez >= 3.0
        and ex <= 2.0 * max_xy_bound + 1e-3
        and ey <= 2.0 * max_xy_bound + 1e-3
        and ez <= z_ceiling_mm + 40.0
    ):
        return None, {
            "ok": False,
            "reason": "degenerate_obb_extents",
            "summary": None,
        }

    center_mat = np.array(
        [0.5 * (x_min + x_max), 0.5 * (y_min + y_max), 0.5 * (z_min + z_max)],
        dtype=np.float64,
    )
    extent_mat = np.array([ex, ey, ez], dtype=np.float64)

    R_mat_to_rk = R.T
    center_rk = (R_mat_to_rk @ (center_mat - t)) / scale
    extent_rk = extent_mat / scale
    quat_xyzw = rotation_matrix_to_quat_xyzw(R_mat_to_rk)

    if not (
        bool(np.all(np.isfinite(center_rk)))
        and bool(np.all(np.isfinite(extent_rk)))
        and bool(np.all(extent_rk > 1e-6))
    ):
        return None, {
            "ok": False,
            "reason": "non_finite_rk_obb",
            "summary": None,
        }

    mat_bounds_mm = {
        "x_min": round(x_min, 3),
        "x_max": round(x_max, 3),
        "y_min": round(y_min, 3),
        "y_max": round(y_max, 3),
        "z_min": round(z_min, 3),
        "z_max": round(z_max, 3),
        "extent_mm": [round(ex, 3), round(ey, 3), round(ez, 3)],
        "z_platter_mm": round(float(z_platter_mm), 3),
        "z_floor_clearance_mm": round(float(z_floor_clearance_mm), 3),
        "mat_radius_mm": round(eff_mat_radius, 3),
    }

    obb_payload: Dict[str, Any] = {
        "center": [float(v) for v in center_rk.tolist()],
        "extent": [float(v) for v in extent_rk.tolist()],
        "rotation_quat_xyzw": [float(v) for v in quat_xyzw],
        "frame": "realitykit_world",
        "mat_bounds_mm": mat_bounds_mm,
        "sim3": {
            "scale_mm_per_rk": round(scale, 6),
            "rms_mm": round(float(sim3["rms_mm"]), 4),
            "max_mm": round(float(sim3["max_mm"]), 4),
            "matched_poses": int(sim3["matched_poses"]),
            "inlier_poses": int(sim3["inlier_poses"]),
            "source": str(sim3["source"]),
        },
        "part_point_count": int(len(part_pts)),
        "total_point_count": int(len(pts_mat)),
    }

    summary = {
        "center": [round(float(v), 6) for v in center_rk.tolist()],
        "extent": [round(float(v), 6) for v in extent_rk.tolist()],
        "rotation_quat_xyzw": [round(float(v), 6) for v in quat_xyzw],
        "mat_bounds_mm": mat_bounds_mm,
        "sim3_rms_mm": round(float(sim3["rms_mm"]), 4),
        "sim3_inliers": int(sim3["inlier_poses"]),
        "sim3_matched": int(sim3["matched_poses"]),
        "sim3_source": str(sim3["source"]),
        "part_point_count": int(len(part_pts)),
    }

    return obb_payload, {
        "ok": True,
        "reason": "ok",
        "summary": summary,
    }


def build_and_write_bbox_json(
    rk_poses_path: Path,
    out_path: Path,
    *,
    point_cloud_path: Optional[Path] = None,
    point_cloud_rk: Optional[np.ndarray] = None,
    frame_aruco_poses: Optional[Dict[str, Dict[str, Any]]] = None,
    rig_camera_poses_mm: Optional[Dict[str, Dict[str, Any]]] = None,
    preset_name: str = "standard",
    printer_scale_factor: float = 1.0,
    mat_radius_mm: Optional[float] = None,
    z_platter_mm: float = 0.0,
    z_floor_clearance_mm: float = DEFAULT_Z_FLOOR_CLEARANCE_MM,
    xy_margin_mm: float = DEFAULT_XY_MARGIN_MM,
    z_top_margin_mm: float = DEFAULT_Z_TOP_MARGIN_MM,
    xy_safety_margin_mm: float = DEFAULT_XY_SAFETY_MARGIN_MM,
    max_aruco_rms_mm: float = DEFAULT_MAX_ARUCO_RMS_MM,
    max_rig_rms_mm: float = DEFAULT_MAX_RIG_RMS_MM,
    min_matches: int = DEFAULT_MIN_MATCHED_POSES,
    min_part_points: int = DEFAULT_MIN_PART_POINTS,
) -> Tuple[Optional[Path], Dict[str, Any]]:
    """Compute a platter-aligned RealityKit OBB and atomically write `--bbox-json`.

    Returns `(out_path, diagnostics)` on success, or `(None, diagnostics)` cleanly on fallback.
    """
    target = Path(out_path)
    if _is_symlink_or_parent_symlink(target):
        return None, {"ok": False, "reason": "symlink_bbox_output_refused", "summary": None}

    obb, diag = compute_platter_aligned_obb(
        rk_poses_path,
        point_cloud_path=point_cloud_path,
        point_cloud_rk=point_cloud_rk,
        frame_aruco_poses=frame_aruco_poses,
        rig_camera_poses_mm=rig_camera_poses_mm,
        preset_name=preset_name,
        printer_scale_factor=printer_scale_factor,
        mat_radius_mm=mat_radius_mm,
        z_platter_mm=z_platter_mm,
        z_floor_clearance_mm=z_floor_clearance_mm,
        xy_margin_mm=xy_margin_mm,
        z_top_margin_mm=z_top_margin_mm,
        xy_safety_margin_mm=xy_safety_margin_mm,
        max_aruco_rms_mm=max_aruco_rms_mm,
        max_rig_rms_mm=max_rig_rms_mm,
        min_matches=min_matches,
        min_part_points=min_part_points,
    )
    if obb is None:
        return None, diag

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp_path.write_text(json.dumps(obb, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp_path, target)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None, {"ok": False, "reason": f"bbox_write_failed:{exc}", "summary": None}

    return target, diag


def verify_pass2_boxed_raw_alignment(
    pass1_poses_path: Optional[Path],
    pass2_poses_path: Optional[Path],
    bbox_summary: Optional[Dict[str, Any]],
    *,
    max_drift_mm: float = 15.0,
) -> Dict[str, Any]:
    """Verify Pass-2 RealityKit poses stayed in Pass-1's world frame so the OBB did not clip the part."""
    if pass1_poses_path is None or pass2_poses_path is None:
        return {"ok": False, "drift_mm": None, "matched_poses": 0, "reason": "pass2_poses_missing"}

    p1_list = load_rk_poses(Path(pass1_poses_path))
    p2_list = load_rk_poses(Path(pass2_poses_path))
    if not p1_list or not p2_list:
        return {"ok": False, "drift_mm": None, "matched_poses": 0, "reason": "pass2_poses_empty"}

    p1_map: Dict[str, np.ndarray] = {}
    for entry in p1_list:
        pos = _extract_rk_pose_position(entry)
        fname = str(entry.get("filename") or entry.get("id") or "").strip()
        if pos is not None and fname:
            p1_map[Path(fname).name.lower()] = pos

    deltas: List[np.ndarray] = []
    for entry in p2_list:
        pos2 = _extract_rk_pose_position(entry)
        fname = str(entry.get("filename") or entry.get("id") or "").strip()
        if pos2 is None or not fname:
            continue
        pos1 = p1_map.get(Path(fname).name.lower())
        if pos1 is not None:
            deltas.append(pos2 - pos1)

    if len(deltas) < DEFAULT_MIN_MATCHED_POSES:
        return {
            "ok": False,
            "drift_mm": None,
            "matched_poses": len(deltas),
            "reason": f"pass2_insufficient_matched_poses:{len(deltas)}",
        }

    delta_arr = np.vstack(deltas)
    med_delta = np.median(delta_arr, axis=0)
    drift_rk = float(np.linalg.norm(med_delta))
    scale_mm = None
    if isinstance(bbox_summary, dict):
        sim3_obj = bbox_summary.get("sim3") if isinstance(bbox_summary.get("sim3"), dict) else {}
        raw_scale = sim3_obj.get("scale_mm_per_rk") or bbox_summary.get("scale_mm_per_rk")
        if isinstance(raw_scale, (int, float)) and not isinstance(raw_scale, bool) and float(raw_scale) > 0.0:
            scale_mm = float(raw_scale)
    if scale_mm is None and pass1_poses_path is not None:
        bbox_cand = Path(pass1_poses_path).parent / "rk_bbox.json"
        if not _is_symlink_or_parent_symlink(bbox_cand) and bbox_cand.is_file():
            try:
                raw_bb = json.loads(bbox_cand.read_text(encoding="utf-8"))
                raw_sc = ((raw_bb.get("sim3") or {}).get("scale_mm_per_rk")) if isinstance(raw_bb, dict) else None
                if isinstance(raw_sc, (int, float)) and not isinstance(raw_sc, bool) and float(raw_sc) > 0.0:
                    scale_mm = float(raw_sc)
            except (OSError, ValueError):
                pass

    if scale_mm is not None and math.isfinite(scale_mm):
        drift_mm = round(drift_rk * scale_mm, 3)
        ok = drift_mm <= float(max_drift_mm)
        reason = "ok" if ok else f"pass2_frame_drift_{drift_mm:.1f}mm_gt_{float(max_drift_mm):.1f}mm"
        return {
            "ok": ok,
            "drift_mm": drift_mm,
            "drift_rk": round(drift_rk, 5),
            "matched_poses": len(deltas),
            "reason": reason,
        }

    ok = drift_rk <= 0.035
    reason = "ok" if ok else f"pass2_frame_drift_{drift_rk:.4f}rk_gt_0.035rk"
    return {
        "ok": ok,
        "drift_mm": None,
        "drift_rk": round(drift_rk, 5),
        "matched_poses": len(deltas),
        "reason": reason,
    }
