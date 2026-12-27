# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic Wave 2A tests for HyperMesh Track 2B:
rig_poses.json v1 builder & security, O(N) sparse neighbor BA backlash polish,
single-volume dual-pass SE(3) flip transform, and <0.3s already_calibrated_mm metrology.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import time
from typing import Any, Dict, List

import cv2
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend import cad_cleanup, dual_pass_stitch, hypermesh_poses, mesh_metrology, rig_kinematics


def _rot_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = map(math.radians, (rx_deg, ry_deg, rz_deg))
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]], dtype=np.float64)
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]], dtype=np.float64)
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]], dtype=np.float64)
    return Rz @ Ry @ Rx


def _rot_geodesic_deg(R1: np.ndarray, R2: np.ndarray) -> float:
    tr = float(np.trace(R1.T @ R2))
    c = max(-1.0, min(1.0, 0.5 * (tr - 1.0)))
    return math.degrees(math.acos(c))


def _look_at_world_to_cam(cam_pos: np.ndarray, target: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """OpenCV pinhole world-to-cam `(R, t)` with +Z forward from camera to target."""
    z_c = target - cam_pos
    z_c /= np.linalg.norm(z_c)
    up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    x_c = np.cross(z_c, up)
    if np.linalg.norm(x_c) < 1e-6:
        x_c = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    x_c /= np.linalg.norm(x_c)
    y_c = np.cross(z_c, x_c)
    y_c /= np.linalg.norm(y_c)
    R_w2c = np.vstack([x_c, y_c, z_c])
    t_w2c = -(R_w2c @ cam_pos)
    return R_w2c, t_w2c


def test_rig_poses_v1_schema_pass_b_fusion_and_security(tmp_path: Path) -> None:
    """rig_poses.json v1 enforces schema, exact Pass B SE(3) fusion, and rejects symlinks / `..`."""
    in_dir = tmp_path / "workspace"
    (in_dir / "masks").mkdir(parents=True)
    (in_dir / "depth").mkdir(parents=True)

    # Create tiny valid PNGs, mask, and depth sidecar
    for name in ("a_00.png", "b_00.png"):
        Image.fromarray(np.full((64, 96, 3), 128, dtype=np.uint8)).save(in_dir / name)
    Image.fromarray(np.full((64, 96), 255, dtype=np.uint8)).save(in_dir / "masks" / "a_00.png")
    (in_dir / "depth" / "a_00.bin").write_bytes(b"\x00" * (16 * 12 * 4))
    (in_dir / "depth" / "a_00.json").write_text(json.dumps({"width": 16, "height": 12}), encoding="utf-8")

    # Solve a real rig_calibration so frame 0 uses rig_kinematics.predict_camera_pose
    center_t = np.array([0.0, 0.0, 0.0])
    axis_t = np.array([0.0, 0.0, 1.0])
    arm_ax = np.array([0.0, 1.0, 0.0])
    pivot_t = np.array([0.0, 0.0, 40.0])
    off_t = np.array([250.0, 0.0, 0.0])
    R_c2a = _rot_xyz(-90.0, 0.0, -90.0)
    cal_obs = []
    for arm_d in (20.0, 50.0):
        Ra = rig_kinematics._rodrigues_matrix(arm_ax, math.radians(arm_d))
        p_rig = pivot_t + Ra @ off_t
        for tt_d in range(0, 360, 60):
            Rt = rig_kinematics._rodrigues_matrix(axis_t, math.radians(float(tt_d)))
            c = center_t + Rt @ (p_rig - center_t)
            Rc2m = Rt @ Ra @ R_c2a
            Rm2c = Rc2m.T
            T = np.eye(4)
            T[:3, :3] = Rm2c
            T[:3, 3] = -Rm2c @ c
            cal_obs.append({"turntable_deg": float(tt_d), "arm_deg": float(arm_d), "T_mat_to_cam": T.tolist()})
    rig_cal = rig_kinematics.solve_rig_kinematics(cal_obs)
    assert rig_cal["status"] == "green"

    # Pass B camera pose via ArUco rvec/tvec_mm + known flip T_b_to_a
    R_b_orig, t_b_orig = _look_at_world_to_cam(np.array([0.0, -240.0, 140.0]), np.array([0.0, 0.0, 20.0]))
    rvec_b, _ = cv2.Rodrigues(R_b_orig)
    T_b_to_a = np.eye(4, dtype=np.float64)
    T_b_to_a[:3, :3] = _rot_xyz(180.0, 0.0, 35.0)
    T_b_to_a[:3, 3] = np.array([5.0, -3.0, 44.0], dtype=np.float64)

    lens_prof = {
        "K": [[192.0, 0.0, 96.0], [0.0, 192.0, 64.0], [0.0, 0.0, 1.0]],
        "image_width": 192,
        "image_height": 128,
    }
    frames = [
        {
            "id": 0,
            "image_path": "a_00.png",
            "mask_path": "masks/a_00.png",
            "depth_bin_path": "depth/a_00.bin",
            "rig_pose": {"turntable_deg": 30.0, "arm_deg": 35.0},
            "led_dir_cam": [0.0, 0.6, 0.8],
        },
        {
            "id": 1,
            "image_path": "b_00.png",
            "is_pass_b": True,
            "rvec": rvec_b.reshape(3).tolist(),
            "tvec_mm": t_b_orig.tolist(),
        },
    ]

    out_json = tmp_path / "rig_poses.json"
    manifest = hypermesh_poses.build_hypermesh_poses_manifest(
        frames,
        in_dir,
        out_json,
        rig_calibration=rig_cal,
        lens_profile=lens_prof,
        voxel_size_mm=0.25,
        pass_b_flip_T=T_b_to_a,
        calibrate_lidar_to_mat=False,
    )

    assert out_json.is_file()
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded == manifest
    assert manifest["schema_version"] == 1
    assert manifest["units"] == "mm"
    assert manifest["world_frame"] == "z_up"
    assert manifest["voxel_size_mm"] == 0.25
    assert len(manifest["views"]) == 2

    v0, v1 = manifest["views"]
    assert v0["image_path"] == "a_00.png"
    assert v0["mask_path"] == "masks/a_00.png"
    assert v0["depth_bin_path"] == "depth/a_00.bin"
    assert v0["depth_width"] == 16 and v0["depth_height"] == 12
    assert v0["width"] == 96 and v0["height"] == 64
    # Lens K rescaled cleanly from 192x128 -> 96x64 (factor 0.5)
    np.testing.assert_allclose(v0["K"], [[96.0, 0.0, 48.0], [0.0, 96.0, 32.0], [0.0, 0.0, 1.0]], atol=1e-4)
    assert v0["led_dir_cam"] == [0.0, 0.6, 0.8]
    assert v1["mask_path"] is None and v1["depth_bin_path"] is None and v1["led_dir_cam"] is None
    # Contract W3-C backward-compatible optional keys default cleanly to None
    assert v1["ps_group_id"] is None and v1["led_mask"] is None
    assert v1["depth_source"] is None and v1["normal_bin_path"] is None

    # Verify exact single-volume projection equivalence for Pass B point mapped via T_b_to_a!
    X_b = np.array([12.5, -7.2, 18.0], dtype=np.float64)
    X_a = T_b_to_a[:3, :3] @ X_b + T_b_to_a[:3, 3]
    X_cam_orig = R_b_orig @ X_b + t_b_orig
    R_v1 = np.asarray(v1["R_world_to_cam"], dtype=np.float64)
    t_v1 = np.asarray(v1["t_world_to_cam_mm"], dtype=np.float64)
    X_cam_fused = R_v1 @ X_a + t_v1
    np.testing.assert_allclose(X_cam_fused, X_cam_orig, atol=1e-3)

    # Security checks: reject `..`, absolute paths, symlinked image, symlinked output
    with pytest.raises(ValueError, match="traversal|invalid|Absolute|Unsafe"):
        hypermesh_poses.build_hypermesh_poses_manifest(
            [{**frames[1], "image_path": "../escape.png"}], in_dir, out_json
        )
    with pytest.raises(ValueError, match="Unsafe|Absolute"):
        hypermesh_poses.build_hypermesh_poses_manifest(
            [{**frames[1], "image_path": "/etc/passwd"}], in_dir, out_json
        )
    sym_img = in_dir / "sym_img.png"
    sym_img.symlink_to(in_dir / "a_00.png")
    with pytest.raises(ValueError, match="symlink"):
        hypermesh_poses.build_hypermesh_poses_manifest(
            [{**frames[1], "image_path": "sym_img.png"}], in_dir, out_json
        )
    sym_out = tmp_path / "sym_out.json"
    sym_out.symlink_to(out_json)
    with pytest.raises(ValueError, match="symlink"):
        hypermesh_poses.build_hypermesh_poses_manifest([frames[1]], in_dir, sym_out)


def test_polish_neighbor_poses_ba_absorbs_gear_backlash() -> None:
    """O(N) sparse neighbor BA reduces injected ±0.4° gear backlash to < 0.1° and handles empty matches."""
    rng = np.random.default_rng(2026)
    K = np.array([[1800.0, 0.0, 1024.0], [0.0, 1800.0, 768.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    # 80 3D scene points inside a 60x60x60 mm object volume
    pts_3d = rng.uniform([-30.0, -30.0, 5.0], [30.0, 30.0, 65.0], size=(80, 3))

    n_views = 12
    R_true_list: List[np.ndarray] = []
    t_true_list: List[np.ndarray] = []
    proj_px_list: List[np.ndarray] = []
    noisy_views: List[Dict[str, Any]] = []

    for i in range(n_views):
        az = math.radians(i * (360.0 / n_views))
        el = math.radians(28.0 + (8.0 if (i % 2) else 0.0))
        rad = 260.0
        C_true = np.array([rad * math.cos(el) * math.cos(az), rad * math.cos(el) * math.sin(az), rad * math.sin(el)])
        R_true, t_true = _look_at_world_to_cam(C_true, np.array([0.0, 0.0, 35.0]))
        R_true_list.append(R_true)
        t_true_list.append(t_true)

        X_cam = (pts_3d @ R_true.T) + t_true
        uv = (X_cam[:, :2] / X_cam[:, 2:3]) @ K[:2, :2].T + K[:2, 2]
        proj_px_list.append(uv)

        # Inject deterministic ±0.4° random 3D rotational backlash on every view
        axis_noise = rng.normal(size=3)
        axis_noise /= np.linalg.norm(axis_noise)
        ang_deg = 0.40 * (1.0 if i % 2 == 0 else -1.0)
        R_err = hypermesh_poses._so3_exp(axis_noise * math.radians(ang_deg))
        R_noisy = R_err @ R_true
        t_noisy = -(R_noisy @ C_true)

        noisy_views.append({
            "id": i,
            "image_path": f"v_{i:02d}.png",
            "mask_path": None,
            "depth_bin_path": None,
            "depth_width": None,
            "depth_height": None,
            "width": 2048,
            "height": 1536,
            "K": K.tolist(),
            "R_world_to_cam": R_noisy.tolist(),
            "t_world_to_cam_mm": t_noisy.tolist(),
            "led_dir_cam": None,
        })

    # Empty matches -> untouched copy
    untouched = hypermesh_poses.polish_neighbor_poses_ba(noisy_views, None)
    assert untouched == noisy_views
    assert hypermesh_poses.polish_neighbor_poses_ba(noisy_views, []) == noisy_views

    # Build cyclic neighbor matches (+1 and +2 ring steps) with slight 0.05 px sub-pixel noise
    neighbor_matches: List[Dict[str, Any]] = []
    for i in range(n_views):
        for step in (1, 2):
            j = (i + step) % n_views
            pi = proj_px_list[i] + rng.normal(0.0, 0.05, size=proj_px_list[i].shape)
            pj = proj_px_list[j] + rng.normal(0.0, 0.05, size=proj_px_list[j].shape)
            neighbor_matches.append({"view_i": i, "view_j": j, "pts_i": pi.tolist(), "pts_j": pj.tolist()})

    def _mean_rel_rot_err_deg(view_list: List[Dict[str, Any]]) -> float:
        errs = []
        for i in range(n_views):
            j = (i + 1) % n_views
            Ri = np.asarray(view_list[i]["R_world_to_cam"], dtype=np.float64)
            Rj = np.asarray(view_list[j]["R_world_to_cam"], dtype=np.float64)
            R_rel_est = Rj @ Ri.T
            R_rel_true = R_true_list[j] @ R_true_list[i].T
            errs.append(_rot_geodesic_deg(R_rel_est, R_rel_true))
        return float(np.mean(errs))

    err_before = _mean_rel_rot_err_deg(noisy_views)
    assert err_before > 0.30

    t0 = time.perf_counter()
    polished = hypermesh_poses.polish_neighbor_poses_ba(
        noisy_views,
        neighbor_matches,
        prior_rot_sigma_deg=0.5,
        prior_trans_sigma_mm=1.0,
    )
    elapsed = time.perf_counter() - t0
    err_after = _mean_rel_rot_err_deg(polished)

    assert err_after < 0.10, f"Expected <0.10 deg relative rotation error after BA, got {err_after:.4f} deg"
    assert elapsed < 5.0


def test_solve_dual_pass_flip_transform_mesh_and_point_cloud() -> None:
    """solve_dual_pass_flip_transform recovers exact rigid SE(3) flip with < 0.1 mm RMS."""
    # Asymmetric L-bracket + offset boss (uniquely breaks all rotational symmetries)
    base = trimesh.creation.box(extents=[60.0, 40.0, 12.0])
    base.apply_translation([0.0, 0.0, 6.0])
    wall = trimesh.creation.box(extents=[14.0, 40.0, 28.0])
    wall.apply_translation([-23.0, 0.0, 26.0])
    boss = trimesh.creation.cylinder(radius=7.5, height=18.0, sections=32)
    boss.apply_translation([16.0, 11.0, 21.0])
    mesh_a = trimesh.boolean.union([base, wall, boss], engine="manifold")
    assert mesh_a.is_watertight

    # Known rigid flip A -> B (upside-down + 37 deg yaw + translation), then re-seat Z >= 0
    T_a_to_b = np.eye(4, dtype=np.float64)
    T_a_to_b[:3, :3] = _rot_xyz(180.0, 0.0, 37.0)
    T_a_to_b[:3, 3] = np.array([11.5, -7.2, 40.0], dtype=np.float64)
    mesh_b = mesh_a.copy()
    mesh_b.apply_transform(T_a_to_b)
    T_b_to_a_true = np.linalg.inv(T_a_to_b)

    # 1. Mesh-to-mesh rigid flip solve
    res_mesh = dual_pass_stitch.solve_dual_pass_flip_transform(mesh_a, mesh_b, init_flip=True, sample_points=1600)
    T_est = np.asarray(res_mesh["T_b_to_a"], dtype=np.float64)
    assert abs(res_mesh["det_R"] - 1.0) < 1e-6
    assert res_mesh["rms_mm"] < 0.10
    assert res_mesh["inlier_ratio"] > 0.90
    assert _rot_geodesic_deg(T_est[:3, :3], T_b_to_a_true[:3, :3]) < 0.5
    assert float(np.linalg.norm(T_est[:3, 3] - T_b_to_a_true[:3, 3])) < 0.5

    # 2. Raw (N, 3) point cloud flip solve
    pts_a, _ = trimesh.sample.sample_surface(mesh_a, 1600, seed=11)
    pts_b, _ = trimesh.sample.sample_surface(mesh_b, 1600, seed=22)
    res_pts = dual_pass_stitch.solve_dual_pass_flip_transform(pts_a, pts_b, init_flip=True, sample_points=1600)
    T_pts = np.asarray(res_pts["T_b_to_a"], dtype=np.float64)
    assert abs(res_pts["det_R"] - 1.0) < 1e-6
    assert res_pts["rms_mm"] < 0.10
    assert res_pts["inlier_ratio"] > 0.90
    assert _rot_geodesic_deg(T_pts[:3, :3], T_b_to_a_true[:3, :3]) < 0.5
    assert float(np.linalg.norm(T_pts[:3, 3] - T_b_to_a_true[:3, 3])) < 0.5


def test_already_calibrated_mm_fast_metrology_under_300ms(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """already_calibrated_mm=True skips RANSAC/albedo/ortho and completes in < 0.3 s."""
    part = trimesh.creation.box(extents=[50.0, 35.0, 22.0])
    part.apply_translation([4.0, -3.0, 16.0])  # Z spans [5.0, 27.0] before seating
    raw_stl = tmp_path / "hypermesh_raw_mm.stl"
    part.export(raw_stl)

    def _must_not_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("RANSAC/albedo/ortho must be skipped when already_calibrated_mm=True")

    monkeypatch.setattr(mesh_metrology, "fit_dominant_mat_plane_ransac", _must_not_call)
    monkeypatch.setattr(mesh_metrology, "_load_mesh_and_albedo", _must_not_call)
    monkeypatch.setattr(mesh_metrology, "rasterize_ortho_mat_texture", _must_not_call)

    out_dir = tmp_path / "fast_out"
    t0 = time.perf_counter()
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_stl,
        out_dir,
        export_alt_formats=False,
        already_calibrated_mm=True,
    )
    elapsed_s = time.perf_counter() - t0

    assert elapsed_s < 0.30, f"Expected already_calibrated_mm metrology < 0.30s, took {elapsed_s:.3f}s"
    assert report["calibrated"] is False
    assert report["scale_verified"] is False
    assert report["rms_error_mm"] is None
    assert report["max_error_mm"] is None
    assert report["calibration_warning"]
    assert report["calibration_method"] == "hypermesh_already_calibrated_mm"
    assert report["scale_factor_applied"] == 1.0
    assert report["is_watertight"] is True
    assert report["dimensions_mm"] == {"x": 50.0, "y": 35.0, "z": 22.0}
    assert report["volume_cm3"] == pytest.approx(38.5, abs=0.05)
    assert (out_dir / "calibrated_part_mm.stl").is_file()
    assert report["outputs"]["obj"] is None
    assert report["outputs"]["ply"] is None

    verified_report = mesh_metrology.calibrate_and_export_mesh(
        raw_stl,
        tmp_path / "fast_out_verified",
        export_alt_formats=False,
        already_calibrated_mm=True,
        verified_rms_mm=0.24,
        verified_max_error_mm=0.61,
        verified_markers=12,
    )
    assert verified_report["calibrated"] is True
    assert verified_report["scale_verified"] is True
    assert verified_report["rms_error_mm"] == 0.24
    assert verified_report["max_error_mm"] == 0.61
    assert verified_report["markers_detected_on_mesh"] == 12
    assert verified_report["calibration_warning"] is None

    reloaded = trimesh.load(out_dir / "calibrated_part_mm.stl", force="mesh")
    assert abs(float(reloaded.vertices[:, 2].min())) < 1e-4


def test_close_mesh_watertight_open_bottom_no_swiss_cheese_and_thin_shell_safety() -> None:
    """Open-bottom solids seal with genus==0 (no Swiss-cheese tunnels), and thin open shells stay unperforated."""
    # 1. Open-bottom solid block (turntable resting base open) -> seal_bottom_z fills full interior, genus == 0
    box = trimesh.creation.box(extents=[50.0, 36.0, 24.0]).subdivide().subdivide()
    box.apply_translation([0.0, 0.0, 12.0])
    centers = box.triangles_center
    open_block = trimesh.Trimesh(
        vertices=box.vertices.copy(), faces=box.faces[centers[:, 2] > 0.5].copy(), process=True
    )
    assert not open_block.is_watertight
    assert cad_cleanup._has_dominant_bottom_boundary(open_block) is True

    # Exercise level-set directly with seal_bottom_z=True (as close_mesh_watertight now passes)
    pre_solid = cad_cleanup._precompute_level_set_grid(open_block, max_grid_dim=72, seal_bottom_z=True)
    assert pre_solid["is_thin_open_shell"] is False
    solid = cad_cleanup._level_set_watertight_solid(open_block, max_grid_dim=72, smooth_sigma=0.75, precomputed=pre_solid)
    assert solid.is_watertight
    genus = cad_cleanup._compute_watertight_euler_genus(solid)
    assert genus == 0, f"Expected genus==0 solid, got genus={genus}"
    # Solid volume must match filled ~43,200 mm^3 block (not a collapsed hollow shell!)
    assert abs(float(solid.volume)) > 35_000.0

    # Also verify full close_mesh_watertight keeps genus == 0 and watertight
    closed, info = cad_cleanup.close_mesh_watertight(open_block, taubin_iterations=2, max_grid_dim=72)
    assert info["is_watertight"] is True
    assert cad_cleanup._compute_watertight_euler_genus(closed) == 0

    # 2. Genuinely thin open hemisphere (seal_bottom_z=False, no interior core) must survive sigma=1.25 with genus==0
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=22.0)
    hemi_keep = sphere.triangles_center[:, 2] > -12.0
    open_hemi = trimesh.Trimesh(vertices=sphere.vertices.copy(), faces=sphere.faces[hemi_keep].copy(), process=True)
    pre_thin = cad_cleanup._precompute_level_set_grid(open_hemi, max_grid_dim=68, seal_bottom_z=False)
    assert pre_thin["is_thin_open_shell"] is True
    for sigma in (0.75, 1.25):
        shell = cad_cleanup._level_set_watertight_solid(
            open_hemi, max_grid_dim=68, smooth_sigma=sigma, precomputed=pre_thin
        )
        assert shell.is_watertight
        shell_genus = cad_cleanup._compute_watertight_euler_genus(shell)
        assert shell_genus == 0, f"Thin shell perforated at sigma={sigma}: genus={shell_genus}"


def test_geometry_only_uncolored_floor_skirt_trim_without_texture() -> None:
    """extract_handheld_foreground_mesh strips a tight circular floor skirt even when uv/albedo are None."""
    # 80 x 50 x 28 mm bracket fused onto a Ø94 mm circular floor skirt (1.5 mm thick at Z=0..1.5), NO texture
    bracket = trimesh.creation.box(extents=[80.0, 50.0, 28.0]).subdivide().subdivide()
    bracket.apply_translation([0.0, 0.0, 14.0])
    skirt = trimesh.creation.cylinder(radius=47.0, height=1.5, sections=64).subdivide()
    skirt.apply_translation([0.0, 0.0, 0.75])
    fused = trimesh.boolean.union([bracket, skirt], engine="manifold")
    # Subdivide once more so skirt rim triangles stay well-localized near Z <= 4 mm
    fused = fused.subdivide()
    assert max(fused.extents[:2]) > 92.0

    part_mesh, diag = mesh_metrology.extract_handheld_foreground_mesh(
        np.asarray(fused.vertices, dtype=np.float64),
        np.asarray(fused.faces, dtype=np.int64),
        uv=None,
        albedo_rgb=None,
        close_watertight=True,
        taubin_iterations=0,
    )
    assert diag["is_watertight"] is True
    ext_xy = sorted(float(x) for x in part_mesh.extents[:2])
    # Skirt (94 x 94 mm) must be trimmed back close to true 50 x 80 mm bracket footprint
    assert ext_xy[0] < 58.0, f"Expected trimmed short XY side < 58 mm (true 50 mm), got {ext_xy}"
    assert ext_xy[1] < 86.0, f"Expected trimmed long XY side < 86 mm (true 80 mm), got {ext_xy}"
    assert cad_cleanup._compute_watertight_euler_genus(part_mesh) == 0


def test_default_bounds_mm_clamps_platter_z0_for_single_pass_and_allows_dual_pass_negative_z() -> None:
    """Single-pass above-platter rigs set bounds_mm.min[2] == 0.0; dual-pass cameras below Z=0 preserve min_z < 0."""
    # Single-pass cameras all above platter (C[2] >= 0)
    above_views = []
    for az_deg in (0.0, 90.0, 180.0, 270.0):
        az = math.radians(az_deg)
        cam = np.array([220.0 * math.cos(az), 220.0 * math.sin(az), 110.0], dtype=np.float64)
        R, t = _look_at_world_to_cam(cam, np.array([0.0, 0.0, 15.0]))
        above_views.append({"R_world_to_cam": R.tolist(), "t_world_to_cam_mm": t.tolist()})

    bounds_single = hypermesh_poses._compute_default_bounds_mm(above_views)
    assert bounds_single["min"][2] == 0.0
    assert bounds_single["max"][2] >= 80.0

    # Dual-pass with an inverted Pass B camera observing from below Z = 0 (C[2] < 0)
    cam_below = np.array([0.0, -200.0, -85.0], dtype=np.float64)
    R_b, t_b = _look_at_world_to_cam(cam_below, np.array([0.0, 0.0, 15.0]))
    dual_views = [*above_views, {"R_world_to_cam": R_b.tolist(), "t_world_to_cam_mm": t_b.tolist()}]
    bounds_dual = hypermesh_poses._compute_default_bounds_mm(dual_views)
    assert bounds_dual["min"][2] == -5.0


