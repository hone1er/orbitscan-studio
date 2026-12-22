# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Comprehensive automated verification for OrbitScan Studio's 6 High-Precision Pro upgrades:
  1. Multi-plane focus stacking (`backend.focus_stack`)
  2. ArUco-mat camera intrinsics & radial distortion calibration + undistortion (`backend.lens_calibration`)
  3. 4-LED Photometric Stereo normal map, diffuse albedo, & Frankot-Chellappa relief (`backend.photometric_stereo`)
  4. Dual-pass flip & Trimmed SVD ICP + manifold3d CSG stitching (`backend.dual_pass_stitch`)
  5. Scan-to-Print CAD cleanup: Taubin denoising, plane snapping, metric hole re-boring (`backend.cad_cleanup`)
  6. Local COLMAP Metrology Pro seeded SQLite database builder (`backend.metrology_pro_engine`)
  7. End-to-end FastAPI Pro endpoints (`/api/rig/leds`, `/calibrate-lens`, `/upload-focus-bracket`,
     `/photometric-stereo`, `/cad-cleanup`, `/stitch-flip`, `/api/system`).
"""

from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import cv2
import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

from backend.cad_cleanup import cleanup_scan_for_cad_print, detect_vertical_metric_holes
from backend.calibration_mat import render_mat_png
from backend.dual_pass_stitch import stitch_dual_pass_meshes
from backend.focus_stack import focus_stack_images
from backend.lens_calibration import calibrate_lens_from_mat_images, undistort_image_with_profile
from backend.metrology_pro_engine import check_metrology_pro_tools, write_colmap_seeded_database
from backend.photometric_stereo import default_4led_light_matrix, solve_photometric_stereo
from backend.server import SCANS_DIR, app


def _make_m3d_box(sx: float, sy: float, sz: float, center: bool = False) -> m3d.Manifold:
    return m3d.Manifold.cube([sx, sy, sz], center=center)


def _make_m3d_cyl(height: float, radius: float, segs: int = 48) -> m3d.Manifold:
    try:
        return m3d.Manifold.cylinder(height, radius, radius, segs)
    except TypeError:
        return m3d.Manifold.cylinder(height=height, radius_low=radius, radius_high=radius, circular_segments=segs)


def _mf_to_trimesh(mf: m3d.Manifold) -> trimesh.Trimesh:
    mm = mf.to_mesh()
    return trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=False,
    )


def _render_distorted_mat_view(
    mat_rgb: np.ndarray,
    layout: dict,
    rvec: np.ndarray,
    tvec: np.ndarray,
    K: np.ndarray,
    dist: np.ndarray,
    out_size: tuple[int, int] = (960, 720),
) -> np.ndarray:
    """Synthesize a perspective + radially distorted camera view of the calibration mat."""
    w_out, h_out = out_size
    mat_h, mat_w = mat_rgb.shape[:2]
    mat_size_mm = float(layout["outer_border_mm"])
    px_per_mm = mat_w / mat_size_mm

    # Project pixel grid back onto Z=0 mat plane via inverse distorted ray casting
    u, v = np.meshgrid(np.arange(w_out, dtype=np.float32), np.arange(h_out, dtype=np.float32))
    pts = np.stack([u, v], axis=-1).reshape(-1, 1, 2)
    undist_norm = cv2.undistortPoints(pts, K, dist).reshape(-1, 2)
    rays_cam = np.concatenate([undist_norm, np.ones((len(undist_norm), 1), dtype=np.float64)], axis=1)

    # OpenCV camera looks down at mat (+Z into scene, +Y down on screen => rotate Rx(180°) from world +Z up!)
    R_tilt, _ = cv2.Rodrigues(rvec)
    R_base = np.diag([1.0, -1.0, -1.0])
    R = R_tilt @ R_base
    R_inv = R.T
    cam_pos = -(R_inv @ tvec.reshape(3))
    rays_world = (rays_cam @ R_inv.T)

    # Intersect Z = 0 plane
    t_hit = -cam_pos[2] / np.where(np.abs(rays_world[:, 2]) < 1e-8, 1e-8, rays_world[:, 2])
    hit_x = cam_pos[0] + t_hit * rays_world[:, 0]
    hit_y = cam_pos[1] + t_hit * rays_world[:, 1]

    # Mat coordinates: X in [-mat_size/2, +mat_size/2], Y in [+mat_size/2, -mat_size/2] (top-down image)
    map_x = ((hit_x + mat_size_mm / 2.0) * px_per_mm).reshape(h_out, w_out).astype(np.float32)
    map_y = ((mat_size_mm / 2.0 - hit_y) * px_per_mm).reshape(h_out, w_out).astype(np.float32)

    warped = cv2.remap(
        mat_rgb,
        map_x,
        map_y,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(40, 40, 45),
    )
    return warped


def test_focus_stacking_beats_single_blurred_planes():
    """Fuse near-sharp and far-sharp halves and verify all-in-focus sharpness gain."""
    h, w = 256, 384
    yy, xx = np.mgrid[0:h, 0:w]
    # High-frequency checkerboard + rings texture across entire frame
    pattern = (((xx // 8 + yy // 8) % 2) * 190 + 35).astype(np.uint8)
    sharp_full = np.stack([pattern, np.roll(pattern, 2, axis=1), pattern], axis=-1)
    blurred_full = cv2.GaussianBlur(sharp_full, (19, 19), 5.0)

    # Plane 0 sharp on left half, blurred on right; Plane 1 blurred on left, sharp on right
    plane0 = sharp_full.copy()
    plane0[:, w // 2 :] = blurred_full[:, w // 2 :]

    plane1 = sharp_full.copy()
    plane1[:, : w // 2] = blurred_full[:, : w // 2]

    stacked, stats = focus_stack_images([plane0, plane1], align=False)
    assert stacked.shape == sharp_full.shape
    assert stats["input_count"] == 2
    assert stats["sharpness_gain"] > 1.35, f"Expected significant sharpness gain, got {stats}"

    # Verify both left and right halves are crisp in the stacked composite!
    left_var = cv2.Laplacian(cv2.cvtColor(stacked[:, : w // 2 - 12], cv2.COLOR_RGB2GRAY), cv2.CV_64F).var()
    right_var = cv2.Laplacian(cv2.cvtColor(stacked[:, w // 2 + 12 :], cv2.COLOR_RGB2GRAY), cv2.CV_64F).var()
    assert left_var > 800.0 and right_var > 800.0


def test_lens_calibration_recovers_intrinsics_and_distortion(tmp_path: Path):
    """Calibrate synthetic radially distorted ArUco mat views and verify <1.5 px RMS & accurate k1."""
    mat_rgb, layout = render_mat_png(preset_name="standard", dpi=200)

    w, h = 960, 720
    K_true = np.array([[860.0, 0.0, w / 2.0], [0.0, 860.0, h / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist_true = np.array([-0.16, 0.04, 0.0, 0.0, 0.0], dtype=np.float64)

    poses = [
        (np.array([0.35, 0.10, 0.05]), np.array([0.0, 0.0, 320.0])),
        (np.array([-0.32, 0.22, 0.40]), np.array([10.0, -5.0, 310.0])),
        (np.array([0.28, -0.30, -0.35]), np.array([-12.0, 8.0, 330.0])),
        (np.array([-0.25, -0.24, 0.85]), np.array([6.0, 10.0, 315.0])),
        (np.array([0.42, 0.18, -0.75]), np.array([-8.0, -10.0, 340.0])),
        (np.array([0.12, -0.38, 1.10]), np.array([5.0, 4.0, 305.0])),
    ]
    img_paths = []
    for i, (rv, tv) in enumerate(poses):
        view = _render_distorted_mat_view(mat_rgb, layout, rv, tv, K_true, dist_true, (w, h))
        p = tmp_path / f"view_{i:02d}.jpg"
        Image.fromarray(view).save(p, quality=96)
        img_paths.append(p)

    profile = calibrate_lens_from_mat_images(img_paths, "test_iphone17pro", tmp_path / "calibs", preset_name="standard")
    assert profile["frames_used"] >= 5
    assert profile["rms_reproj_px"] < 1.5
    assert abs(profile["fx"] - 860.0) < 45.0
    assert profile["dist_coeffs"][0] < -0.08  # Recovered negative barrel distortion k1

    undist_out = undistort_image_with_profile(img_paths[0], profile, tmp_path / "undist_00.jpg")
    assert undist_out.exists()
    assert Image.open(undist_out).size == (w, h)


def test_photometric_stereo_recovers_hemisphere_normals_with_specular_outlier():
    """Solve 4-LED synthetic hemisphere normals even with an injected specular glare highlight."""
    h, w = 160, 160
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
    cx, cy, R_px = w / 2.0, h / 2.0, 56.0
    nx = (xx - cx) / R_px
    ny = -(yy - cy) / R_px
    r2 = nx * nx + ny * ny
    inside = r2 < 0.72  # Stay inside lit interior where nz >= 0.53
    nz = np.sqrt(np.clip(1.0 - r2, 0.01, 1.0))
    N_gt = np.stack([nx, ny, nz], axis=-1)
    N_gt[~inside] = np.array([0.0, 0.0, 1.0])
    N_gt /= np.linalg.norm(N_gt, axis=-1, keepdims=True)

    L = default_4led_light_matrix(38.0)
    albedo_lin = np.array([0.65, 0.72, 0.78], dtype=np.float64)
    imgs = []
    for k in range(4):
        lam = np.clip(np.einsum("j,hwj->hw", L[k], N_gt), 0.0, 1.0)
        lin = lam[:, :, None] * albedo_lin[None, None, :]
        # Inject bright specular hotspot into LED 0 only to test robust outlier rejection!
        if k == 0:
            lin[60:72, 72:84, :] = 1.0
        srgb = np.where(lin <= 0.0031308, 12.92 * lin, 1.055 * np.power(np.clip(lin, 0.0, 1.0), 1.0 / 2.4) - 0.055)
        imgs.append(np.clip(srgb * 255.0, 0, 255).astype(np.uint8))

    N_est, albedo_u8, height_rel, stats = solve_photometric_stereo(imgs, ring_angle_deg=38.0)
    assert albedo_u8.shape == (h, w, 3)
    assert height_rel.shape == (h, w)
    assert stats["lights_used"] == 4

    dots = np.clip(np.sum(N_est[inside] * N_gt[inside], axis=-1), -1.0, 1.0)
    ang_err_deg = np.rad2deg(np.arccos(dots))
    mean_err = float(np.mean(ang_err_deg))
    assert mean_err < 3.0, f"Expected <3° normal error on hemisphere, got {mean_err:.2f}°"

    # Also verify non-4 LED counts (3 and 5 lights) + mismatched image dimensions work without crashing
    n3, alb3, h3, st3 = solve_photometric_stereo(imgs[:3], ring_angle_deg=38.0)
    assert st3["lights_used"] == 3 and n3.shape == (h, w, 3) and alb3.shape == (h, w, 3) and h3.shape == (h, w)
    resized_extra = cv2.resize(imgs[0], (w // 2, h // 2))
    n5, alb5, h5, st5 = solve_photometric_stereo([*imgs, resized_extra], ring_angle_deg=38.0)
    assert st5["lights_used"] == 5 and n5.shape == (h, w, 3)


def test_dual_pass_flip_stitch_recovers_alignment_and_exports_watertight(tmp_path: Path):
    """Verify Pass B flipped 180° + arbitrary 37° yaw + offset aligns to Pass A <0.25mm RMS & unions watertight."""
    # Asymmetric stepped L-bracket solid so orientation is unambiguous!
    base = _make_m3d_box(40.0, 24.0, 14.0).translate([-20.0, -12.0, 0.0])
    tower = _make_m3d_box(14.0, 14.0, 12.0).translate([4.0, -4.0, 12.0])
    boss = _make_m3d_cyl(6.0, 5.0, 32).translate([-11.0, 5.0, 13.0])
    full_part = m3d.Manifold.batch_boolean([base, tower, boss], m3d.OpType.Add)

    mesh_a = _mf_to_trimesh(full_part)
    # Create Pass B as the same solid flipped 180° around X, rotated 37° around Z, and translated!
    mesh_b = mesh_a.copy()
    T_flip = trimesh.transformations.rotation_matrix(np.deg2rad(180.0), [1, 0, 0])
    T_yaw = trimesh.transformations.rotation_matrix(np.deg2rad(37.0), [0, 0, 1])
    mesh_b.apply_transform(T_yaw @ T_flip)
    mesh_b.apply_translation([8.5, -5.2, 22.0])

    pa = tmp_path / "pass_a.stl"
    pb = tmp_path / "pass_b.stl"
    out = tmp_path / "stitched.stl"
    mesh_a.export(str(pa))
    mesh_b.export(str(pb))

    report = stitch_dual_pass_meshes(pa, pb, out, flip_pass_b=True)
    assert out.exists()
    assert report["icp_rms_mm"] < 0.25, f"ICP RMS too high: {report}"
    assert report["is_watertight"] is True
    assert report["merge_method"] == "manifold3d_boolean_union"
    assert report["merge_mode"] == "auto"
    assert report["scale_factor"] == 1.0
    assert report["connected_components"] == 1
    assert report["stray_components_removed"] == 0
    assert report["p90_error_mm"] < 0.6
    assert abs(report["dimensions_mm"]["x"] - 40.0) < 0.4
    assert abs(report["dimensions_mm"]["y"] - 24.0) < 0.4
    assert abs(report["dimensions_mm"]["z"] - 24.0) < 0.4

    with pytest.raises(ValueError, match="merge_mode"):
        stitch_dual_pass_meshes(pa, pb, out, merge_mode="invalid_mode")


def test_dual_pass_stitch_recovers_90_deg_side_flip(tmp_path: Path):
    """Verify expanded SO(3) + PCA search recovers a 90° side-flip + arbitrary yaw."""
    base = _make_m3d_box(40.0, 24.0, 14.0).translate([-20.0, -12.0, 0.0])
    tower = _make_m3d_box(14.0, 14.0, 12.0).translate([4.0, -4.0, 12.0])
    boss = _make_m3d_cyl(6.0, 5.0, 32).translate([-11.0, 5.0, 13.0])
    full_part = m3d.Manifold.batch_boolean([base, tower, boss], m3d.OpType.Add)

    mesh_a = _mf_to_trimesh(full_part)
    mesh_b = mesh_a.copy()
    T_side = trimesh.transformations.rotation_matrix(np.deg2rad(90.0), [0, 1, 0])
    T_yaw = trimesh.transformations.rotation_matrix(np.deg2rad(53.0), [0, 0, 1])
    mesh_b.apply_transform(T_yaw @ T_side)
    mesh_b.apply_translation([11.0, -7.5, 25.0])

    pa = tmp_path / "pass_a_side.stl"
    pb = tmp_path / "pass_b_side.stl"
    out = tmp_path / "stitched_side.stl"
    mesh_a.export(str(pa))
    mesh_b.export(str(pb))

    report = stitch_dual_pass_meshes(pa, pb, out, flip_pass_b=True)
    assert out.exists()
    assert report["icp_rms_mm"] < 0.25, f"90° side-flip ICP RMS too high: {report}"
    assert report["p90_error_mm"] < 0.6, f"90° side-flip P90 too high: {report}"
    assert report["is_watertight"] is True
    assert report["merge_method"] == "manifold3d_boolean_union"
    assert report["connected_components"] == 1
    assert report["best_init_mode"]
    assert abs(report["dimensions_mm"]["x"] - 40.0) < 0.5
    assert abs(report["dimensions_mm"]["y"] - 24.0) < 0.5
    assert abs(report["dimensions_mm"]["z"] - 24.0) < 0.5


def test_dual_pass_stitch_allow_scale_recovers_6pct_mismatch(tmp_path: Path):
    """Verify bounded Umeyama Sim(3) (`allow_scale=True`) recovers a 6% scale mismatch."""
    base = _make_m3d_box(40.0, 24.0, 14.0).translate([-20.0, -12.0, 0.0])
    tower = _make_m3d_box(14.0, 14.0, 12.0).translate([4.0, -4.0, 12.0])
    boss = _make_m3d_cyl(6.0, 5.0, 32).translate([-11.0, 5.0, 13.0])
    full_part = m3d.Manifold.batch_boolean([base, tower, boss], m3d.OpType.Add)

    mesh_a = _mf_to_trimesh(full_part)
    mesh_b = mesh_a.copy()
    mesh_b.apply_scale(1.06)
    T_flip = trimesh.transformations.rotation_matrix(np.deg2rad(180.0), [1, 0, 0])
    T_yaw = trimesh.transformations.rotation_matrix(np.deg2rad(41.0), [0, 0, 1])
    mesh_b.apply_transform(T_yaw @ T_flip)
    mesh_b.apply_translation([-6.0, 9.0, 26.0])

    pa = tmp_path / "pass_a_scale.stl"
    pb = tmp_path / "pass_b_scale.stl"
    out = tmp_path / "stitched_scale.stl"
    mesh_a.export(str(pa))
    mesh_b.export(str(pb))

    report = stitch_dual_pass_meshes(pa, pb, out, flip_pass_b=True, allow_scale=True)
    expected_scale = 1.0 / 1.06
    assert out.exists()
    assert abs(report["scale_factor"] - expected_scale) < 0.015, (
        f"Expected scale ~{expected_scale:.4f}, got {report['scale_factor']}"
    )
    assert report["icp_rms_mm"] < 0.25, f"Scaled ICP RMS too high: {report}"
    assert report["is_watertight"] is True
    assert report["connected_components"] == 1
    assert abs(report["dimensions_mm"]["x"] - 40.0) < 0.5
    assert abs(report["dimensions_mm"]["y"] - 24.0) < 0.5
    assert abs(report["dimensions_mm"]["z"] - 24.0) < 0.5


def test_dual_pass_stitch_suppresses_occluded_bottom_bulges_and_stray_shells(tmp_path: Path):
    """
    Pass A & Pass B each carry a 6 mm occluded resting-bottom bulge on opposite
    ends (naive union would be 40 mm tall vs 28 mm true height). Auto Screened
    Poisson blend must suppress both blobs and yield 1 watertight component with
    0 stray shells; stray-shell cleanup must also drop floating micro-shells.
    """
    body = _make_m3d_box(44.0, 28.0, 28.0).translate([-22.0, -14.0, 0.0])
    side_lug = _make_m3d_box(8.0, 14.0, 16.0).translate([20.0, -12.0, 6.0])
    side_boss = _make_m3d_cyl(6.0, 4.5, 32).rotate([90.0, 0.0, 0.0]).translate([-8.0, -13.0, 17.0])
    true_part = m3d.Manifold.batch_boolean([body, side_lug, side_boss], m3d.OpType.Add)

    # Pass A: resting on Z=0 with a 6 mm occluded bottom bulge extending to Z=-6
    bulge_a = _make_m3d_box(36.0, 20.0, 7.0).translate([-18.0, -10.0, -6.0])
    mesh_a = _mf_to_trimesh(true_part + bulge_a)
    mesh_a.apply_translation([0.0, 0.0, -float(mesh_a.bounds[0][2])])  # Z in [0, 34]

    # Pass B: flipped 180° around X so original top rests on turntable, with its own 6 mm bulge
    flipped_true = _mf_to_trimesh(true_part)
    flipped_true.apply_transform(trimesh.transformations.rotation_matrix(np.deg2rad(180.0), [1, 0, 0]))
    flipped_true.apply_translation([0.0, 0.0, -float(flipped_true.bounds[0][2])])  # Z in [0, 28]
    mf_b_base = m3d.Manifold(
        m3d.Mesh(
            vert_properties=np.ascontiguousarray(flipped_true.vertices, dtype=np.float32),
            tri_verts=np.ascontiguousarray(flipped_true.faces, dtype=np.uint32),
        )
    )
    bulge_b = _make_m3d_box(36.0, 20.0, 7.0).translate([-18.0, -10.0, -6.0])
    mesh_b = _mf_to_trimesh(mf_b_base + bulge_b)
    mesh_b.apply_transform(trimesh.transformations.rotation_matrix(np.deg2rad(29.0), [0, 0, 1]))
    mesh_b.apply_translation([7.0, -4.0, -float(mesh_b.bounds[0][2])])  # Z in [0, 34]

    pa = tmp_path / "pass_a_bulge.stl"
    pb = tmp_path / "pass_b_bulge.stl"
    out = tmp_path / "stitched_poisson.stl"
    mesh_a.export(str(pa))
    mesh_b.export(str(pb))

    report = stitch_dual_pass_meshes(pa, pb, out, flip_pass_b=True, merge_mode="auto")
    assert out.exists()
    assert report["merge_method"] == "screened_poisson_blend", f"Expected Poisson blend: {report}"
    assert report["is_watertight"] is True
    assert report["connected_components"] == 1
    assert report["p90_error_mm"] >= 0.6
    # True part height is 28 mm (naive union keeping both 6 mm bulges would be 40 mm!)
    assert 26.8 <= report["dimensions_mm"]["z"] <= 29.5, (
        f"Expected both 6 mm bottom bulges suppressed (~28 mm Z), got {report['dimensions_mm']}"
    )
    reloaded = trimesh.load(str(out), force="mesh")
    assert len(reloaded.split(only_watertight=False)) == 1

    # Also verify stray micro-shell removal on union mode
    speck = _mf_to_trimesh(_make_m3d_box(1.2, 1.2, 1.2).translate([60.0, 40.0, 10.0]))
    clean_a = _mf_to_trimesh(true_part)
    clean_b_with_speck = trimesh.util.concatenate([clean_a.copy(), speck])
    pa_s = tmp_path / "clean_a.stl"
    pb_s = tmp_path / "clean_b_speck.stl"
    out_s = tmp_path / "stitched_no_speck.stl"
    clean_a.export(str(pa_s))
    clean_b_with_speck.export(str(pb_s))

    rep_s = stitch_dual_pass_meshes(pa_s, pb_s, out_s, flip_pass_b=False, merge_mode="union")
    assert rep_s["stray_components_removed"] >= 1
    assert rep_s["connected_components"] == 1
    assert rep_s["is_watertight"] is True


def test_cad_cleanup_denoises_snaps_planes_and_rebores_metric_m3_hole(tmp_path: Path):
    """Verify Taubin denoising preserves volume, snaps planes, and re-bores an undersized Ø3.05mm bore to Ø3.20mm M3."""
    plate = _make_m3d_box(36.0, 26.0, 10.0).translate([-18.0, -13.0, 0.0])
    # Slightly undersized scanned M3 hole (Ø3.04 mm instead of Ø3.20 mm)
    jagged_hole = _make_m3d_cyl(14.0, 1.52, 24).translate([6.0, 2.0, -2.0])
    part = plate - jagged_hole
    mesh = _mf_to_trimesh(part)

    # Subdivide + add slight scan noise (±0.08 mm)
    mesh = mesh.subdivide()
    rng = np.random.default_rng(7)
    mesh.vertices = mesh.vertices + rng.normal(0.0, 0.04, size=mesh.vertices.shape)

    in_stl = tmp_path / "noisy_part.stl"
    out_stl = tmp_path / "clean_part.stl"
    mesh.export(str(in_stl))

    report = cleanup_scan_for_cad_print(in_stl, out_stl, taubin_iterations=5, rebore_metric_holes=True)
    assert out_stl.exists()
    assert report["is_watertight"] is True
    assert len(report["planes_snapped"]) >= 2
    assert report["holes_rebored"] == 1
    assert report["holes_detected"][0]["metric_spec"] == "M3"
    assert report["holes_detected"][0]["target_diameter_mm"] == 3.2
    assert abs(report["volume_change_pct"]) < 2.0

    # Re-detect holes on cleaned mesh and confirm diameter is now exact Ø3.20 mm!
    reloaded = trimesh.load(str(out_stl), force="mesh")
    holes_after = detect_vertical_metric_holes(reloaded)
    assert len(holes_after) == 1
    assert abs(holes_after[0]["measured_diameter_mm"] - 3.20) < 0.08


def test_colmap_seeded_database_builder(tmp_path: Path):
    """Verify COLMAP Metrology Pro writes a valid SQLite database seeded with OPENCV intrinsics & pose priors."""
    tools = check_metrology_pro_tools()
    assert "colmap_available" in tools

    db_path = tmp_path / "database.db"
    lens_profile = {
        "image_width": 4032,
        "image_height": 3024,
        "K": [[3210.0, 0.0, 2016.0], [0.0, 3210.0, 1512.0], [0.0, 0.0, 1.0]],
        "dist_coeffs": [-0.12, 0.03, 0.001, -0.001, 0.0],
    }
    priors = {
        "shot_001.jpg": {"R": np.eye(3), "t": np.array([0.0, 0.0, 0.25])},
    }
    info = write_colmap_seeded_database(
        db_path,
        ["shot_001.jpg", "shot_002.jpg"],
        lens_profile=lens_profile,
        pose_priors=priors,
    )
    assert db_path.exists()
    assert info["prior_focal_length"] is True
    assert info["seeded_pose_priors"] == 1

    conn = sqlite3.connect(str(db_path))
    cams = conn.execute("SELECT model, width, height, prior_focal_length FROM cameras").fetchall()
    imgs = conn.execute("SELECT name, prior_qw, prior_tz FROM images ORDER BY image_id").fetchall()
    conn.close()
    assert cams == [(4, 4032, 3024, 1)]
    assert imgs[0][0] == "shot_001.jpg" and abs(imgs[0][1] - 1.0) < 1e-6 and abs(imgs[0][2] - 0.25) < 1e-6
    assert imgs[1][0] == "shot_002.jpg" and imgs[1][1] is None


def test_fastapi_pro_tools_endpoints_end_to_end():
    """Verify all new FastAPI High-Precision Pro endpoints work end-to-end."""
    with TestClient(app) as client:
        # 1. /api/system exposes metrology_pro & lens_profiles
        sys_res = client.get("/api/system")
        assert sys_res.status_code == 200
        sys_data = sys_res.json()
        assert "metrology_pro" in sys_data
        assert "lens_profiles" in sys_data

        # 2. ESP32 Simulator + 4-LED ring control
        r_conn = client.post("/api/rig/connect", json={"url": "mock://simulator"})
        assert r_conn.status_code == 200
        r_led = client.post("/api/rig/leds", json={"index": 2})
        assert r_led.status_code == 200
        assert r_led.json()["led_mask"] == 4  # 1 << 2
        r_all = client.post("/api/rig/leds", json={"all": True})
        assert r_all.status_code == 200
        assert r_all.json()["led_mask"] == 15

        # 3. Create Pass A & Pass B sessions
        sa = client.post("/api/sessions", json={"name": "ProTest Pass A", "mat_preset": "standard"}).json()["id"]
        sb = client.post("/api/sessions", json={"name": "ProTest Pass B", "mat_preset": "standard"}).json()["id"]

        # 4. Upload 2-plane focus bracket
        def _img_bytes(arr: np.ndarray) -> bytes:
            buf = io.BytesIO()
            Image.fromarray(arr).save(buf, format="JPEG", quality=92)
            return buf.getvalue()

        h, w = 160, 224
        yy, xx = np.mgrid[0:h, 0:w]
        pat = (((xx // 8 + yy // 8) % 2) * 180 + 40).astype(np.uint8)
        sharp = np.stack([pat, pat, pat], axis=-1)
        blur = cv2.GaussianBlur(sharp, (15, 15), 4.0)
        p0 = sharp.copy()
        p0[:, w // 2 :] = blur[:, w // 2 :]
        p1 = sharp.copy()
        p1[:, : w // 2] = blur[:, : w // 2]

        fs_res = client.post(
            f"/api/sessions/{sa}/upload-focus-bracket",
            data={"camera_role": "single", "align": "false"},
            files=[
                ("files", ("near.jpg", _img_bytes(p0), "image/jpeg")),
                ("files", ("far.jpg", _img_bytes(p1), "image/jpeg")),
            ],
        )
        assert fs_res.status_code == 200
        fs_data = fs_res.json()
        assert fs_data["is_focus_stacked"] is True
        assert fs_data["focus_stack"]["sharpness_gain"] > 1.2

        # 5. Photometric stereo 4-LED endpoint
        led_img = np.full((96, 96, 3), 140, dtype=np.uint8)
        ps_res = client.post(
            f"/api/sessions/{sa}/photometric-stereo",
            data={"ring_angle_deg": "38.0"},
            files=[("files", (f"led_{k}.jpg", _img_bytes(led_img), "image/jpeg")) for k in range(4)],
        )
        assert ps_res.status_code == 200
        ps_data = ps_res.json()
        assert ps_data["lights_used"] == 4
        assert client.get(ps_data["urls"]["normals"]).status_code == 200
        assert client.get(ps_data["urls"]["albedo"]).status_code == 200

        # 6. Seed calibrated_part_mm.stl in Pass A & flipped Pass B, then test CAD Cleanup & Dual-Pass Stitch!
        plate = _make_m3d_box(32.0, 22.0, 10.0).translate([-16.0, -11.0, 0.0])
        hole = _make_m3d_cyl(14.0, 1.54, 24).translate([5.0, 0.0, -2.0])
        mesh_a = _mf_to_trimesh(plate - hole)
        mesh_b = mesh_a.copy()
        mesh_b.apply_transform(trimesh.transformations.rotation_matrix(np.deg2rad(180.0), [1, 0, 0]))
        mesh_b.apply_translation([2.0, -1.0, 12.0])

        (SCANS_DIR / sa / "output").mkdir(parents=True, exist_ok=True)
        (SCANS_DIR / sb / "output").mkdir(parents=True, exist_ok=True)
        mesh_a.export(str(SCANS_DIR / sa / "output" / "calibrated_part_mm.stl"))
        mesh_b.export(str(SCANS_DIR / sb / "output" / "calibrated_part_mm.stl"))

        cc_res = client.post(
            f"/api/sessions/{sa}/cad-cleanup",
            json={"taubin_iterations": 4, "rebore_metric_holes": True},
        )
        assert cc_res.status_code == 200
        cc_data = cc_res.json()
        assert cc_data["holes_rebored"] == 1
        assert cc_data["is_watertight"] is True
        assert client.get(cc_data["download_url"]).status_code == 200

        st_res = client.post(f"/api/sessions/{sa}/stitch-flip", json={"flip_session_id": sb, "flip_pass_b": True})
        assert st_res.status_code == 200
        st_data = st_res.json()
        assert st_data["icp_rms_mm"] < 0.25
        assert st_data["is_watertight"] is True
        assert client.get(st_data["download_url"]).status_code == 200

        # Cleanup test sessions & disconnect sim rig
        client.post("/api/rig/disconnect")
        import shutil
        shutil.rmtree(SCANS_DIR / sa, ignore_errors=True)
        shutil.rmtree(SCANS_DIR / sb, ignore_errors=True)
