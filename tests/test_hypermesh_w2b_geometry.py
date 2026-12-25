# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic Wave 2B unit tests for Track 2B-4:
mat-free rig self-calibration from RealityKit poses, native iOS AVCameraCalibrationData
intrinsics rescaling & malformed fallbacks, and 4-ring 82° near-nadir trajectory.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from PIL import Image
import pytest
import trimesh

from backend import hypermesh_poses, mesh_metrology, rig_kinematics
from tools.hypermesh_benchmark.blender_render import generate_rig_trajectory


def _rot_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = map(math.radians, (rx_deg, ry_deg, rz_deg))
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]], dtype=np.float64)
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]], dtype=np.float64)
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]], dtype=np.float64)
    return Rz @ Ry @ Rx


def _rot_to_quat_xyzw(R: np.ndarray) -> List[float]:
    R = np.asarray(R, dtype=np.float64)
    tr = float(np.trace(R))
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (R[2, 1] - R[1, 2]) / s
        y = (R[0, 2] - R[2, 0]) / s
        z = (R[1, 0] - R[0, 1]) / s
    elif R[0, 0] > R[1, 1] and R[0, 0] > R[2, 2]:
        s = math.sqrt(1.0 + R[0, 0] - R[1, 1] - R[2, 2]) * 2.0
        w = (R[2, 1] - R[1, 2]) / s
        x = 0.25 * s
        y = (R[0, 1] + R[1, 0]) / s
        z = (R[0, 2] + R[2, 0]) / s
    elif R[1, 1] > R[2, 2]:
        s = math.sqrt(1.0 + R[1, 1] - R[0, 0] - R[2, 2]) * 2.0
        w = (R[0, 2] - R[2, 0]) / s
        x = (R[0, 1] + R[1, 0]) / s
        y = 0.25 * s
        z = (R[1, 2] + R[2, 1]) / s
    else:
        s = math.sqrt(1.0 + R[2, 2] - R[0, 0] - R[1, 1]) * 2.0
        w = (R[1, 0] - R[0, 1]) / s
        x = (R[0, 2] + R[2, 0]) / s
        y = (R[1, 2] + R[2, 1]) / s
        z = 0.25 * s
    q = np.array([x, y, z, w], dtype=np.float64)
    q /= np.linalg.norm(q)
    return q.tolist()


def _synthetic_rk_rig_dataset(
    *,
    scale_mm_per_unit: float = 850.0,
    noise_mm: float = 0.04,
    arm_angles: tuple[float, ...] = (18.0, 42.0, 68.0),
    turntable_angles: tuple[float, ...] = tuple(float(a) for a in range(0, 360, 45)),
    seed: int = 2026,
) -> tuple[Dict[str, Any], Dict[str, Dict[str, Any]], Dict[str, float]]:
    """Build synthetic RealityKit poses (arbitrary RK Y-up frame + OpenGL -Z camera) + rig angles + LiDAR depths."""
    rng = np.random.default_rng(seed)

    # True turntable/arm kinematics in mat Z-up mm frame
    center_mm = np.array([0.0, 0.0, 0.0], dtype=np.float64)
    axis_mm = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    arm_axis = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    pivot_mm = np.array([1.5, -1.0, 36.0], dtype=np.float64)
    cam_offset_mm = np.array([255.0, 3.0, 15.0], dtype=np.float64)
    R_cam_cv_to_arm = _rot_xyz(-90.0, 0.0, -90.0)

    # Arbitrary RealityKit world frame transform (mat mm -> RK units)
    R_mat_to_rk = _rot_xyz(-88.0, 14.0, 23.0)  # tilted Y-up RK world
    t_mat_to_rk = np.array([0.12, -0.08, 0.05], dtype=np.float64)
    cv_to_gl = np.diag([1.0, -1.0, -1.0])

    poses_out: List[Dict[str, Any]] = []
    frame_rig_poses: Dict[str, Dict[str, Any]] = {}
    depth_samples_mm: Dict[str, float] = {}
    idx = 0
    for arm_deg in arm_angles:
        R_arm = rig_kinematics._rodrigues_matrix(arm_axis, math.radians(arm_deg))
        p_rig = pivot_mm + R_arm @ cam_offset_mm
        for tt_deg in turntable_angles:
            R_tt = rig_kinematics._rodrigues_matrix(axis_mm, math.radians(tt_deg))
            cam_mm = center_mm + R_tt @ (p_rig - center_mm) + rng.normal(0.0, noise_mm, size=3)
            R_cv_to_mat = R_tt @ R_arm @ R_cam_cv_to_arm

            # Map into RealityKit coordinates & OpenGL camera convention (-Z forward)
            pos_rk = (R_mat_to_rk @ (cam_mm / scale_mm_per_unit)) + t_mat_to_rk
            R_gl_to_rk = R_mat_to_rk @ R_cv_to_mat @ cv_to_gl

            fname = f"cal_{idx:03d}.jpg"
            poses_out.append({
                "id": idx,
                "filename": fname,
                "position": pos_rk.tolist(),
                "rotation_quat_xyzw": _rot_to_quat_xyzw(R_gl_to_rk),
            })
            frame_rig_poses[fname] = {"turntable_deg": tt_deg, "arm_deg": arm_deg}
            # LiDAR distance from camera center to platter/pivot target
            depth_samples_mm[fname] = float(np.linalg.norm(cam_mm - np.array([0.0, 0.0, 36.0])))
            idx += 1

    return {"poses": poses_out}, frame_rig_poses, depth_samples_mm


def test_mat_free_rk_self_calibration_explicit_lidar_and_unscaled(tmp_path: Path) -> None:
    """solve_rig_kinematics_from_rk_poses recovers kinematics accurately and reports honest scale_source."""
    rk_dict, rig_angles, lidar_depths = _synthetic_rk_rig_dataset(scale_mm_per_unit=850.0, noise_mm=0.04)
    poses_file = tmp_path / "rk_poses.json"
    poses_file.write_text(json.dumps(rk_dict), encoding="utf-8")

    fp = {
        "phone_model": "iPhone 17 Pro",
        "lens": "wide_1x",
        "zoom_factor": 1.0,
        "rig_profile": "autorig_xl",
        "focus_position": 0.55,
    }

    # 1. Explicit metric scale (from Path)
    cal_exp = rig_kinematics.solve_rig_kinematics_from_rk_poses(
        poses_file,
        rig_angles,
        scale_mm_per_unit=850.0,
        device_fingerprint=fp,
    )
    assert cal_exp["calibration_source"] == "mat_free_rk_poses"
    assert cal_exp["scale_source"] == "explicit_scale"
    assert cal_exp["scale_mm_per_unit"] == pytest.approx(850.0, abs=1e-4)
    assert cal_exp["rk_pose_count"] == 24
    assert cal_exp["status"] == "green"
    assert cal_exp["valid"] is True
    assert cal_exp["reprojection_rms_mm"] == cal_exp["rms_mm"]
    assert cal_exp["reprojection_rms_mm"] <= 0.20
    assert cal_exp["rotation_rms_deg"] is not None and cal_exp["rotation_rms_deg"] < 0.25
    # Verify proper SO(3) R_rk_to_mat (det == +1) and +Z up orientation
    R_align = np.asarray(cal_exp["R_rk_to_mat"], dtype=np.float64)
    assert abs(float(np.linalg.det(R_align)) - 1.0) < 1e-6
    pred_low = rig_kinematics.predict_camera_pose(cal_exp, 0.0, 18.0)["camera_center_mm"]
    pred_high = rig_kinematics.predict_camera_pose(cal_exp, 0.0, 68.0)["camera_center_mm"]
    assert pred_high[2] > pred_low[2] > 0.0
    assert rig_kinematics.is_calibration_compatible(cal_exp, fp) is True

    # 2. LiDAR depth-scaled calibration
    cal_lidar = rig_kinematics.solve_rig_kinematics_from_rk_poses(
        rk_dict,
        rig_angles,
        depth_samples_mm=lidar_depths,
        device_fingerprint=fp,
    )
    assert cal_lidar["scale_source"] == "lidar_depth"
    assert 750.0 <= cal_lidar["scale_mm_per_unit"] <= 950.0
    assert cal_lidar["reprojection_rms_mm"] <= 0.20

    # 3. Unscaled RealityKit nominal fallback (never pretends explicit metric calibration)
    cal_unscaled = rig_kinematics.solve_rig_kinematics_from_rk_poses(
        rk_dict,
        rig_angles,
        device_fingerprint=fp,
    )
    assert cal_unscaled["scale_source"] == "unscaled_rk"
    assert cal_unscaled["scale_mm_per_unit"] == pytest.approx(1000.0, abs=1e-4)
    assert cal_unscaled["calibration_source"] == "mat_free_rk_poses"


def test_mat_free_rk_calibration_rejects_bad_span_nonfinite_symlinks_and_oversized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enforce >= 8 poses, >= 90° azimuth span, finite coordinates, symlink rejection, and 16 MiB cap."""
    # 1. Insufficient azimuth span (< 90°)
    narrow_rk, narrow_rig, _ = _synthetic_rk_rig_dataset(
        arm_angles=(25.0,),
        turntable_angles=tuple(float(a) for a in range(0, 80, 10)),  # 8 poses spanning only 70 deg
    )
    with pytest.raises(ValueError, match="azimuth span"):
        rig_kinematics.solve_rig_kinematics_from_rk_poses(narrow_rk, narrow_rig)

    # 2. Too few poses (< 8)
    few_rk, few_rig, _ = _synthetic_rk_rig_dataset(
        arm_angles=(25.0,),
        turntable_angles=(0.0, 60.0, 120.0, 180.0, 240.0, 300.0),  # 6 poses
    )
    with pytest.raises(ValueError, match="at least 8"):
        rig_kinematics.solve_rig_kinematics_from_rk_poses(few_rk, few_rig)

    # 3. Non-finite position rejected
    bad_rk, bad_rig, _ = _synthetic_rk_rig_dataset(arm_angles=(25.0,))
    bad_rk["poses"][0]["position"][1] = float("nan")
    with pytest.raises(ValueError, match="Non-finite"):
        rig_kinematics.solve_rig_kinematics_from_rk_poses(bad_rk, bad_rig)

    # 4. Symlinked Path rejected & > 16 MiB size cap enforced
    good_rk, good_rig, _ = _synthetic_rk_rig_dataset(arm_angles=(25.0,))
    real_f = tmp_path / "real_rk.json"
    real_f.write_text(json.dumps(good_rk), encoding="utf-8")
    link_f = tmp_path / "link_rk.json"
    link_f.symlink_to(real_f)
    with pytest.raises(ValueError, match="symlink"):
        rig_kinematics.solve_rig_kinematics_from_rk_poses(link_f, good_rig)

    monkeypatch.setattr(rig_kinematics, "_MAX_RK_POSES_BYTES", 32)
    with pytest.raises(ValueError, match="16 MiB"):
        rig_kinematics.solve_rig_kinematics_from_rk_poses(real_f, good_rig)


def test_av_camera_calibration_data_intrinsics_rescaling_and_malformed_fallbacks(tmp_path: Path) -> None:
    """_resolve_intrinsics_and_size rescales iOS AVCameraCalibrationData cleanly and falls back safely if malformed."""
    img_path = tmp_path / "shot_000.png"
    Image.fromarray(np.full((1536, 2048, 3), 120, dtype=np.uint8)).save(img_path)

    # 1. Native AVCameraCalibrationData inside camera_meta (4032x3024 -> 2048x1536)
    av_k = [
        [3120.0, 0.0, 2010.0],
        [0.0, 3124.0, 1506.0],
        [0.0, 0.0, 1.0],
    ]
    frame_meta = {
        "image_path": "shot_000.png",
        "width": 2048,
        "height": 1536,
        "camera_meta": {
            "calibration_intrinsics": av_k,
            "calibration_ref_dims": [4032, 3024],
        },
    }
    w, h, K = hypermesh_poses._resolve_intrinsics_and_size(frame_meta, img_path)
    assert (w, h) == (2048, 1536)
    sx = 2048.0 / 4032.0
    sy = 1536.0 / 3024.0
    np.testing.assert_allclose(
        K,
        [[3120.0 * sx, 0.0, 2010.0 * sx], [0.0, 3124.0 * sy, 1506.0 * sy], [0.0, 0.0, 1.0]],
        atol=1e-6,
    )

    # 2. Direct top-level calibration_intrinsics + calibration_ref_dims on frame
    frame_top = {
        "image_path": "shot_000.png",
        "calibration_intrinsics": av_k,
        "calibration_ref_dims": [4032, 3024],
    }
    w2, h2, K2 = hypermesh_poses._resolve_intrinsics_and_size(frame_top, img_path)
    assert (w2, h2) == (2048, 1536)
    np.testing.assert_allclose(K2, K, atol=1e-6)

    # 3. Malformed AVCameraCalibrationData (negative focal length, zero ref_dims, NaN) falls back cleanly to lens_profile
    lens_prof = {
        "K": [[2900.0, 0.0, 2016.0], [0.0, 2900.0, 1512.0], [0.0, 0.0, 1.0]],
        "image_width": 4032,
        "image_height": 3024,
    }
    for bad_meta in (
        {"calibration_intrinsics": [[-100.0, 0, 1000], [0, 3000, 1000], [0, 0, 1]], "calibration_ref_dims": [4032, 3024]},
        {"calibration_intrinsics": av_k, "calibration_ref_dims": [0, 3024]},
        {"calibration_intrinsics": av_k, "calibration_ref_dims": [4032, -10]},
        {"calibration_intrinsics": [[float("nan"), 0, 1000], [0, 3000, 1000], [0, 0, 1]], "calibration_ref_dims": [4032, 3024]},
        {"calibration_intrinsics": "not_a_matrix", "calibration_ref_dims": [4032, 3024]},
    ):
        _, _, K_fb = hypermesh_poses._resolve_intrinsics_and_size(
            {"image_path": "shot_000.png", "camera_meta": bad_meta},
            img_path,
            lens_profile=lens_prof,
        )
        np.testing.assert_allclose(K_fb[0, 0], 2900.0 * sx, atol=1e-4)
        np.testing.assert_allclose(K_fb[1, 1], 2900.0 * sy, atol=1e-4)


def test_four_ring_trajectory_uses_82deg_near_nadir_while_preserving_other_rings() -> None:
    """Default 4-ring trajectory uses [18, 38, 62, 82]° for deep bores; 1/2/3 rings remain backwards-compatible."""
    traj4 = generate_rig_trajectory(rings=4, views_per_ring=8, pose_noise_deg=0.0, seed=42)
    assert len(traj4["views"]) == 32
    elevs4 = sorted({round(float(f["elevation_deg"]), 1) for f in traj4["frames"]})
    assert elevs4 == [18.0, 38.0, 62.0, 82.0]

    # Verify 82° cameras are well-conditioned proper SO(3) matrices looking down at target
    for f in traj4["frames"]:
        if abs(float(f["elevation_deg"]) - 82.0) < 0.1:
            R = np.asarray(f["R_world_to_cam"], dtype=np.float64)
            assert abs(float(np.linalg.det(R)) - 1.0) < 1e-6
            np.testing.assert_allclose(R @ R.T, np.eye(3), atol=1e-6)

    # 3-ring backwards compatibility unchanged
    traj3 = generate_rig_trajectory(rings=3, views_per_ring=6, pose_noise_deg=0.0, seed=42)
    elevs3 = sorted({round(float(f["elevation_deg"]), 1) for f in traj3["frames"]})
    assert elevs3 == [18.0, 38.0, 60.0]

    # 2-ring backwards compatibility unchanged
    traj2 = generate_rig_trajectory(rings=2, views_per_ring=4, pose_noise_deg=0.0, seed=42)
    elevs2 = sorted({round(float(f["elevation_deg"]), 1) for f in traj2["frames"]})
    assert elevs2 == [15.0, 65.0]


def test_bare_platter_rig_camera_poses_sim3_scales_wide_part_without_mat_crop(tmp_path: Path) -> None:
    """Bare-platter rig_camera_poses_mm Sim(3) fixes unscaled RK (~520 mm -> true 260 mm) without ArUco mat cropping."""
    # True part: 260 x 120 x 45 mm — intentionally wider than standard 184 mm ArUco mat!
    true_extents = np.array([260.0, 120.0, 45.0], dtype=np.float64)
    part_true_mm = trimesh.creation.box(extents=true_extents)
    part_true_mm.apply_translation([0.0, 0.0, true_extents[2] * 0.5])

    # Simulated uncalibrated RealityKit scale (~0.52 units across -> would become ~520 mm without Sim(3)!)
    s_true = 500.0
    R_true = _rot_xyz(22.0, -17.0, 48.0)
    t_true = np.array([12.0, -8.5, 4.0], dtype=np.float64)

    v_rk = ((part_true_mm.vertices - t_true) @ R_true) / s_true
    rk_mesh = trimesh.Trimesh(vertices=v_rk, faces=part_true_mm.faces.copy(), process=False)
    raw_stl = tmp_path / "bare_platter_rk.stl"
    rk_mesh.export(raw_stl)

    rk_poses: List[Dict[str, Any]] = []
    rig_cam_poses_mm: Dict[str, Dict[str, Any]] = {}
    for i in range(12):
        az = math.radians(i * 30.0)
        el = math.radians(24.0 + 28.0 * (i % 2))
        rad = 320.0
        cam_mm = np.array(
            [
                rad * math.cos(el) * math.cos(az),
                rad * math.cos(el) * math.sin(az),
                rad * math.sin(el),
            ],
            dtype=np.float64,
        )
        cam_rk = (R_true.T @ (cam_mm - t_true)) / s_true
        fname = f"rig_{i:03d}.jpg"
        rk_poses.append({"id": i, "filename": fname, "position": cam_rk.tolist(), "rotation_quat_xyzw": [0, 0, 0, 1]})
        rig_cam_poses_mm[fname] = {"camera_center_mm": cam_mm.tolist()}

    rk_poses_path = tmp_path / "rk_poses.json"
    rk_poses_path.write_text(json.dumps({"poses": rk_poses}), encoding="utf-8")

    out_dir = tmp_path / "bare_platter_out"
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_stl,
        out_dir,
        preset_name="standard",
        detect_aruco_mat=False,
        rk_poses_path=rk_poses_path,
        rig_camera_poses_mm=rig_cam_poses_mm,
        export_alt_formats=True,
    )

    assert report["calibrated"] is True
    assert report["calibration_method"] == "pose_direct_rig_kinematics_sim3"
    assert report["rms_error_mm"] is not None and report["rms_error_mm"] < 0.05
    assert abs(report["scale_factor_applied"] - s_true) < 0.1
    assert report["is_watertight"] is True
    assert report["outputs"]["with_mat_obj"] is None
    assert not (out_dir / "calibrated_with_mat.obj").exists()
    assert (out_dir / "calibrated_part_mm.stl").is_file()

    # Exact dimensions recovered (< 0.5% error on all 3 axes) — wide 260 mm part NOT cropped to 184 mm mat!
    loaded = trimesh.load(out_dir / "calibrated_part_mm.stl", force="mesh")
    ext_sorted = np.sort(np.asarray(loaded.extents, dtype=np.float64))
    ref_sorted = np.sort(true_extents)
    rel_err = np.abs(ext_sorted - ref_sorted) / ref_sorted
    assert np.all(rel_err < 0.005), f"Expected <0.5% dim error, got {ext_sorted} vs {ref_sorted}"
    assert abs(float(loaded.vertices[:, 2].min())) < 1e-3

