# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic Wave 1 tests for HyperMesh Track 1C:
pose-direct Sim(3) metrology, fast CAD cleanup, photometric stereo RAM cap,
joint_recon turbo flags, and AutoRig kinematic calibration.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
from pathlib import Path
import tracemalloc
from typing import Any, Dict, List

import cv2
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend import cad_cleanup, joint_recon, mesh_metrology, photometric_stereo, rig_kinematics


def _rot_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = map(math.radians, (rx_deg, ry_deg, rz_deg))
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]], dtype=np.float64)
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]], dtype=np.float64)
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]], dtype=np.float64)
    return Rz @ Ry @ Rx


def test_pose_direct_aruco_sim3_recovers_exact_mm_and_skips_ortho(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pose-direct Sim(3) recovers exact mm scale despite an outlier and skips 4K albedo + ortho raster."""
    # Ground-truth part: 40 x 30 x 20 mm box resting on mat Z = 0, centered at XY = (0, 0)
    part_true_mm = trimesh.creation.box(extents=[40.0, 30.0, 20.0])
    part_true_mm.apply_translation([0.0, 0.0, 10.0])

    # Unknown RealityKit -> Mat(mm) similarity transform: p_mm = s * (R @ p_rk) + t
    s_true = 1250.0
    R_true = _rot_xyz(18.0, -24.0, 62.0)
    t_true = np.array([14.5, -9.2, 6.4], dtype=np.float64)

    # Map ground-truth mesh into RealityKit arbitrary space
    v_rk = ((part_true_mm.vertices - t_true) @ R_true) / s_true
    rk_mesh = trimesh.Trimesh(vertices=v_rk, faces=part_true_mm.faces.copy(), process=False)
    raw_obj = tmp_path / "raw_part.obj"
    rk_mesh.export(raw_obj)

    # Create 12 multi-angle camera poses (mix of camera_center_mm and rvec+tvec_mm) + 1 huge outlier
    rk_poses: List[Dict[str, Any]] = []
    aruco_poses: Dict[str, Dict[str, Any]] = {}
    for i in range(12):
        az = math.radians(i * 30.0)
        el = math.radians(30.0 + 25.0 * (i % 2))
        radius = 280.0
        cam_mm = np.array(
            [
                radius * math.cos(el) * math.cos(az),
                radius * math.cos(el) * math.sin(az),
                radius * math.sin(el),
            ],
            dtype=np.float64,
        )
        cam_rk = (R_true.T @ (cam_mm - t_true)) / s_true
        fname = f"frame_{i:03d}.jpg"
        rk_poses.append({
            "id": i,
            "filename": fname,
            "position": cam_rk.tolist(),
            "rotation_quat_xyzw": [0.0, 0.0, 0.0, 1.0],
        })
        if i == 11:
            # Inject 45 mm outlier — RANSAC/MAD must reject it!
            aruco_poses[fname] = {"camera_center_mm": (cam_mm + np.array([30.0, -25.0, 22.0])).tolist()}
        elif i % 2 == 0:
            aruco_poses[fname] = {"camera_center_mm": cam_mm.tolist()}
        else:
            # Encode via rvec + tvec_mm: cam_mm = -R_m2c.T @ tvec_mm -> tvec_mm = -R_m2c @ cam_mm
            R_m2c = _rot_xyz(5.0 * i, -10.0, 15.0 * i)
            rvec, _ = cv2.Rodrigues(R_m2c)
            tvec_mm = (-R_m2c @ cam_mm).reshape(3)
            aruco_poses[fname] = {"rvec": rvec.reshape(3).tolist(), "tvec_mm": tvec_mm.tolist()}

    rk_poses_path = tmp_path / "rk_poses.json"
    rk_poses_path.write_text(json.dumps({"poses": rk_poses}), encoding="utf-8")

    # Prove 4K albedo loader and 1600px ortho texture rasterizer are NEVER called!
    def _must_not_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("4K albedo load / ortho rasterization must be skipped on pose-direct Sim(3)")

    monkeypatch.setattr(mesh_metrology, "_load_mesh_and_albedo", _must_not_call)
    monkeypatch.setattr(mesh_metrology, "rasterize_ortho_mat_texture", _must_not_call)

    out_dir = tmp_path / "out"
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_obj,
        out_dir,
        preset_name="standard",
        z_crop_mm=0.0,
        rk_poses_path=rk_poses_path,
        frame_aruco_poses=aruco_poses,
        export_alt_formats=False,
    )

    assert report["calibrated"] is True
    assert report["calibration_method"] == "pose_direct_aruco_sim3"
    assert report["rms_error_mm"] is not None and report["rms_error_mm"] < 0.05
    assert abs(report["scale_factor_applied"] - s_true) < 0.05
    assert report["pose_direct_calibration"]["inlier_poses"] == 11
    assert (out_dir / "calibrated_part_mm.stl").is_file()
    assert not (out_dir / "calibrated_part_mm.obj").exists()
    assert not (out_dir / "calibrated_part_mm.ply").exists()
    assert not (out_dir / "calibrated_with_mat.obj").exists()
    assert report["outputs"]["obj"] is None
    assert report["outputs"]["ply"] is None
    assert report["outputs"]["with_mat_obj"] is None

    loaded = trimesh.load(out_dir / "calibrated_part_mm.stl", force="mesh")
    ext = np.sort(np.asarray(loaded.extents, dtype=np.float64))
    np.testing.assert_allclose(ext, np.array([20.0, 30.0, 40.0]), atol=0.1)


def test_pose_direct_fallback_on_bad_rms_and_skip_with_mat_on_handheld(tmp_path: Path) -> None:
    """Noisy poses (>2 mm RMS) fall back cleanly, and uncalibrated handheld skips calibrated_with_mat.obj."""
    box = trimesh.creation.box(extents=[0.05, 0.04, 0.03])
    raw_stl = tmp_path / "handheld.stl"
    box.export(raw_stl)

    rng = np.random.default_rng(7)
    rk_poses = []
    aruco_poses = {}
    for i in range(6):
        pos = rng.uniform(-0.3, 0.3, size=3)
        fname = f"img_{i}.jpg"
        rk_poses.append({"id": i, "filename": fname, "position": pos.tolist(), "rotation_quat_xyzw": [0, 0, 0, 1]})
        # Completely inconsistent random positions -> high RMS >> 2.0 mm
        aruco_poses[fname] = {"camera_center_mm": rng.uniform(-300.0, 300.0, size=3).tolist()}

    rk_poses_path = tmp_path / "bad_poses.json"
    rk_poses_path.write_text(json.dumps({"poses": rk_poses}), encoding="utf-8")

    sim3 = mesh_metrology.solve_pose_direct_aruco_sim3(rk_poses_path, aruco_poses, max_rms_mm=2.0)
    assert sim3["calibrated"] is False
    assert sim3["rms_mm"] > 2.0

    out_dir = tmp_path / "handheld_out"
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_stl,
        out_dir,
        detect_aruco_mat=True,
        rk_poses_path=rk_poses_path,
        frame_aruco_poses=aruco_poses,
        export_alt_formats=True,
    )
    assert report["calibrated"] is False
    assert report["calibration_method"] == "uncalibrated_handheld_foreground_extract"
    assert (out_dir / "calibrated_part_mm.stl").is_file()
    assert not (out_dir / "calibrated_with_mat.obj").exists()
    assert report["outputs"]["with_mat_obj"] is None


def test_fast_watertight_f32_equivalence_and_precomputed_level_set() -> None:
    """Fast uint64 edge watertight check matches Trimesh(process=True) and precomputed level-set closes shells."""
    def _ref_check(m: trimesh.Trimesh) -> bool:
        if not m.is_watertight or len(m.faces) < 4:
            return False
        v32 = np.asarray(m.vertices, dtype=np.float32).astype(np.float64)
        reloaded = trimesh.Trimesh(vertices=v32, faces=np.asarray(m.faces, dtype=np.int64), process=True)
        return bool(reloaded.is_watertight)

    # 1. Clean closed box
    closed = trimesh.creation.box(extents=[30.0, 20.0, 10.0])
    assert cad_cleanup._is_watertight_after_stl_f32(closed) is True
    assert cad_cleanup._is_watertight_after_stl_f32(closed) == _ref_check(closed)

    # 2. Box with -0.0 coordinates
    neg_zero = closed.copy()
    neg_zero.vertices[0, 0] = -0.0
    assert cad_cleanup._is_watertight_after_stl_f32(neg_zero) == _ref_check(neg_zero)

    # 3. Open mesh (missing 1 face)
    open_box = trimesh.Trimesh(vertices=closed.vertices.copy(), faces=closed.faces[:-1].copy(), process=False)
    assert cad_cleanup._is_watertight_after_stl_f32(open_box) is False
    assert cad_cleanup._is_watertight_after_stl_f32(open_box) == _ref_check(open_box)

    # 4. Non-manifold mesh (extra fin triangle sharing an edge)
    v_nm = np.vstack([closed.vertices, [[50.0, 0.0, 0.0]]])
    f_nm = np.vstack([closed.faces, [[0, 1, len(closed.vertices)]]])
    nm_mesh = trimesh.Trimesh(vertices=v_nm, faces=f_nm, process=False)
    assert cad_cleanup._is_watertight_after_stl_f32(nm_mesh) is False
    assert cad_cleanup._is_watertight_after_stl_f32(nm_mesh) == _ref_check(nm_mesh)

    # 5. Precomputed SDF + Marching Cubes level-set across open thin shell & sealed solid sigmas
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=20.0)
    keep = sphere.triangles_center[:, 2] > -15.0
    open_bowl = trimesh.Trimesh(vertices=sphere.vertices.copy(), faces=sphere.faces[keep].copy(), process=True)
    assert not open_bowl.is_watertight

    precomp_shell = cad_cleanup._precompute_level_set_grid(open_bowl, max_grid_dim=64, seal_bottom_z=False)
    solid_shell = cad_cleanup._level_set_watertight_solid(
        open_bowl, max_grid_dim=64, smooth_sigma=0.75, precomputed=precomp_shell
    )
    assert solid_shell.is_watertight
    assert solid_shell.volume > 1000.0
    assert cad_cleanup._is_watertight_after_stl_f32(solid_shell) is True

    precomp_sealed = cad_cleanup._precompute_level_set_grid(open_bowl, max_grid_dim=64, seal_bottom_z=True)
    for sigma in (0.75, 1.1):
        solid = cad_cleanup._level_set_watertight_solid(
            open_bowl, max_grid_dim=64, smooth_sigma=sigma, precomputed=precomp_sealed
        )
        assert solid.is_watertight
        assert solid.volume > 5000.0
        assert cad_cleanup._is_watertight_after_stl_f32(solid) is True


def test_photometric_stereo_max_dim_cap_and_bounded_memory(tmp_path: Path) -> None:
    """process_photometric_stereo_files caps decode dimension and keeps peak RAM compact."""
    sig = inspect.signature(photometric_stereo.process_photometric_stereo_files)
    assert sig.parameters["max_dim"].default == 2048

    # Generate 4 synthetic directional-LED PNG images larger than cap (800 x 600)
    H, W = 600, 800
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    nx = 0.25 * np.sin(xx / 60.0)
    ny = 0.20 * np.cos(yy / 60.0)
    nz = np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.1, 1.0))
    N_true = np.stack([nx, ny, nz], axis=-1)
    L = photometric_stereo.default_led_light_matrix(4, ring_angle_deg=38.0)

    img_paths: List[Path] = []
    for k in range(4):
        shade = np.clip(np.einsum("j,hwj->hw", L[k], N_true) * 0.7, 0.0, 1.0)
        srgb = np.clip(np.power(shade, 1.0 / 2.2) * 255.0, 0, 255).astype(np.uint8)
        rgb = np.stack([srgb, srgb, srgb], axis=-1)
        p = tmp_path / f"led_{k}.png"
        Image.fromarray(rgb).save(p)
        img_paths.append(p)

    tracemalloc.start()
    try:
        stats = photometric_stereo.process_photometric_stereo_files(
            img_paths,
            tmp_path / "ps_out",
            stem="cap_test",
            max_dim=400,
        )
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert stats["width"] == 400
    assert stats["height"] == 300
    assert stats["mean_lambertian_residual"] < 0.05
    assert peak_bytes < 120 * 1024 * 1024  # Well under 120 MB for 400x300 (scales < 1.2 GB at 2048px)
    assert Path(stats["outputs"]["normals"]).is_file()
    assert Path(stats["outputs"]["albedo"]).is_file()
    assert Path(stats["outputs"]["relief"]).is_file()


def test_joint_recon_passes_max_image_dim_and_cad_fast_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """joint_recon passes --max-image-dim (default 2048) and gates --cad-fast cleanly."""
    pooled = tmp_path / "pooled"
    out_dir = tmp_path / "out"
    pooled.mkdir()
    out_dir.mkdir()

    captured_cmds: List[List[str]] = []

    async def _fake_run_async_cmd(cmd: List[str], **kwargs: Any) -> tuple[int, bytes, bytes]:
        captured_cmds.append(list(cmd))
        return 0, b"ok", b""

    monkeypatch.setattr(joint_recon.process_launcher, "run_async_cmd", _fake_run_async_cmd)

    # 1. Default (cad_fast=None): --max-image-dim 2048 passed, --cad-fast is default OFF
    stub_bin = tmp_path / "orbitscan-engine"
    stub_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    res1 = asyncio.run(joint_recon.execute_joint_engine(pooled, out_dir, True, "medium", stub_bin))
    assert "--max-image-dim" in captured_cmds[-1]
    assert captured_cmds[-1][captured_cmds[-1].index("--max-image-dim") + 1] == "2048"
    assert "--cad-fast" not in captured_cmds[-1]
    assert "--export-usdz" not in captured_cmds[-1]
    assert res1["cad_fast"] is False

    # 2. Explicit cad_fast=True with export_usdz=False -> enables --cad-fast
    res_opt = asyncio.run(
        joint_recon.execute_joint_engine(pooled, out_dir, True, "medium", stub_bin, cad_fast=True)
    )
    assert "--cad-fast" in captured_cmds[-1]
    assert res_opt["cad_fast"] is True

    # 3. export_usdz=True -> disables --cad-fast even if cad_fast=True and adds --export-usdz
    res2 = asyncio.run(
        joint_recon.execute_joint_engine(
            pooled, out_dir, True, "medium", stub_bin, max_image_dim=1600, export_usdz=True, cad_fast=True
        )
    )
    assert captured_cmds[-1][captured_cmds[-1].index("--max-image-dim") + 1] == "1600"
    assert "--cad-fast" not in captured_cmds[-1]
    assert "--export-usdz" in captured_cmds[-1]
    assert res2["cad_fast"] is False

    # 4. Older compiled Mach-O binary lacking --cad-fast string -> safely omits --cad-fast even with cad_fast=True
    old_macho = tmp_path / "old_engine"
    old_macho.write_bytes(b"\xcf\xfa\xed\xfe" + b"orbitscan-engine --detail --max-image-dim")
    res3 = asyncio.run(joint_recon.execute_joint_engine(pooled, out_dir, True, "medium", old_macho, cad_fast=True))
    assert "--cad-fast" not in captured_cmds[-1]
    assert res3["cad_fast"] is False

    # 5. New compiled Mach-O binary containing --cad-fast with explicit cad_fast=True -> passes --cad-fast
    new_macho = tmp_path / "new_engine"
    new_macho.write_bytes(b"\xcf\xfa\xed\xfe" + b"orbitscan-engine --detail --max-image-dim --cad-fast")
    res4 = asyncio.run(joint_recon.execute_joint_engine(pooled, out_dir, True, "medium", new_macho, cad_fast=True))
    assert "--cad-fast" in captured_cmds[-1]
    assert res4["cad_fast"] is True


def test_rig_kinematics_solve_thresholds_and_fingerprint_invalidation() -> None:
    """solve_rig_kinematics recovers turntable axis/pivot/extrinsic and enforces fingerprint checks."""
    # Ground-truth slightly tilted turntable + off-center pivot + camera-to-arm extrinsic
    center_true = np.array([3.2, -2.4, 0.0], dtype=np.float64)
    axis_true = np.array([0.015, -0.02, 1.0], dtype=np.float64)
    axis_true /= np.linalg.norm(axis_true)

    arm_axis_true = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    arm_axis_true -= np.dot(arm_axis_true, axis_true) * axis_true
    arm_axis_true /= np.linalg.norm(arm_axis_true)

    pivot_true = np.array([2.5, -1.8, 42.0], dtype=np.float64)
    cam_offset_true = np.array([260.0, 4.5, 18.0], dtype=np.float64)
    R_cam_to_arm_true = _rot_xyz(-90.0, 0.0, -90.0)

    def _build_obs(noise_sigma_mm: float, seed: int = 123) -> List[Dict[str, Any]]:
        rng = np.random.default_rng(seed)
        obs: List[Dict[str, Any]] = []
        for arm_deg in (15.0, 45.0, 75.0):
            R_arm = rig_kinematics._rodrigues_matrix(arm_axis_true, math.radians(arm_deg))
            p_rig = pivot_true + R_arm @ cam_offset_true
            for tt_deg in range(0, 360, 30):
                R_tt = rig_kinematics._rodrigues_matrix(axis_true, math.radians(float(tt_deg)))
                cam_pos = center_true + R_tt @ (p_rig - center_true) + rng.normal(0.0, noise_sigma_mm, size=3)
                R_c2m = R_tt @ R_arm @ R_cam_to_arm_true
                R_m2c = R_c2m.T
                t_m2c = -R_m2c @ cam_pos
                T = np.eye(4, dtype=np.float64)
                T[:3, :3] = R_m2c
                T[:3, 3] = t_m2c
                obs.append({
                    "turntable_deg": float(tt_deg),
                    "arm_deg": float(arm_deg),
                    "T_mat_to_cam": T.tolist(),
                })
        return obs

    fp = {
        "phone_model": "iPhone 17 Pro",
        "lens": "wide_1x",
        "zoom_factor": 1.0,
        "rig_profile": "autorig_compact",
        "focus_position": 0.62,
    }

    # 1. Green calibration (0.03 mm sensor noise)
    cal_green = rig_kinematics.solve_rig_kinematics(_build_obs(0.03), device_fingerprint=fp)
    assert cal_green["status"] == "green"
    assert cal_green["valid"] is True
    assert cal_green["rms_mm"] <= 0.20
    assert cal_green["rotation_rms_deg"] is not None and cal_green["rotation_rms_deg"] < 0.25

    axis_est = np.asarray(cal_green["turntable"]["axis_unit"], dtype=np.float64)
    cos_ang = min(1.0, abs(float(np.dot(axis_est, axis_true))))
    assert math.degrees(math.acos(cos_ang)) < 0.1
    np.testing.assert_allclose(cal_green["turntable"]["center_mm"], center_true, atol=0.25)

    # Verify held-out pose prediction accuracy
    held_R_arm = rig_kinematics._rodrigues_matrix(arm_axis_true, math.radians(60.0))
    held_R_tt = rig_kinematics._rodrigues_matrix(axis_true, math.radians(137.0))
    held_true = center_true + held_R_tt @ ((pivot_true + held_R_arm @ cam_offset_true) - center_true)
    held_pred = np.asarray(rig_kinematics.predict_camera_pose(cal_green, 137.0, 60.0)["camera_center_mm"])
    assert float(np.linalg.norm(held_pred - held_true)) < 0.20

    # 2. Amber calibration (~0.32 mm RMS)
    cal_amber = rig_kinematics.solve_rig_kinematics(_build_obs(0.20), device_fingerprint=fp)
    assert cal_amber["status"] == "amber"
    assert cal_amber["valid"] is True
    assert 0.20 < cal_amber["rms_mm"] <= 0.50

    # 3. Fail calibration (>0.50 mm RMS)
    cal_fail = rig_kinematics.solve_rig_kinematics(_build_obs(1.8), device_fingerprint=fp)
    assert cal_fail["status"] == "fail"
    assert cal_fail["valid"] is False
    assert cal_fail["rms_mm"] > 0.50

    # 4. Compatibility & invalidation rules
    assert rig_kinematics.is_calibration_compatible(cal_green, dict(fp)) is True
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "focus_position": 0.63}) is True
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "phone_model": "iPhone 15 Pro"}) is False
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "lens": "ultrawide_0.5x"}) is False
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "zoom_factor": 1.5}) is True
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "zoom_factor": 2.0}) is True
    assert rig_kinematics.is_calibration_compatible(
        cal_green, {**fp, "zoom_factor": 2.0}, allow_wide_sensor_crop=False
    ) is False
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "zoom_factor": 0.5}) is False
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "zoom_factor": 3.0}) is False
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "rig_profile": "autorig_xl"}) is False
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "focus_position": 0.85}) is False
    assert rig_kinematics.is_calibration_compatible(cal_green, {**fp, "focus_position": None}) is False
    assert rig_kinematics.is_calibration_compatible(cal_fail, dict(fp)) is False


def test_security_symlink_and_size_caps_and_input_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Symlink and oversized files are rejected in pose-direct Sim(3) & joint_recon; PS guards inputs."""
    # 1. rk_poses_path symlink rejected; >16 MB poses file rejected without read_text()
    real_poses = tmp_path / "real_poses.json"
    real_poses.write_text('{"poses": []}', encoding="utf-8")
    link_poses = tmp_path / "link_poses.json"
    link_poses.symlink_to(real_poses)

    with pytest.raises(ValueError, match="symlink"):
        mesh_metrology.solve_pose_direct_aruco_sim3(link_poses, {"a.jpg": {"camera_center_mm": [0, 0, 100]}})

    big_poses = tmp_path / "big_poses.json"
    big_poses.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mesh_metrology, "_MAX_RK_POSES_BYTES", 1)
    big_res = mesh_metrology.solve_pose_direct_aruco_sim3(big_poses, {"a.jpg": {"camera_center_mm": [0, 0, 100]}})
    assert big_res["calibrated"] is False
    assert big_res["reason"] == "poses_file_too_large"

    # 2. engine_bin symlink rejected in both _engine_binary_supports_flag and execute_joint_engine; >64 MB probe blocked
    real_bin = tmp_path / "real_engine"
    real_bin.write_bytes(b"\xcf\xfa\xed\xfe--cad-fast")
    link_bin = tmp_path / "link_engine"
    link_bin.symlink_to(real_bin)

    assert joint_recon._engine_binary_supports_flag(link_bin) is False
    with pytest.raises(ValueError, match="symlink"):
        asyncio.run(joint_recon.execute_joint_engine(tmp_path, tmp_path, True, "medium", link_bin))

    monkeypatch.setattr(joint_recon, "_MAX_ENGINE_BIN_PROBE_BYTES", 4)
    assert joint_recon._engine_binary_supports_flag(real_bin) is False

    # 3. photometric_stereo rejects zero-norm light_dirs and sanitizes stem against path separators
    dummy_imgs = [np.full((16, 16, 3), 128, dtype=np.uint8) for _ in range(3)]
    bad_lights = np.array([[0.0, 0.0, 1.0], [0.0, 0.0, 0.0], [1.0, 0.0, 1.0]], dtype=np.float32)
    with pytest.raises(ValueError, match="non-zero"):
        photometric_stereo.solve_photometric_stereo(dummy_imgs, light_dirs=bad_lights)

    ps_in = []
    for k in range(4):
        p = tmp_path / f"ps_{k}.png"
        Image.fromarray(np.full((16, 16, 3), 100 + 10 * k, dtype=np.uint8)).save(p)
        ps_in.append(p)
    ps_out = tmp_path / "ps_safe_out"
    stats = photometric_stereo.process_photometric_stereo_files(ps_in, ps_out, stem="../../evil/shot", max_dim=64)
    for out_fp in stats["outputs"].values():
        assert Path(out_fp).resolve().parent == ps_out.resolve()

