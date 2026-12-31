# SPDX-License-Identifier: AGPL-3.0-or-later
"""Active Vision Geometry, Next-Best-View (NBV) Planner & CAD Wireframe Overlay.

Provides deterministic, CPU-fast geometry primitives for OrbitScan Studio's
closed-loop active inspection and NBV capture tracks:

1. `solve_aim_pose_for_feature`:
   Solves optimal `(turntable_deg, arm_deg, zoom_factor)` to inspect a target
   3D feature point/normal using solved AutoRig kinematics, session-frame orbit
   fitting, or a nominal 380 mm orbit fallback — strictly clamped to arm bounds.
2. `plan_nbv_mesh_views`:
   Samples surface points/normals on a mesh, raycasts unoccluded visibility
   against the mesh and opaque `z = 0` platter plane, greedily selects up to 24
   next-best views maximizing newly observed under-covered surface area, and
   orders them for minimal turntable motion.
3. `project_cad_wireframe_on_photo`:
   Extracts sharp crease (>28 deg), boundary, and camera-facing silhouette edges
   from a CAD mesh, clips behind-camera segments cleanly, and atomically writes
   an anti-aliased cyan/green wireframe overlay onto an upright photo.
4. `verify_part_stationary_on_platter`:
   Checks whether the scanned part shifted or rotated on the platter between a
   reference frame and a freshly captured frame, using ArUco mat calibration
   when visible and silhouette/phase-correlation fallback otherwise.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import trimesh
from PIL import Image

from backend.calibration_mat import PRESETS, PresetName
from backend.rig_kinematics import predict_camera_pose
from backend.security import ensure_within_dir
from backend.vision_pipeline import (
    detect_mat_pose,
    estimate_camera_matrix,
    load_image_rgb_and_exif,
)

# Valid discrete phone zoom stops for auto-framing (ultra-wide, wide 1x, 1.5x crop, 2x crop, tele 4x)
VALID_ZOOM_STOPS: Tuple[float, ...] = (0.5, 1.0, 1.5, 2.0, 4.0)
ZOOM_MIN: float = 0.5
ZOOM_MAX: float = 8.0

# Hard safety limits & nominal defaults
DEFAULT_ARM_BOUNDS_DEG: Tuple[float, float] = (15.0, 65.0)
MAX_NBV_VIEWS: int = 24
NOMINAL_ORBIT_RADIUS_MM: float = 380.0
NOMINAL_SENSOR_W_PX: int = 4032
NOMINAL_SENSOR_H_PX: int = 3024
NOMINAL_FOCAL_35MM: float = 24.0
MAX_MESH_BYTES: int = 200 * 1024 * 1024
MAX_MESH_FACES: int = 10_000_000
MAX_STATIONARY_DECODE_DIM: int = 1280
MIN_VISIBILITY_COS: float = 0.25
CREASE_DIHEDRAL_DEG: float = 28.0
NEAR_CLIP_Z_MM: float = 1.0


# ---------------------------------------------------------------------------
# Path Safety & Validation Helpers
# ---------------------------------------------------------------------------


def _reject_symlink(path: Path, label: str = "path") -> None:
    """Refuse symlinked input/output paths BEFORE resolving them."""
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path.name}")


def _reject_symlink_ancestors(path: Path, label: str = "path") -> None:
    """Refuse symlinked parent or non-root ancestor directories BEFORE mkdir/resolve.

    Top-level OS system symlinks (e.g. macOS `/var -> private/var`, `/tmp -> private/tmp`,
    where `len(parts) <= 2` on absolute paths) are skipped so standard temp paths remain valid.
    """
    parent = path.parent
    if parent != path and parent != Path("."):
        _reject_symlink(parent, label=f"{label} parent")
    for anc in path.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        _reject_symlink(anc, label=f"{label} ancestor")


def _validate_input_file(path: str | Path, label: str) -> Path:
    """Validate an existing non-symlinked input file path and its parent/ancestors."""
    raw = Path(path).expanduser()
    _reject_symlink(raw, label=label)
    _reject_symlink_ancestors(raw, label=label)
    resolved = ensure_within_dir(raw.parent, raw)
    if not resolved.is_file():
        raise FileNotFoundError(f"{label} not found: {raw.name}")
    return resolved


def _validate_output_file(path: str | Path, label: str) -> Path:
    """Validate a non-symlinked output file path and its parent/ancestors before mkdir."""
    raw = Path(path).expanduser()
    _reject_symlink(raw, label=label)
    _reject_symlink_ancestors(raw, label=label)
    raw.parent.mkdir(parents=True, exist_ok=True)
    return ensure_within_dir(raw.parent, raw)


def _validate_vec3(vec: Sequence[float] | np.ndarray, label: str) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float64).reshape(-1)
    if arr.size != 3 or not np.all(np.isfinite(arr)):
        raise ValueError(f"{label} must be a finite 3-element vector")
    return arr


def _validate_mat4x4(mat: Sequence[Sequence[float]] | np.ndarray, label: str) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float64)
    if arr.shape != (4, 4) or not np.all(np.isfinite(arr)):
        raise ValueError(f"{label} must be a finite (4, 4) matrix")
    return arr


def _validate_arm_bounds(arm_bounds_deg: Tuple[float, float]) -> Tuple[float, float]:
    if not isinstance(arm_bounds_deg, (tuple, list)) or len(arm_bounds_deg) != 2:
        raise ValueError("arm_bounds_deg must be a 2-tuple (min_deg, max_deg)")
    lo, hi = float(arm_bounds_deg[0]), float(arm_bounds_deg[1])
    if not (math.isfinite(lo) and math.isfinite(hi)) or lo > hi:
        raise ValueError(f"Invalid arm_bounds_deg: {arm_bounds_deg!r}")
    lo = max(0.0, min(90.0, lo))
    hi = max(lo, min(90.0, hi))
    return lo, hi


def _snap_zoom(zoom: float) -> float:
    zf = float(zoom)
    if not math.isfinite(zf) or zf <= 0.0:
        raise ValueError(f"zoom_factor must be finite and > 0, got {zoom!r}")
    return float(min(VALID_ZOOM_STOPS, key=lambda stop: (abs(stop - zf), stop)))


def _load_trimesh_safe(mesh_path: str | Path, label: str = "mesh_path") -> Tuple[trimesh.Trimesh, Path]:
    resolved = _validate_input_file(mesh_path, label=label)
    st = resolved.stat()
    if st.st_size > MAX_MESH_BYTES:
        raise ValueError(
            f"{label} exceeds maximum allowed size ({MAX_MESH_BYTES // (1024 * 1024)} MB): {resolved.name}"
        )
    loaded = trimesh.load(str(resolved), force="mesh", process=True)
    if isinstance(loaded, trimesh.Scene):
        geoms = [
            g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0
        ]
        if not geoms:
            raise ValueError(f"Mesh scene contains no triangle geometry: {resolved.name}")
        mesh = trimesh.util.concatenate(geoms)
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise ValueError(f"Unsupported mesh type in {resolved.name}")
    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise ValueError(f"Mesh is empty: {resolved.name}")
    if len(mesh.faces) > MAX_MESH_FACES:
        raise ValueError(f"Mesh face count ({len(mesh.faces)}) exceeds limit ({MAX_MESH_FACES})")
    return mesh, resolved


# ---------------------------------------------------------------------------
# Camera Orbit, Rig Calibration & Frame Pose Helpers
# ---------------------------------------------------------------------------


def _is_valid_rig_calibration(rig_calibration: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(rig_calibration, dict) or not rig_calibration:
        return False
    if rig_calibration.get("valid") is False or rig_calibration.get("status") == "fail":
        return False
    for key in ("turntable", "elevation_arm", "camera_to_arm_extrinsic"):
        if not isinstance(rig_calibration.get(key), dict):
            return False
    tt = rig_calibration["turntable"]
    arm = rig_calibration["elevation_arm"]
    ext = rig_calibration["camera_to_arm_extrinsic"]
    return (
        tt.get("center_mm") is not None
        and tt.get("axis_unit") is not None
        and arm.get("pivot_mm") is not None
        and arm.get("axis_unit") is not None
        and ext.get("offset_mm") is not None
    )


def _extract_cam_center_from_pose_dict(pose: Dict[str, Any]) -> Optional[np.ndarray]:
    if not isinstance(pose, dict):
        return None
    if pose.get("pose_valid") is False:
        return None
    for key in ("camera_center_mm", "camera_pos_mm", "position_mm"):
        raw = pose.get(key)
        if raw is not None:
            try:
                arr = np.asarray(raw, dtype=np.float64).reshape(-1)
                if arr.size == 3 and np.all(np.isfinite(arr)):
                    return arr
            except (TypeError, ValueError):
                pass
    T_raw = pose.get("T_mat_to_cam")
    if T_raw is not None:
        try:
            T = np.asarray(T_raw, dtype=np.float64)
            if T.shape == (4, 4) and np.all(np.isfinite(T)):
                R = T[:3, :3]
                t = T[:3, 3]
                c = (-R.T @ t).reshape(3)
                if np.all(np.isfinite(c)):
                    return c
        except (TypeError, ValueError):
            pass
    return None


def _extract_frame_pose_info(frame: Dict[str, Any]) -> Tuple[Optional[np.ndarray], Optional[Tuple[float, float]], Optional[np.ndarray]]:
    """Extract `(camera_center_mm, (tt_deg, arm_deg), K)` from a session frame record."""
    if not isinstance(frame, dict):
        return None, None, None

    cam_center: Optional[np.ndarray] = None
    K_mat: Optional[np.ndarray] = None

    candidates: List[Dict[str, Any]] = []
    analysis = frame.get("analysis")
    if isinstance(analysis, dict) and isinstance(analysis.get("pose"), dict):
        candidates.append(analysis["pose"])
    if isinstance(frame.get("pose"), dict):
        candidates.append(frame["pose"])
    candidates.append(frame)

    for cand in candidates:
        if cam_center is None:
            cam_center = _extract_cam_center_from_pose_dict(cand)
        if K_mat is None and cand.get("K") is not None:
            try:
                k_arr = np.asarray(cand["K"], dtype=np.float64)
                if k_arr.shape == (3, 3) and np.all(np.isfinite(k_arr)) and float(k_arr[0, 0]) > 0.0:
                    K_mat = k_arr
            except (TypeError, ValueError):
                pass

    rig_angles: Optional[Tuple[float, float]] = None
    rp = frame.get("rig_pose") if isinstance(frame.get("rig_pose"), dict) else frame
    tt_raw = rp.get("turntable_deg")
    if tt_raw is None:
        tt_raw = rp.get("theta_deg")
    arm_raw = rp.get("arm_deg")
    if arm_raw is None:
        arm_raw = rp.get("elevation_deg")
    if tt_raw is not None:
        try:
            tt_f = float(tt_raw)
            arm_f = float(arm_raw) if arm_raw is not None else 35.0
            if math.isfinite(tt_f) and math.isfinite(arm_f):
                rig_angles = (tt_f, arm_f)
        except (TypeError, ValueError):
            pass

    return cam_center, rig_angles, K_mat


def _fit_orbit_model_from_frames(
    session_frames: Optional[Sequence[Dict[str, Any]]],
) -> Optional[Dict[str, Any]]:
    """Fit a simple spherical orbit `(r_orbit, az0_deg, tt_sign, z_bias_mm)` from session frame poses."""
    if not session_frames:
        return None

    centers: List[np.ndarray] = []
    paired_az_tt: List[Tuple[float, float]] = []
    k_list: List[np.ndarray] = []

    for frame in session_frames:
        c, angles, k_mat = _extract_frame_pose_info(frame)
        if k_mat is not None:
            k_list.append(k_mat)
        if c is not None and float(c[2]) > 5.0:
            r = float(np.linalg.norm(c))
            if 50.0 <= r <= 2000.0:
                centers.append(c)
                if angles is not None and math.hypot(float(c[0]), float(c[1])) > 10.0:
                    az = math.degrees(math.atan2(float(c[1]), float(c[0])))
                    paired_az_tt.append((az, angles[0]))

    if not centers:
        return None

    pts = np.vstack(centers)
    r_orbit = float(np.clip(np.median(np.linalg.norm(pts, axis=1)), 100.0, 1200.0))

    # Fit azimuth offset and turntable rotation sign if paired frames exist
    best_sign = 1.0
    best_az0 = 0.0
    if len(paired_az_tt) >= 2:
        best_res = -1.0
        for sign in (1.0, -1.0):
            diffs_rad = [math.radians(az - sign * tt) for az, tt in paired_az_tt]
            cx = float(np.mean(np.cos(diffs_rad)))
            sy = float(np.mean(np.sin(diffs_rad)))
            res_len = math.hypot(cx, sy)
            if res_len > best_res:
                best_res = res_len
                best_sign = sign
                best_az0 = math.degrees(math.atan2(sy, cx))
        if best_res < 0.7:
            best_sign = 1.0
            best_az0 = 0.0

    k_med = np.median(np.stack(k_list, axis=0), axis=0) if k_list else None
    return {
        "r_orbit_mm": r_orbit,
        "az0_deg": best_az0,
        "tt_sign": best_sign,
        "K_med": k_med,
        "frame_count": len(centers),
    }


def _nominal_camera_center(
    tt_deg: float,
    arm_deg: float,
    *,
    r_orbit_mm: float = NOMINAL_ORBIT_RADIUS_MM,
    az0_deg: float = 0.0,
    tt_sign: float = 1.0,
) -> np.ndarray:
    az_rad = math.radians(az0_deg + tt_sign * float(tt_deg))
    el_rad = math.radians(float(arm_deg))
    horiz = float(r_orbit_mm) * math.cos(el_rad)
    return np.array(
        [
            horiz * math.cos(az_rad),
            horiz * math.sin(az_rad),
            float(r_orbit_mm) * math.sin(el_rad),
        ],
        dtype=np.float64,
    )


def _look_at_mat_to_cam(cam_pos_mm: np.ndarray, look_target_mm: Optional[np.ndarray] = None) -> np.ndarray:
    """Build OpenCV 4x4 `T_mat_to_cam` (+Z forward, +X right, +Y down) looking at `look_target_mm`."""
    target = np.zeros(3, dtype=np.float64) if look_target_mm is None else np.asarray(look_target_mm, dtype=np.float64)
    fwd = target - cam_pos_mm
    fn = float(np.linalg.norm(fwd))
    if fn < 1e-9:
        fwd = np.array([0.0, 0.0, -1.0], dtype=np.float64)
    else:
        fwd = fwd / fn
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if abs(float(np.dot(fwd, world_up))) > 0.99:
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    right = np.cross(fwd, world_up)
    right /= max(float(np.linalg.norm(right)), 1e-12)
    down = np.cross(fwd, right)
    down /= max(float(np.linalg.norm(down)), 1e-12)
    R_m2c = np.vstack([right, down, fwd])
    t_m2c = -(R_m2c @ cam_pos_mm)
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = R_m2c
    T[:3, 3] = t_m2c
    return T


def _estimate_base_intrinsics_1x(
    rig_calibration: Optional[Dict[str, Any]],
    orbit_model: Optional[Dict[str, Any]],
) -> Tuple[float, int, int]:
    """Return `(f_1x_px, w_px, h_px)` at 1.0x zoom for `expected_mm_per_px` & zoom framing."""
    if isinstance(rig_calibration, dict):
        si = rig_calibration.get("solved_intrinsics")
        if isinstance(si, dict) and si.get("K") is not None:
            try:
                K = np.asarray(si["K"], dtype=np.float64).reshape(3, 3)
                sz = si.get("image_size")
                w = int(sz[0]) if isinstance(sz, (list, tuple)) and len(sz) == 2 else int(round(2.0 * float(K[0, 2])))
                h = int(sz[1]) if isinstance(sz, (list, tuple)) and len(sz) == 2 else int(round(2.0 * float(K[1, 2])))
                fx = float(K[0, 0])
                fp = rig_calibration.get("device_fingerprint")
                cal_zoom = float(fp.get("zoom_factor") or 1.0) if isinstance(fp, dict) else 1.0
                if not math.isfinite(cal_zoom) or cal_zoom <= 0.0:
                    cal_zoom = 1.0
                if math.isfinite(fx) and fx > 0.0 and w > 0 and h > 0:
                    return fx / cal_zoom, w, h
            except (TypeError, ValueError, IndexError):
                pass

    if isinstance(orbit_model, dict) and orbit_model.get("K_med") is not None:
        K = orbit_model["K_med"]
        fx = float(K[0, 0])
        w = max(1, int(round(2.0 * float(K[0, 2]))))
        h = max(1, int(round(2.0 * float(K[1, 2]))))
        if math.isfinite(fx) and fx > 0.0:
            return fx, w, h

    diag = math.hypot(NOMINAL_SENSOR_W_PX, NOMINAL_SENSOR_H_PX)
    f_1x = (NOMINAL_FOCAL_35MM / 43.2666) * diag
    return f_1x, NOMINAL_SENSOR_W_PX, NOMINAL_SENSOR_H_PX


def _make_pose_evaluator(
    rig_calibration: Optional[Dict[str, Any]],
    session_frames: Optional[Sequence[Dict[str, Any]]],
) -> Tuple[Any, Optional[str], Optional[Dict[str, Any]]]:
    """Return `(eval_pose(tt_deg, arm_deg) -> (cam_pos, T_mat_to_cam), fallback_note, orbit_model)`."""
    if _is_valid_rig_calibration(rig_calibration):
        cal = rig_calibration  # type: ignore[assignment]

        def _eval_cal(tt_deg: float, arm_deg: float) -> Tuple[np.ndarray, Optional[np.ndarray]]:
            pred = predict_camera_pose(cal, tt_deg, arm_deg)
            c = np.asarray(pred["camera_center_mm"], dtype=np.float64).reshape(3)
            T_raw = pred.get("T_mat_to_cam")
            T = np.asarray(T_raw, dtype=np.float64).reshape(4, 4) if T_raw is not None else None
            return c, T

        return _eval_cal, None, None

    orbit = _fit_orbit_model_from_frames(session_frames)
    if orbit is not None:
        r_orb = float(orbit["r_orbit_mm"])
        az0 = float(orbit["az0_deg"])
        sign = float(orbit["tt_sign"])

        def _eval_orbit(tt_deg: float, arm_deg: float) -> Tuple[np.ndarray, Optional[np.ndarray]]:
            return _nominal_camera_center(tt_deg, arm_deg, r_orbit_mm=r_orb, az0_deg=az0, tt_sign=sign), None

        note = f"No valid rig_calibration; using session_frames orbit model (r_orbit={r_orb:.1f} mm)."
        return _eval_orbit, note, orbit

    def _eval_nom(tt_deg: float, arm_deg: float) -> Tuple[np.ndarray, Optional[np.ndarray]]:
        return _nominal_camera_center(tt_deg, arm_deg, r_orbit_mm=NOMINAL_ORBIT_RADIUS_MM), None

    note = (
        f"No valid rig_calibration or session_frames poses; "
        f"using nominal orbit (r_orbit={NOMINAL_ORBIT_RADIUS_MM:.1f} mm)."
    )
    return _eval_nom, note, None


# ---------------------------------------------------------------------------
# 1. Solve Aim Pose for Feature
# ---------------------------------------------------------------------------


def solve_aim_pose_for_feature(
    target_xyz_mm: Sequence[float] | np.ndarray,
    normal_xyz: Optional[Sequence[float] | np.ndarray] = None,
    *,
    rig_calibration: Optional[Dict[str, Any]] = None,
    session_frames: Optional[Sequence[Dict[str, Any]]] = None,
    arm_bounds_deg: Tuple[float, float] = DEFAULT_ARM_BOUNDS_DEG,
    prefer_zoom: Optional[float] = None,
    feature_span_mm: Optional[float] = None,
    canonical_to_mat_4x4: Optional[Sequence[Sequence[float]] | np.ndarray] = None,
) -> Dict[str, Any]:
    """Solve optimal `(turntable_deg, arm_deg, zoom_factor)` to inspect a 3D feature."""
    target = _validate_vec3(target_xyz_mm, "target_xyz_mm")
    arm_lo, arm_hi = _validate_arm_bounds(arm_bounds_deg)

    normal: Optional[np.ndarray] = None
    if normal_xyz is not None:
        n_raw = _validate_vec3(normal_xyz, "normal_xyz")
        n_len = float(np.linalg.norm(n_raw))
        if n_len > 1e-9:
            normal = n_raw / n_len

    if canonical_to_mat_4x4 is not None:
        M = _validate_mat4x4(canonical_to_mat_4x4, "canonical_to_mat_4x4")
        R_lin = M[:3, :3]
        target = R_lin @ target + M[:3, 3]
        if normal is not None:
            try:
                n_xf = np.linalg.inv(R_lin).T @ normal
            except np.linalg.LinAlgError:
                n_xf = R_lin @ normal
            n_len = float(np.linalg.norm(n_xf))
            if n_len > 1e-9:
                normal = n_xf / n_len

    # Desired view direction from target toward camera
    if normal is not None:
        desired_dir = normal
    else:
        radial_xy = np.array([target[0], target[1], 0.0], dtype=np.float64)
        r_xy = float(np.linalg.norm(radial_xy))
        if r_xy > 1e-3:
            desired_dir = radial_xy / r_xy
        else:
            desired_dir = np.array([0.0, 0.0, 1.0], dtype=np.float64)

    eval_pose, fallback_note, orbit_model = _make_pose_evaluator(rig_calibration, session_frames)

    def _score_pose(tt_deg: float, arm_deg: float) -> Tuple[float, float, float, bool, np.ndarray, Optional[np.ndarray]]:
        arm_c = max(arm_lo, min(arm_hi, float(arm_deg)))
        tt_c = float(tt_deg) % 360.0
        cam_pos, T_m2c = eval_pose(tt_c, arm_c)
        vec = cam_pos - target
        dist = float(np.linalg.norm(vec))
        if dist < 1e-6 or not math.isfinite(dist):
            return 180.0, 180.0, 0.0, False, cam_pos, T_m2c
        v_unit = vec / dist
        cos_inc = max(-1.0, min(1.0, float(np.dot(v_unit, desired_dir))))
        inc_deg = math.degrees(math.acos(cos_inc))

        in_front = True
        if T_m2c is not None:
            p_cam = T_m2c[:3, :3] @ target + T_m2c[:3, 3]
            in_front = bool(float(p_cam[2]) > 10.0)

        reachable = bool(float(cam_pos[2]) > 5.0 and dist > 20.0 and inc_deg <= 75.0 and in_front)
        # Small penalty if behind camera so front-facing pose is always preferred
        cost = inc_deg + (0.0 if in_front else 180.0)
        return cost, inc_deg, dist, reachable, cam_pos, T_m2c

    # Stage 1: Coarse global search over full 360 deg turntable & clamped arm range
    tt_grid = np.linspace(0.0, 355.0, 72)
    arm_grid = np.linspace(arm_lo, arm_hi, 11) if arm_hi > arm_lo else np.array([arm_lo], dtype=np.float64)

    best_cost = float("inf")
    best_tt = 0.0
    best_arm = arm_lo
    for tt_v in tt_grid:
        for arm_v in arm_grid:
            cost, _, _, _, _, _ = _score_pose(float(tt_v), float(arm_v))
            if cost < best_cost:
                best_cost = cost
                best_tt = float(tt_v)
                best_arm = float(arm_v)

    # Stage 2 & 3: Deterministic multi-scale local refinement strictly inside arm_bounds_deg
    for half_span, step in ((5.0, 0.5), (0.5, 0.05)):
        n_steps = max(3, int(round((2.0 * half_span) / step)) + 1)
        tt_local = best_tt + np.linspace(-half_span, half_span, n_steps)
        if arm_hi > arm_lo:
            a_min = max(arm_lo, best_arm - half_span)
            a_max = min(arm_hi, best_arm + half_span)
            n_a = max(3, int(round((a_max - a_min) / step)) + 1)
            arm_local = np.linspace(a_min, a_max, n_a)
        else:
            arm_local = np.array([arm_lo], dtype=np.float64)

        for tt_v in tt_local:
            for arm_v in arm_local:
                cost, _, _, _, _, _ = _score_pose(float(tt_v), float(arm_v))
                if cost < best_cost:
                    best_cost = cost
                    best_tt = float(tt_v) % 360.0
                    best_arm = max(arm_lo, min(arm_hi, float(arm_v)))

    _, inc_deg, dist_mm, reachable, _, _ = _score_pose(best_tt, best_arm)

    # Select discrete zoom stop & compute expected mm/px
    f_1x_px, w_px, h_px = _estimate_base_intrinsics_1x(rig_calibration, orbit_model)
    if prefer_zoom is not None:
        zoom_factor = _snap_zoom(prefer_zoom)
    elif feature_span_mm is not None:
        span = float(feature_span_mm)
        if not math.isfinite(span) or span <= 0.0:
            raise ValueError(f"feature_span_mm must be finite and > 0, got {feature_span_mm!r}")
        min_dim_px = float(min(w_px, h_px))
        # Target ~45% frame fill with hard <=55% cap so feature never gets clipped
        max_fill = 0.55
        safe_stops = [
            z for z in VALID_ZOOM_STOPS if span <= max_fill * (dist_mm * min_dim_px / max(f_1x_px * z, 1e-6))
        ]
        if safe_stops:
            zoom_factor = float(max(safe_stops))
        else:
            zoom_factor = float(VALID_ZOOM_STOPS[0])
    else:
        zoom_factor = 1.0

    f_eff_px = max(f_1x_px * zoom_factor, 1e-6)
    expected_mm_per_px = dist_mm / f_eff_px

    is_downward = bool(normal is not None and float(normal[2]) < -0.05)
    torch_recommended = bool(best_arm < 45.0 or is_downward)

    return {
        "turntable_deg": round(float(best_tt % 360.0), 3),
        "arm_deg": round(float(max(arm_lo, min(arm_hi, best_arm))), 3),
        "zoom_factor": float(zoom_factor),
        "torch_recommended": torch_recommended,
        "incidence_deg": round(float(inc_deg), 3),
        "expected_mm_per_px": round(float(expected_mm_per_px), 5),
        "reachable": bool(reachable),
        "fallback_note": fallback_note,
    }


def solve_rig_pose_for_view(
    view_dir_stl: Sequence[float] | np.ndarray,
    *,
    target_xyz_mm: Optional[Sequence[float] | np.ndarray] = None,
    cad_to_mat_4x4: Optional[Sequence[Sequence[float]] | np.ndarray] = None,
    rig_calibration: Optional[Dict[str, Any]] = None,
    session_frames: Optional[Sequence[Dict[str, Any]]] = None,
    arm_bounds_deg: Tuple[float, float] = DEFAULT_ARM_BOUNDS_DEG,
    current_turntable_deg: Optional[float] = None,
) -> Dict[str, Any]:
    """Solve `(turntable_deg, unwrapped_turntable_deg, arm_deg)` matching a 3D viewport camera angle."""
    d_raw = _validate_vec3(view_dir_stl, "view_dir_stl")
    d_norm = float(np.linalg.norm(d_raw))
    if d_norm <= 1e-6 or not math.isfinite(d_norm):
        raise ValueError("view_dir_stl must be a non-zero finite 3-element vector")
    d_unit = d_raw / d_norm

    target = (
        np.zeros(3, dtype=np.float64)
        if target_xyz_mm is None
        else _validate_vec3(target_xyz_mm, "target_xyz_mm")
    )
    arm_lo, arm_hi = _validate_arm_bounds(arm_bounds_deg)

    if cad_to_mat_4x4 is not None:
        M = _validate_mat4x4(cad_to_mat_4x4, "cad_to_mat_4x4")
        R_lin = M[:3, :3]
        target_mat = R_lin @ target + M[:3, 3]
        try:
            dir_raw = np.linalg.inv(R_lin).T @ d_unit
        except np.linalg.LinAlgError:
            dir_raw = R_lin @ d_unit
        dir_norm = float(np.linalg.norm(dir_raw))
        if dir_norm <= 1e-6 or not math.isfinite(dir_norm):
            raise ValueError("Transformed view direction is degenerate")
        dir_mat = dir_raw / dir_norm
    else:
        target_mat = target
        dir_mat = d_unit

    requested_elevation_deg = math.degrees(math.asin(max(-1.0, min(1.0, float(dir_mat[2])))))
    requested_azimuth_deg = math.degrees(math.atan2(float(dir_mat[1]), float(dir_mat[0]))) % 360.0
    arm_clamped_low = requested_elevation_deg < (arm_lo - 0.5)
    arm_clamped_high = requested_elevation_deg > (arm_hi + 0.5)
    arm_clamped = arm_clamped_low or arm_clamped_high
    arm_clamped_reason = (
        "below_min" if arm_clamped_low else ("above_max" if arm_clamped_high else None)
    )

    solved = solve_aim_pose_for_feature(
        target_xyz_mm=target_mat,
        normal_xyz=dir_mat,
        rig_calibration=rig_calibration,
        session_frames=session_frames,
        arm_bounds_deg=(arm_lo, arm_hi),
    )

    if _is_valid_rig_calibration(rig_calibration):
        pose_source = "rig_calibration"
    elif _fit_orbit_model_from_frames(session_frames) is not None:
        pose_source = "session_frames"
    else:
        pose_source = "nominal_orbit"

    tgt_tt = float(solved["turntable_deg"])
    if (
        current_turntable_deg is not None
        and not isinstance(current_turntable_deg, bool)
        and math.isfinite(float(current_turntable_deg))
    ):
        cur = float(current_turntable_deg)
        delta = ((tgt_tt - cur + 180.0) % 360.0) - 180.0
        if abs(delta + 180.0) < 1e-9:
            delta = 180.0
        unwrapped_tt = round(cur + delta, 3)
    else:
        unwrapped_tt = round(tgt_tt, 3)

    return {
        "turntable_deg": round(tgt_tt, 3),
        "unwrapped_turntable_deg": unwrapped_tt,
        "arm_deg": round(float(solved["arm_deg"]), 3),
        "requested_elevation_deg": round(float(requested_elevation_deg), 2),
        "requested_azimuth_deg": round(float(requested_azimuth_deg), 2),
        "arm_bounds_deg": [round(float(arm_lo), 2), round(float(arm_hi), 2)],
        "arm_clamped": bool(arm_clamped),
        "arm_clamped_reason": arm_clamped_reason,
        "incidence_deg": round(float(solved["incidence_deg"]), 3),
        "reachable": bool(solved["reachable"]),
        "pose_source": pose_source,
        "fallback_note": solved.get("fallback_note"),
    }


# ---------------------------------------------------------------------------
# 2. Next-Best-View (NBV) Mesh Coverage Planner
# ---------------------------------------------------------------------------


def _sample_mesh_surface_deterministic(
    mesh: trimesh.Trimesh,
    max_samples: int = 2500,
    seed: int = 42,
) -> Tuple[np.ndarray, np.ndarray]:
    """Deterministic area-weighted surface point and unit-normal sampler."""
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total_area = float(np.sum(areas))
    if total_area <= 1e-12 or len(mesh.faces) == 0:
        raise ValueError("Mesh has zero surface area")

    n_samples = max(200, min(int(max_samples), 6000))
    rng = np.random.default_rng(seed)

    cdf = np.cumsum(areas) / total_area
    cdf[-1] = 1.0
    face_idx = np.searchsorted(cdf, rng.random(n_samples), side="right")
    face_idx = np.clip(face_idx, 0, len(mesh.faces) - 1)

    tris = np.asarray(mesh.triangles[face_idx], dtype=np.float64)  # (N, 3, 3)
    u = rng.random(n_samples)
    v = rng.random(n_samples)
    flip = (u + v) > 1.0
    u[flip] = 1.0 - u[flip]
    v[flip] = 1.0 - v[flip]
    w = 1.0 - u - v

    pts = (
        w[:, None] * tris[:, 0, :]
        + u[:, None] * tris[:, 1, :]
        + v[:, None] * tris[:, 2, :]
    )
    normals = np.asarray(mesh.face_normals[face_idx], dtype=np.float64)
    n_len = np.linalg.norm(normals, axis=1, keepdims=True)
    valid = n_len[:, 0] > 1e-9
    pts = pts[valid]
    normals = normals[valid] / n_len[valid]
    if len(pts) == 0:
        raise ValueError("Mesh contains no valid non-degenerate faces")
    return pts, normals


def _moller_trumbore_occluded(
    origins: np.ndarray,
    dirs: np.ndarray,
    max_dists: np.ndarray,
    tri_v0: np.ndarray,
    tri_e1: np.ndarray,
    tri_e2: np.ndarray,
    chunk_size: int = 1024,
) -> np.ndarray:
    """Pure-NumPy vectorized segment-triangle occlusion test (0 < t < max_dist)."""
    n_rays = len(origins)
    occluded = np.zeros(n_rays, dtype=bool)
    if n_rays == 0 or len(tri_v0) == 0:
        return occluded

    o32 = np.ascontiguousarray(origins, dtype=np.float32)
    d32 = np.ascontiguousarray(dirs, dtype=np.float32)
    md32 = np.ascontiguousarray(max_dists, dtype=np.float32)
    v0_32 = np.ascontiguousarray(tri_v0, dtype=np.float32)
    e1_32 = np.ascontiguousarray(tri_e1, dtype=np.float32)
    e2_32 = np.ascontiguousarray(tri_e2, dtype=np.float32)

    eps = np.float32(1e-6)
    t_min = np.float32(1e-3)
    for start in range(0, n_rays, chunk_size):
        end = min(n_rays, start + chunk_size)
        o = o32[start:end, None, :]  # (B, 1, 3)
        d = d32[start:end, None, :]  # (B, 1, 3)
        md = md32[start:end, None]  # (B, 1)

        h = np.cross(d, e2_32[None, :, :])
        a = np.sum(e1_32[None, :, :] * h, axis=2)
        valid = np.abs(a) > eps
        inv_a = np.where(valid, np.float32(1.0) / np.where(valid, a, np.float32(1.0)), np.float32(0.0))

        s = o - v0_32[None, :, :]
        u = inv_a * np.sum(s * h, axis=2)
        valid &= (u >= 0.0) & (u <= 1.0)

        q = np.cross(s, e1_32[None, :, :])
        v = inv_a * np.sum(d * q, axis=2)
        valid &= (v >= 0.0) & ((u + v) <= 1.0)

        t = inv_a * np.sum(e2_32[None, :, :] * q, axis=2)
        valid &= (t > t_min) & (t < md)

        occluded[start:end] = np.any(valid, axis=1)
    return occluded


def _has_accelerated_ray_engine(mesh: trimesh.Trimesh) -> bool:
    """Return True when trimesh has an rtree or pyembree/embreex ray engine ready."""
    try:
        ray = mesh.ray
        cls_name = type(ray).__name__.lower()
        if "embree" in cls_name:
            return True
        if hasattr(ray, "_cache"):
            # `trimesh.ray.ray_triangle` uses `rtree` when importable
            import rtree  # noqa: F401

            return True
    except Exception:
        return False
    return False


def _build_occlusion_proxy_mesh(mesh: trimesh.Trimesh, max_faces: int) -> trimesh.Trimesh:
    """Return a reduced-face proxy mesh for fast CPU ray occlusion when mesh is dense."""
    if len(mesh.faces) <= max_faces:
        return mesh
    try:
        import fast_simplification

        ratio = max(0.02, min(0.95, 1.0 - (float(max_faces) / float(len(mesh.faces)))))
        verts, faces = fast_simplification.simplify(
            np.asarray(mesh.vertices, dtype=np.float32),
            np.asarray(mesh.faces, dtype=np.int32),
            target_reduction=ratio,
        )
        if len(faces) >= 4:
            return trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    except Exception:
        pass
    # Deterministic uniform face stride fallback if fast_simplification is absent
    idx = np.linspace(0, len(mesh.faces) - 1, max_faces, dtype=np.int64)
    return trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces[idx], process=False)


def _compute_visibility_matrix(
    mesh: trimesh.Trimesh,
    sample_pts: np.ndarray,
    sample_normals: np.ndarray,
    cam_centers: Sequence[np.ndarray],
) -> np.ndarray:
    """Compute boolean visibility matrix `(M_cams, N_samples)` with mesh + z=0 platter occlusion."""
    n_cams = len(cam_centers)
    n_pts = len(sample_pts)
    vis = np.zeros((n_cams, n_pts), dtype=bool)
    if n_cams == 0 or n_pts == 0:
        return vis

    mesh_center = np.asarray(mesh.centroid, dtype=np.float64)
    mesh_diag = float(np.linalg.norm(mesh.extents))
    mesh_radius = float(np.max(np.linalg.norm(mesh.vertices - mesh_center, axis=1)))
    eps = max(1e-3, min(0.25, 1e-3 * mesh_diag))

    # Pre-filter rays across all cameras (cos(incidence) >= 0.25 and above opaque z=0 platter)
    ray_origins_list: List[np.ndarray] = []
    ray_dirs_list: List[np.ndarray] = []
    ray_dists_list: List[np.ndarray] = []
    ray_cam_idx: List[np.ndarray] = []
    ray_pt_idx: List[np.ndarray] = []
    all_cams_outside = True

    above_platter = sample_pts[:, 2] >= -1e-3
    for ci, c_raw in enumerate(cam_centers):
        c = np.asarray(c_raw, dtype=np.float64).reshape(3)
        if not np.all(np.isfinite(c)) or float(c[2]) <= 0.0:
            continue
        if float(np.linalg.norm(c - mesh_center)) <= mesh_radius + 1.0:
            all_cams_outside = False
        diff = c[None, :] - sample_pts  # (N, 3)
        dists = np.linalg.norm(diff, axis=1)
        valid_d = dists > max(2.0 * eps, 1e-3)
        dirs = np.zeros_like(diff)
        dirs[valid_d] = diff[valid_d] / dists[valid_d, None]
        cos_inc = np.sum(dirs * sample_normals, axis=1)
        cand = above_platter & valid_d & (cos_inc >= MIN_VISIBILITY_COS)
        idx = np.flatnonzero(cand)
        if len(idx) == 0:
            continue
        ray_origins_list.append(sample_pts[idx] + eps * sample_normals[idx])
        ray_dirs_list.append(dirs[idx])
        ray_dists_list.append(dists[idx] - 2.0 * eps)
        ray_cam_idx.append(np.full(len(idx), ci, dtype=np.int32))
        ray_pt_idx.append(idx.astype(np.int32))

    if not ray_origins_list:
        return vis

    origins = np.vstack(ray_origins_list)
    dirs = np.vstack(ray_dirs_list)
    max_dists = np.concatenate(ray_dists_list)
    cam_ids = np.concatenate(ray_cam_idx)
    pt_ids = np.concatenate(ray_pt_idx)

    # Choose the fastest exact raycast backend available on CPU
    if len(mesh.faces) <= 400:
        tris = np.asarray(mesh.triangles, dtype=np.float64)
        v0 = tris[:, 0, :]
        e1 = tris[:, 1, :] - v0
        e2 = tris[:, 2, :] - v0
        occluded = _moller_trumbore_occluded(origins, dirs, max_dists, v0, e1, e2)
    elif _has_accelerated_ray_engine(mesh) and all_cams_outside:
        proxy = _build_occlusion_proxy_mesh(mesh, max_faces=4500)
        try:
            occluded = np.asarray(proxy.ray.intersects_any(origins, dirs), dtype=bool)
        except Exception:
            small = _build_occlusion_proxy_mesh(mesh, max_faces=240)
            tris = np.asarray(small.triangles, dtype=np.float64)
            v0 = tris[:, 0, :]
            occluded = _moller_trumbore_occluded(
                origins, dirs, max_dists, v0, tris[:, 1, :] - v0, tris[:, 2, :] - v0
            )
    else:
        small = _build_occlusion_proxy_mesh(mesh, max_faces=240)
        tris = np.asarray(small.triangles, dtype=np.float64)
        v0 = tris[:, 0, :]
        occluded = _moller_trumbore_occluded(
            origins, dirs, max_dists, v0, tris[:, 1, :] - v0, tris[:, 2, :] - v0
        )

    unoccluded = ~occluded
    vis[cam_ids[unoccluded], pt_ids[unoccluded]] = True
    return vis


def _circular_angle_diff_deg(a_deg: float, b_deg: float) -> float:
    d = abs((float(a_deg) - float(b_deg)) % 360.0)
    return min(d, 360.0 - d)


def _order_views_minimal_motion(views: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Order selected NBV views for minimal circular turntable sweep starting near 0 deg."""
    if len(views) <= 1:
        return list(views)

    def _path_cost(ordered: Sequence[Dict[str, Any]]) -> float:
        cost = _circular_angle_diff_deg(0.0, float(ordered[0]["turntable_deg"]))
        for prev, curr in zip(ordered, ordered[1:], strict=False):
            cost += _circular_angle_diff_deg(float(prev["turntable_deg"]), float(curr["turntable_deg"]))
            cost += 0.05 * abs(float(curr["arm_deg"]) - float(prev["arm_deg"]))
        return cost

    # Candidate 1: Greedy nearest-neighbor in circular tt_deg starting from 0 deg
    remaining = list(views)
    nn_order: List[Dict[str, Any]] = []
    cur_tt = 0.0
    cur_arm = float(remaining[0]["arm_deg"])
    while remaining:
        best_i = min(
            range(len(remaining)),
            key=lambda i: (
                _circular_angle_diff_deg(cur_tt, float(remaining[i]["turntable_deg"]))
                + 0.05 * abs(float(remaining[i]["arm_deg"]) - cur_arm),
                float(remaining[i]["turntable_deg"]),
                float(remaining[i]["arm_deg"]),
            ),
        )
        chosen = remaining.pop(best_i)
        nn_order.append(chosen)
        cur_tt = float(chosen["turntable_deg"])
        cur_arm = float(chosen["arm_deg"])

    candidates: List[List[Dict[str, Any]]] = [nn_order]

    # Candidate 2 & 3: Circular sweep avoiding the largest turntable gap (CW and CCW)
    sorted_asc = sorted(views, key=lambda v: (float(v["turntable_deg"]) % 360.0, float(v["arm_deg"])))
    n = len(sorted_asc)
    max_gap = -1.0
    split_after = n - 1
    for i in range(n):
        a = float(sorted_asc[i]["turntable_deg"]) % 360.0
        b = float(sorted_asc[(i + 1) % n]["turntable_deg"]) % 360.0
        gap = (b - a) % 360.0
        if gap > max_gap:
            max_gap = gap
            split_after = i
    cw = sorted_asc[(split_after + 1) % n :] + sorted_asc[: (split_after + 1) % n]
    ccw = list(reversed(cw))
    candidates.extend([cw, ccw])

    # Candidate 4: Pure ascending from 0 deg
    candidates.append(sorted_asc)

    return min(candidates, key=_path_cost)


def plan_nbv_mesh_views(
    mesh_path: str | Path,
    session_frames: Optional[Sequence[Dict[str, Any]]],
    *,
    rig_calibration: Optional[Dict[str, Any]] = None,
    max_views: int = 12,
    arm_bounds_deg: Tuple[float, float] = DEFAULT_ARM_BOUNDS_DEG,
    min_views_threshold: int = 2,
    prefer_closeup_zoom: float = 1.5,
    enable_torch_below_deg: float = 45.0,
) -> Dict[str, Any]:
    """Plan minimal-motion next-best-views to cover occluded/under-observed mesh regions."""
    mesh, _resolved_path = _load_trimesh_safe(mesh_path, label="mesh_path")
    arm_lo, arm_hi = _validate_arm_bounds(arm_bounds_deg)
    max_v = max(1, min(MAX_NBV_VIEWS, int(max_views)))
    min_thr = max(1, int(min_views_threshold))
    zf_closeup = float(prefer_closeup_zoom)
    if not math.isfinite(zf_closeup) or zf_closeup <= 0.0:
        raise ValueError(f"prefer_closeup_zoom must be finite and > 0, got {prefer_closeup_zoom!r}")
    closeup_zoom = round(max(ZOOM_MIN, min(ZOOM_MAX, zf_closeup)), 2)
    torch_below = float(enable_torch_below_deg)

    sample_pts, sample_normals = _sample_mesh_surface_deterministic(mesh, max_samples=2500, seed=42)
    n_samples = len(sample_pts)
    mesh_diag = max(1e-3, float(np.linalg.norm(mesh.extents)))

    eval_pose, _, _ = _make_pose_evaluator(rig_calibration, session_frames)

    # Extract existing camera centers from session_frames
    existing_cams: List[np.ndarray] = []
    if session_frames:
        for frame in session_frames:
            cam_c, rig_angles, _ = _extract_frame_pose_info(frame)
            if cam_c is not None:
                existing_cams.append(cam_c)
            elif rig_angles is not None:
                pred_c, _ = eval_pose(rig_angles[0], rig_angles[1])
                existing_cams.append(pred_c)

    if existing_cams:
        exist_vis = _compute_visibility_matrix(mesh, sample_pts, sample_normals, existing_cams)
        obs_count = np.sum(exist_vis, axis=0, dtype=np.int32)
    else:
        obs_count = np.zeros(n_samples, dtype=np.int32)

    visible_frac = float(np.mean(obs_count >= min_thr))
    occluded_frac = 1.0 - visible_frac

    # Build candidate grid: 12 azimuths x 4 elevations spanning arm_bounds_deg
    az_grid = [float(a) for a in np.linspace(0.0, 330.0, 12)]
    el_grid = (
        [round(float(e), 3) for e in np.linspace(arm_lo, arm_hi, 4)]
        if arm_hi > arm_lo
        else [round(float(arm_lo), 3)]
    )

    cand_meta: List[Tuple[float, float]] = []
    cand_cams: List[np.ndarray] = []
    for arm_deg in el_grid:
        for tt_deg in az_grid:
            c_pos, _ = eval_pose(tt_deg, arm_deg)
            cand_meta.append((tt_deg, arm_deg))
            cand_cams.append(c_pos)

    cand_vis = _compute_visibility_matrix(mesh, sample_pts, sample_normals, cand_cams)

    # Greedy NBV selection maximizing newly covered under-observed samples
    sim_obs = obs_count.copy()
    used_idx: set[int] = set()
    selected: List[Dict[str, Any]] = []

    for _ in range(max_v):
        under_mask = sim_obs < min_thr
        if not np.any(under_mask):
            break

        best_k = -1
        best_gain = 0
        best_unseen = -1
        unseen_mask = sim_obs == 0

        for k in range(len(cand_meta)):
            if k in used_idx:
                continue
            vis_k = cand_vis[k]
            gain = int(np.count_nonzero(vis_k & under_mask))
            if gain <= 0:
                continue
            unseen_gain = int(np.count_nonzero(vis_k & unseen_mask))
            if gain > best_gain or (gain == best_gain and unseen_gain > best_unseen):
                best_gain = gain
                best_unseen = unseen_gain
                best_k = k

        if best_k < 0 or best_gain <= 0:
            break

        used_idx.add(best_k)
        tt_deg, arm_deg = cand_meta[best_k]
        gained_mask = cand_vis[best_k] & under_mask
        gained_pts = sample_pts[gained_mask]
        target_xyz = [round(float(v), 2) for v in np.mean(gained_pts, axis=0).tolist()]

        patch_span = float(np.linalg.norm(gained_pts.max(axis=0) - gained_pts.min(axis=0)))
        gain_frac = float(best_gain) / float(n_samples)
        is_targeted_pocket = bool(gain_frac < 0.25 or patch_span < 0.55 * mesh_diag)
        zoom_factor = closeup_zoom if is_targeted_pocket else 1.0

        gain_pct = round(100.0 * gain_frac, 2)
        if arm_deg < 30.0:
            reason = f"Low-angle view ({arm_deg:.0f} deg) covering shadowed lower walls (+{gain_pct:.1f}% surface)"
        elif arm_deg >= 50.0:
            reason = f"High-elevation view ({arm_deg:.0f} deg) covering top/interior pocket (+{gain_pct:.1f}% surface)"
        else:
            reason = f"Mid-elevation fill view ({arm_deg:.0f} deg) for under-observed side surfaces (+{gain_pct:.1f}% surface)"

        selected.append(
            {
                "turntable_deg": round(float(tt_deg % 360.0), 3),
                "arm_deg": round(float(max(arm_lo, min(arm_hi, arm_deg))), 3),
                "zoom_factor": float(zoom_factor),
                "torch": bool(arm_deg < torch_below),
                "led_mask": 0,
                "focus_mode": "auto",
                "reason": reason,
                "target_xyz_mm": target_xyz,
                "expected_gain_pct": gain_pct,
            }
        )

        sim_obs[cand_vis[best_k]] += 1

    ordered_views = _order_views_minimal_motion(selected)

    return {
        "ok": True,
        "mesh_path": str(mesh_path),
        "total_samples": int(n_samples),
        "visible_frac": round(visible_frac, 4),
        "occluded_frac": round(occluded_frac, 4),
        "views": ordered_views,
    }


# ---------------------------------------------------------------------------
# 3. CAD Wireframe Projection onto Captured Photo
# ---------------------------------------------------------------------------


def _resolve_projection_intrinsics(
    *,
    K: Optional[Sequence[Sequence[float]] | np.ndarray],
    dist_coeffs: Optional[Sequence[float] | np.ndarray],
    rig_calibration: Optional[Dict[str, Any]],
    img_w: int,
    img_h: int,
    exif_info: Dict[str, Any],
    zoom_factor: float,
) -> Tuple[np.ndarray, np.ndarray]:
    """Resolve `(K_eff, dist_vec)` scaled for `(img_w, img_h)` and `zoom_factor`."""
    zf = float(zoom_factor)
    if not math.isfinite(zf) or zf <= 0.0:
        raise ValueError(f"zoom_factor must be finite and > 0, got {zoom_factor!r}")

    dist_arr: Optional[np.ndarray] = None
    if dist_coeffs is not None:
        d = np.asarray(dist_coeffs, dtype=np.float64).reshape(-1)
        if not np.all(np.isfinite(d)) or d.size not in (4, 5, 8, 12, 14):
            raise ValueError("dist_coeffs must be finite with 4, 5, 8, 12, or 14 elements")
        dist_arr = d.reshape(-1, 1)

    if K is not None:
        K_eff = np.asarray(K, dtype=np.float64)
        if K_eff.shape != (3, 3) or not np.all(np.isfinite(K_eff)):
            raise ValueError("K must be a finite (3, 3) intrinsic matrix")
        if float(K_eff[0, 0]) <= 0.0 or float(K_eff[1, 1]) <= 0.0:
            raise ValueError("K focal lengths must be > 0")
        K_eff = K_eff.copy()
        if abs(zf - 1.0) > 1e-9:
            K_eff[0, 0] *= zf
            K_eff[1, 1] *= zf
        return K_eff, (dist_arr if dist_arr is not None else np.zeros((5, 1), dtype=np.float64))

    if isinstance(rig_calibration, dict):
        si = rig_calibration.get("solved_intrinsics")
        if isinstance(si, dict) and si.get("K") is not None:
            K_cal = np.asarray(si["K"], dtype=np.float64)
            if K_cal.shape == (3, 3) and np.all(np.isfinite(K_cal)) and float(K_cal[0, 0]) > 0.0:
                K_eff = K_cal.copy()
                sz = si.get("image_size")
                if isinstance(sz, (list, tuple)) and len(sz) == 2:
                    w_cal, h_cal = float(sz[0]), float(sz[1])
                    if w_cal > 0.0 and h_cal > 0.0:
                        K_eff[0, :] *= float(img_w) / w_cal
                        K_eff[1, :] *= float(img_h) / h_cal
                fp = rig_calibration.get("device_fingerprint")
                cal_zoom = float(fp.get("zoom_factor") or 1.0) if isinstance(fp, dict) else 1.0
                if not math.isfinite(cal_zoom) or cal_zoom <= 0.0:
                    cal_zoom = 1.0
                zoom_ratio = zf / cal_zoom
                K_eff[0, 0] *= zoom_ratio
                K_eff[1, 1] *= zoom_ratio
                if dist_arr is None and si.get("dist_coeffs") is not None:
                    d_si = np.asarray(si["dist_coeffs"], dtype=np.float64).reshape(-1)
                    if np.all(np.isfinite(d_si)) and d_si.size in (4, 5, 8, 12, 14):
                        dist_arr = d_si.reshape(-1, 1)
                return K_eff, (dist_arr if dist_arr is not None else np.zeros((5, 1), dtype=np.float64))

    K_est = estimate_camera_matrix(img_w, img_h, exif_info)
    K_est[0, 0] *= zf
    K_est[1, 1] *= zf
    return K_est, (dist_arr if dist_arr is not None else np.zeros((5, 1), dtype=np.float64))


def _clip_segment_near_plane(
    p0_cam: np.ndarray,
    p1_cam: np.ndarray,
    z_near: float = NEAR_CLIP_Z_MM,
) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Clip a 3D camera-space segment against `z_cam >= z_near`."""
    z0, z1 = float(p0_cam[2]), float(p1_cam[2])
    if z0 <= z_near and z1 <= z_near:
        return None
    if z0 > z_near and z1 > z_near:
        return p0_cam, p1_cam
    denom = z1 - z0
    if abs(denom) < 1e-12:
        return None
    t = (z_near - z0) / denom
    p_mid = p0_cam + t * (p1_cam - p0_cam)
    p_mid[2] = z_near
    if z0 <= z_near:
        return p_mid, p1_cam
    return p0_cam, p_mid


def _extract_wireframe_edges(
    mesh: trimesh.Trimesh,
    cam_pos_mat: np.ndarray,
    crease_deg: float = CREASE_DIHEDRAL_DEG,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return `(crease_edges, boundary_edges, silhouette_edges)` as `(E, 2)` vertex index arrays."""
    face_centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    face_normals = np.asarray(mesh.face_normals, dtype=np.float64)
    view_vecs = cam_pos_mat[None, :] - face_centers
    view_dot = np.sum(face_normals * view_vecs, axis=1)
    is_front = view_dot > 0.0

    adj = np.asarray(mesh.face_adjacency, dtype=np.int64)
    adj_edges = np.asarray(mesh.face_adjacency_edges, dtype=np.int64)
    adj_angles_deg = np.degrees(np.asarray(mesh.face_adjacency_angles, dtype=np.float64))

    if len(adj) > 0:
        f_a = adj[:, 0]
        f_b = adj[:, 1]
        front_a = is_front[f_a]
        front_b = is_front[f_b]
        sil_mask = front_a != front_b
        vis_adj = front_a | front_b
        crease_mask = (adj_angles_deg > float(crease_deg)) & vis_adj
        silhouette_edges = adj_edges[sil_mask]
        crease_edges = adj_edges[crease_mask]
    else:
        silhouette_edges = np.empty((0, 2), dtype=np.int64)
        crease_edges = np.empty((0, 2), dtype=np.int64)

    # Boundary edges (shared by exactly 1 face, e.g., open shells)
    if len(mesh.edges_unique) > 0:
        counts = np.bincount(mesh.edges_unique_inverse, minlength=len(mesh.edges_unique))
        boundary_edges = np.asarray(mesh.edges_unique[counts == 1], dtype=np.int64)
    else:
        boundary_edges = np.empty((0, 2), dtype=np.int64)

    return crease_edges, boundary_edges, silhouette_edges


def project_cad_wireframe_on_photo(
    cad_mesh_path: str | Path,
    photo_path: str | Path,
    out_png_path: str | Path,
    *,
    T_mat_to_cam: Optional[Sequence[Sequence[float]] | np.ndarray] = None,
    K: Optional[Sequence[Sequence[float]] | np.ndarray] = None,
    dist_coeffs: Optional[Sequence[float] | np.ndarray] = None,
    rig_calibration: Optional[Dict[str, Any]] = None,
    turntable_deg: Optional[float] = None,
    arm_deg: Optional[float] = None,
    zoom_factor: float = 1.0,
    canonical_to_mat_4x4: Optional[Sequence[Sequence[float]] | np.ndarray] = None,
) -> Dict[str, Any]:
    """Project CAD crease, boundary, and silhouette edges onto an upright photo and save PNG."""
    mesh, _ = _load_trimesh_safe(cad_mesh_path, label="cad_mesh_path")
    photo_res = _validate_input_file(photo_path, label="photo_path")
    out_res = _validate_output_file(out_png_path, label="out_png_path")

    zf = float(zoom_factor)
    if not math.isfinite(zf) or zf <= 0.0:
        raise ValueError(f"zoom_factor must be finite and > 0, got {zoom_factor!r}")

    # Resolve 4x4 T_mat_to_cam
    if T_mat_to_cam is not None:
        T_eff = _validate_mat4x4(T_mat_to_cam, "T_mat_to_cam")
    elif _is_valid_rig_calibration(rig_calibration) and turntable_deg is not None and arm_deg is not None:
        pred = predict_camera_pose(rig_calibration, float(turntable_deg), float(arm_deg))  # type: ignore[arg-type]
        if pred.get("T_mat_to_cam") is not None:
            T_eff = _validate_mat4x4(pred["T_mat_to_cam"], "predicted T_mat_to_cam")
        else:
            cam_c = np.asarray(pred["camera_center_mm"], dtype=np.float64).reshape(3)
            T_eff = _look_at_mat_to_cam(cam_c)
    else:
        raise ValueError(
            "Must provide either T_mat_to_cam or valid rig_calibration with turntable_deg and arm_deg"
        )

    if canonical_to_mat_4x4 is not None:
        M = _validate_mat4x4(canonical_to_mat_4x4, "canonical_to_mat_4x4")
        mesh = mesh.copy()
        mesh.apply_transform(M)

    rgb, exif_info = load_image_rgb_and_exif(photo_res)
    img_h, img_w = int(rgb.shape[0]), int(rgb.shape[1])

    K_eff, dist_vec = _resolve_projection_intrinsics(
        K=K,
        dist_coeffs=dist_coeffs,
        rig_calibration=rig_calibration,
        img_w=img_w,
        img_h=img_h,
        exif_info=exif_info,
        zoom_factor=zf,
    )

    R_m2c = T_eff[:3, :3]
    t_m2c = T_eff[:3, 3]
    cam_pos_mat = (-R_m2c.T @ t_m2c).reshape(3)

    crease_edges, boundary_edges, silhouette_edges = _extract_wireframe_edges(
        mesh, cam_pos_mat, crease_deg=CREASE_DIHEDRAL_DEG
    )

    verts_mat = np.asarray(mesh.vertices, dtype=np.float64)
    verts_cam = (R_m2c @ verts_mat.T).T + t_m2c[None, :]

    rvec_zero = np.zeros((3, 1), dtype=np.float64)
    tvec_zero = np.zeros((3, 1), dtype=np.float64)

    def _collect_projected_segments(edge_pairs: np.ndarray) -> List[Tuple[Tuple[int, int], Tuple[int, int], Tuple[int, int]]]:
        """Clip edges against z_cam > 1.0, project via cv2.projectPoints, and clip to image rect."""
        if len(edge_pairs) == 0:
            return []
        clipped_pts: List[np.ndarray] = []
        edge_keys: List[Tuple[int, int]] = []
        for u_raw, v_raw in edge_pairs:
            u, v = int(u_raw), int(v_raw)
            seg = _clip_segment_near_plane(verts_cam[u], verts_cam[v], z_near=NEAR_CLIP_Z_MM)
            if seg is None:
                continue
            clipped_pts.append(seg[0])
            clipped_pts.append(seg[1])
            edge_keys.append((min(u, v), max(u, v)))
        if not clipped_pts:
            return []

        pts_3d = np.vstack(clipped_pts).astype(np.float64)
        proj_2d, _ = cv2.projectPoints(pts_3d, rvec_zero, tvec_zero, K_eff, dist_vec)
        proj_2d = proj_2d.reshape(-1, 2)

        drawn: List[Tuple[Tuple[int, int], Tuple[int, int], Tuple[int, int]]] = []
        w_max = float(img_w - 1)
        h_max = float(img_h - 1)
        for i, key in enumerate(edge_keys):
            a = proj_2d[2 * i]
            b = proj_2d[2 * i + 1]
            if not (np.all(np.isfinite(a)) and np.all(np.isfinite(b))):
                continue
            # Float64 Liang-Barsky 2D viewport clip (immune to int32 overflow for steep near-plane segments)
            x0, y0 = float(a[0]), float(a[1])
            dx, dy = float(b[0]) - x0, float(b[1]) - y0
            t0, t1 = 0.0, 1.0
            clipped = True
            for p_val, q_val in (
                (-dx, x0),
                (dx, w_max - x0),
                (-dy, y0),
                (dy, h_max - y0),
            ):
                if abs(p_val) < 1e-12:
                    if q_val < 0.0:
                        clipped = False
                        break
                else:
                    r_val = q_val / p_val
                    if p_val < 0.0:
                        if r_val > t1:
                            clipped = False
                            break
                        if r_val > t0:
                            t0 = r_val
                    else:
                        if r_val < t0:
                            clipped = False
                            break
                        if r_val < t1:
                            t1 = r_val
            if not clipped:
                continue
            c0 = (int(round(x0 + t0 * dx)), int(round(y0 + t0 * dy)))
            c1 = (int(round(x0 + t1 * dx)), int(round(y0 + t1 * dy)))
            drawn.append((c0, c1, key))
        return drawn

    crease_segs = _collect_projected_segments(crease_edges)
    boundary_segs = _collect_projected_segments(boundary_edges)
    sil_segs = _collect_projected_segments(silhouette_edges)

    canvas = rgb.copy()
    base_thick = max(1, int(round(min(img_w, img_h) / 600.0)))
    cyan_rgb = (0, 235, 255)
    green_rgb = (40, 255, 110)

    drawn_keys: set[Tuple[int, int]] = set()
    for p0, p1, key in crease_segs:
        cv2.line(canvas, p0, p1, cyan_rgb, thickness=base_thick, lineType=cv2.LINE_AA)
        drawn_keys.add(key)
    for p0, p1, key in boundary_segs:
        cv2.line(canvas, p0, p1, cyan_rgb, thickness=base_thick, lineType=cv2.LINE_AA)
        drawn_keys.add(key)
    for p0, p1, key in sil_segs:
        cv2.line(canvas, p0, p1, green_rgb, thickness=base_thick + 1, lineType=cv2.LINE_AA)
        drawn_keys.add(key)

    # Atomic save via temp file -> os.replace
    tmp_path = out_res.with_name(f".{out_res.name}.tmp.{os.getpid()}.{threading.get_ident()}.png")
    _reject_symlink(tmp_path, label="temp png")
    ensure_within_dir(out_res.parent, tmp_path)
    try:
        Image.fromarray(canvas).save(str(tmp_path), format="PNG")
        os.replace(tmp_path, out_res)
    except Exception:
        if tmp_path.exists() and not tmp_path.is_symlink():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return {
        "ok": True,
        "out_png_path": str(out_png_path),
        "edges_drawn": int(len(drawn_keys)),
        "crease_edges": int(len(crease_edges)),
        "silhouette_edges": int(len(silhouette_edges)),
        "image_size": [img_w, img_h],
        "zoom_factor": float(zf),
    }


# ---------------------------------------------------------------------------
# 4. Part Stationarity Verification on Platter
# ---------------------------------------------------------------------------


def _resize_bounded(rgb: np.ndarray, max_dim: int = MAX_STATIONARY_DECODE_DIM) -> np.ndarray:
    h, w = rgb.shape[:2]
    m = max(h, w)
    if m <= max_dim:
        return rgb
    scale = float(max_dim) / float(m)
    tw = max(1, int(round(w * scale)))
    th = max(1, int(round(h * scale)))
    return cv2.resize(rgb, (tw, th), interpolation=cv2.INTER_AREA)


def _extract_foreground_silhouette(
    gray_roi: np.ndarray,
    valid_mask: Optional[np.ndarray] = None,
) -> Optional[Tuple[float, float, float]]:
    """Extract `(centroid_x, centroid_y, area_px)` of the central foreground silhouette."""
    h, w = gray_roi.shape[:2]
    if h < 16 or w < 16:
        return None

    # Estimate background intensity from ROI border ring
    border_w = max(2, min(h, w) // 16)
    border_mask = np.zeros((h, w), dtype=bool)
    border_mask[:border_w, :] = True
    border_mask[-border_w:, :] = True
    border_mask[:, :border_w] = True
    border_mask[:, -border_w:] = True
    if valid_mask is not None:
        border_mask &= valid_mask
    bg_samples = gray_roi[border_mask]
    if bg_samples.size < 16:
        bg_samples = gray_roi.reshape(-1)
    bg_val = float(np.median(bg_samples))

    diff = np.abs(gray_roi.astype(np.float32) - bg_val)
    if valid_mask is not None:
        diff = np.where(valid_mask, diff, 0.0)
    diff_u8 = np.clip(diff, 0.0, 255.0).astype(np.uint8)

    if float(np.max(diff_u8)) < 18.0:
        return None

    otsu_thr, mask_u8 = cv2.threshold(diff_u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if float(otsu_thr) < 12.0:
        _, mask_u8 = cv2.threshold(diff_u8, 18, 255, cv2.THRESH_BINARY)
    if valid_mask is not None:
        mask_u8 = np.where(valid_mask, mask_u8, 0).astype(np.uint8)

    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask_u8 = cv2.morphologyEx(mask_u8, cv2.MORPH_OPEN, kernel)
    mask_u8 = cv2.morphologyEx(mask_u8, cv2.MORPH_CLOSE, kernel)

    roi_area = float(np.count_nonzero(valid_mask)) if valid_mask is not None else float(h * w)
    area_px = float(cv2.countNonZero(mask_u8))
    if area_px < max(25.0, 0.002 * roi_area) or area_px > 0.90 * roi_area:
        return None

    m = cv2.moments(mask_u8, binaryImage=True)
    if m["m00"] <= 1e-6:
        return None
    cx = float(m["m10"] / m["m00"])
    cy = float(m["m01"] / m["m00"])
    return cx, cy, area_px


def _compute_mat_homography(
    pose_src: Dict[str, Any],
    pose_dst: Dict[str, Any],
    scale_x: float,
    scale_y: float,
) -> Optional[np.ndarray]:
    """Compute 3x3 image homography mapping `z = 0` mat plane from `src` to `dst` in working pixels."""
    try:
        T_src = np.asarray(pose_src["T_mat_to_cam"], dtype=np.float64).reshape(4, 4)
        T_dst = np.asarray(pose_dst["T_mat_to_cam"], dtype=np.float64).reshape(4, 4)
        K_src = np.asarray(pose_src["K"], dtype=np.float64).reshape(3, 3).copy()
        K_dst = np.asarray(pose_dst["K"], dtype=np.float64).reshape(3, 3).copy()
    except (KeyError, TypeError, ValueError):
        return None

    K_src[0, :] *= scale_x
    K_src[1, :] *= scale_y
    K_dst[0, :] *= scale_x
    K_dst[1, :] *= scale_y

    # Planar homography from mat (X, Y, 0) to image: H = K @ [r1, r2, t]
    H_mat_to_src = K_src @ np.column_stack([T_src[:3, 0], T_src[:3, 1], T_src[:3, 3]])
    H_mat_to_dst = K_dst @ np.column_stack([T_dst[:3, 0], T_dst[:3, 1], T_dst[:3, 3]])
    try:
        H_src_to_dst = H_mat_to_dst @ np.linalg.inv(H_mat_to_src)
    except np.linalg.LinAlgError:
        return None
    if not np.all(np.isfinite(H_src_to_dst)) or abs(float(H_src_to_dst[2, 2])) < 1e-9:
        return None
    return H_src_to_dst / float(H_src_to_dst[2, 2])


def verify_part_stationary_on_platter(
    reference_frame_path: str | Path,
    fresh_frame_path: str | Path,
    *,
    preset_name: PresetName = "standard",
    max_shift_mm: float = 3.0,
) -> Dict[str, Any]:
    """Verify that the part did not shift or move on the platter between two frames."""
    ref_res = _validate_input_file(reference_frame_path, label="reference_frame_path")
    fresh_res = _validate_input_file(fresh_frame_path, label="fresh_frame_path")

    max_shift = float(max_shift_mm)
    if not math.isfinite(max_shift) or max_shift <= 0.0:
        raise ValueError(f"max_shift_mm must be finite and > 0, got {max_shift_mm!r}")

    rgb_ref_raw, exif_ref = load_image_rgb_and_exif(ref_res, max_decode_dim=MAX_STATIONARY_DECODE_DIM)
    rgb_fresh_raw, exif_fresh = load_image_rgb_and_exif(fresh_res, max_decode_dim=MAX_STATIONARY_DECODE_DIM)

    rgb_ref = _resize_bounded(rgb_ref_raw, MAX_STATIONARY_DECODE_DIM)
    rgb_fresh = _resize_bounded(rgb_fresh_raw, MAX_STATIONARY_DECODE_DIM)
    work_h, work_w = int(rgb_ref.shape[0]), int(rgb_ref.shape[1])
    if rgb_fresh.shape[:2] != (work_h, work_w):
        rgb_fresh = cv2.resize(rgb_fresh, (work_w, work_h), interpolation=cv2.INTER_AREA)

    gray_ref = cv2.cvtColor(rgb_ref, cv2.COLOR_RGB2GRAY)
    gray_fresh = cv2.cvtColor(rgb_fresh, cv2.COLOR_RGB2GRAY)

    preset = PRESETS.get(preset_name, PRESETS["standard"])
    eff_preset_name: PresetName = preset.name

    # Attempt ArUco mat lock for metric mm/px calibration & mat-plane registration
    orig_w = int(exif_ref.get("width", work_w))
    orig_h = int(exif_ref.get("height", work_h))
    orig_wf = int(exif_fresh.get("width", work_w))
    orig_hf = int(exif_fresh.get("height", work_h))
    sx = float(work_w) / float(max(1, orig_w))
    sy = float(work_h) / float(max(1, orig_h))

    aruco_calibrated = False
    mm_per_px: float
    part_mask: Optional[np.ndarray] = None
    gray_fresh_aligned = gray_fresh

    try:
        K_ref = estimate_camera_matrix(orig_w, orig_h, exif_ref)
        pose_ref = detect_mat_pose(
            rgb_ref,
            K_ref,
            preset_name=eff_preset_name,
            orig_size=(orig_w, orig_h),
            gray=gray_ref,
            enable_clahe_fallback=True,
        )
    except Exception:
        pose_ref = {"pose_valid": False}

    if pose_ref.get("pose_valid") and pose_ref.get("K") is not None and pose_ref.get("distance_mm"):
        K_pose = np.asarray(pose_ref["K"], dtype=np.float64).reshape(3, 3)
        f_work = float(K_pose[0, 0]) * sx
        dist_mm = float(pose_ref["distance_mm"])
        if math.isfinite(f_work) and f_work > 10.0 and math.isfinite(dist_mm) and dist_mm > 20.0:
            mm_per_px = dist_mm / f_work
            aruco_calibrated = True

            # Build central part-zone polygon mask on z=0 plane
            try:
                T_ref = np.asarray(pose_ref["T_mat_to_cam"], dtype=np.float64).reshape(4, 4)
                rvec_ref, _ = cv2.Rodrigues(T_ref[:3, :3])
                tvec_ref = T_ref[:3, 3].reshape(3, 1)
                K_work = K_pose.copy()
                K_work[0, :] *= sx
                K_work[1, :] *= sy
                r_zone = 0.5 * float(preset.part_zone_diameter_mm)
                ang = np.linspace(0.0, 2.0 * math.pi, 48, endpoint=False)
                ring_3d = np.column_stack([r_zone * np.cos(ang), r_zone * np.sin(ang), np.zeros_like(ang)])
                ring_2d, _ = cv2.projectPoints(ring_3d, rvec_ref, tvec_ref, K_work, np.zeros((4, 1)))
                poly = np.round(ring_2d.reshape(-1, 2)).astype(np.int32)
                pm = np.zeros((work_h, work_w), dtype=np.uint8)
                cv2.fillPoly(pm, [poly], 255)
                if cv2.countNonZero(pm) >= 400:
                    part_mask = pm > 0
            except Exception:
                part_mask = None

            # Register fresh frame onto ref mat plane if fresh also has valid mat pose
            try:
                K_fresh = estimate_camera_matrix(orig_wf, orig_hf, exif_fresh)
                pose_fresh = detect_mat_pose(
                    rgb_fresh,
                    K_fresh,
                    preset_name=eff_preset_name,
                    orig_size=(orig_wf, orig_hf),
                    gray=gray_fresh,
                    enable_clahe_fallback=True,
                )
                if pose_fresh.get("pose_valid"):
                    H = _compute_mat_homography(pose_fresh, pose_ref, sx, sy)
                    if H is not None:
                        gray_fresh_aligned = cv2.warpPerspective(
                            gray_fresh, H, (work_w, work_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
                        )
            except Exception:
                pass
        else:
            mm_per_px = max(float(preset.part_zone_diameter_mm) * 1.4, 150.0) / float(max(1, min(work_w, work_h)))
    else:
        mm_per_px = max(float(preset.part_zone_diameter_mm) * 1.4, 150.0) / float(max(1, min(work_w, work_h)))

    # Select central ROI for comparison
    if part_mask is not None:
        ys, xs = np.nonzero(part_mask)
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        roi_ref = gray_ref[y0:y1, x0:x1]
        roi_fresh = gray_fresh_aligned[y0:y1, x0:x1]
        roi_mask: Optional[np.ndarray] = part_mask[y0:y1, x0:x1]
    else:
        my = max(1, int(round(work_h * 0.08)))
        mx = max(1, int(round(work_w * 0.08)))
        roi_ref = gray_ref[my : work_h - my, mx : work_w - mx]
        roi_fresh = gray_fresh_aligned[my : work_h - my, mx : work_w - mx]
        roi_mask = None

    # Fast exact-match check
    if roi_mask is not None:
        mean_abs_diff = float(np.mean(np.abs(roi_ref[roi_mask].astype(np.float32) - roi_fresh[roi_mask].astype(np.float32))))
    else:
        mean_abs_diff = float(np.mean(np.abs(roi_ref.astype(np.float32) - roi_fresh.astype(np.float32))))

    if mean_abs_diff < 0.25:
        method = "aruco_silhouette" if aruco_calibrated else "silhouette_centroid"
        return {
            "stationary": True,
            "shift_mm": 0.0,
            "area_ratio": 1.0,
            "method": method,
            "warning": None,
        }

    # Measure silhouette centroid shift & area ratio
    sil_ref = _extract_foreground_silhouette(roi_ref, valid_mask=roi_mask)
    sil_fresh = _extract_foreground_silhouette(roi_fresh, valid_mask=roi_mask)

    # Also measure phase correlation shift inside ROI
    rh, rw = roi_ref.shape[:2]
    hann = cv2.createHanningWindow((rw, rh), cv2.CV_32F)
    f_ref = roi_ref.astype(np.float32) - float(np.mean(roi_ref))
    f_fresh = roi_fresh.astype(np.float32) - float(np.mean(roi_fresh))
    if roi_mask is not None:
        m_f = roi_mask.astype(np.float32)
        f_ref *= m_f
        f_fresh *= m_f
    (pdx, pdy), phase_resp = cv2.phaseCorrelate(f_ref * hann, f_fresh * hann)
    phase_shift_px = float(math.hypot(float(pdx), float(pdy)))

    if sil_ref is not None and sil_fresh is not None:
        centroid_shift_px = float(math.hypot(sil_fresh[0] - sil_ref[0], sil_fresh[1] - sil_ref[1]))
        area_ratio = float(sil_fresh[2] / max(sil_ref[2], 1.0))
        method = "aruco_silhouette" if aruco_calibrated else "silhouette_centroid"

        if phase_resp >= 0.40 and abs(phase_shift_px - centroid_shift_px) <= max(
            6.0, 0.35 * max(phase_shift_px, centroid_shift_px)
        ):
            shift_px = 0.5 * (centroid_shift_px + phase_shift_px)
        elif centroid_shift_px < 1.5 and phase_resp >= 0.55 and phase_shift_px > 4.0:
            shift_px = phase_shift_px
            method = "aruco_phase_correlate" if aruco_calibrated else "phase_correlate"
        else:
            shift_px = centroid_shift_px
    else:
        shift_px = phase_shift_px if phase_resp >= 0.10 else 0.0
        area_ratio = 1.0
        method = "aruco_phase_correlate" if aruco_calibrated else "phase_correlate"

    shift_mm = float(shift_px * mm_per_px)
    shift_ok = shift_mm <= max_shift
    area_ok = 0.80 <= area_ratio <= 1.25
    stationary = bool(shift_ok and area_ok)

    warning: Optional[str] = None
    if not stationary:
        reasons: List[str] = []
        if not shift_ok:
            reasons.append(f"detected part shift of {shift_mm:.2f} mm (exceeds {max_shift:.2f} mm limit)")
        if not area_ok:
            reasons.append(f"silhouette area ratio {area_ratio:.2f} outside [0.80, 1.25]")
        warning = "Part appears to have moved on the platter: " + "; ".join(reasons) + "."

    return {
        "stationary": stationary,
        "shift_mm": round(shift_mm, 3),
        "area_ratio": round(area_ratio, 4),
        "method": method,
        "warning": warning,
    }
