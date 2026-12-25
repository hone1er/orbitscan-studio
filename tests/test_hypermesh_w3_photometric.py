# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic Wave 3 unit tests for Track 3B-Geom:
Contract W3-C OpenCV LED directions (`led_mask_to_dir_cam`), backward-compatible
`rig_poses.json` v1 photometric/TrueDepth extensions & symlink security, matte/chrome
sphere LED calibration, and 4-LED synthetic Lambertian normal recovery (< 1° error).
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

from backend import hypermesh_poses, mesh_metrology, photometric_stereo


def _look_at_w2c(cam_pos: np.ndarray, target: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    z_c = target - cam_pos
    z_c /= np.linalg.norm(z_c)
    x_c = np.cross(z_c, np.array([0.0, 0.0, 1.0]))
    x_c /= np.linalg.norm(x_c)
    y_c = np.cross(z_c, x_c)
    y_c /= np.linalg.norm(y_c)
    R = np.vstack([x_c, y_c, z_c])
    t = -(R @ cam_pos)
    return R, t


def test_led_mask_to_dir_cam_signs_unit_norm_and_validation() -> None:
    """Contract W3-C OpenCV LED direction signs, unit norm, combinations, and strict validation."""
    r, d = 100.0, 300.0
    hyp = math.hypot(r, d)
    sin_t = r / hyp
    cos_t = d / hyp

    top = hypermesh_poses.led_mask_to_dir_cam(1, ring_radius_mm=r, working_dist_mm=d)
    right = hypermesh_poses.led_mask_to_dir_cam(2, ring_radius_mm=r, working_dist_mm=d)
    bot = hypermesh_poses.led_mask_to_dir_cam(4, ring_radius_mm=r, working_dist_mm=d)
    left = hypermesh_poses.led_mask_to_dir_cam(8, ring_radius_mm=r, working_dist_mm=d)

    np.testing.assert_allclose(top, [0.0, -sin_t, -cos_t], atol=1e-7)
    np.testing.assert_allclose(right, [+sin_t, 0.0, -cos_t], atol=1e-7)
    np.testing.assert_allclose(bot, [0.0, +sin_t, -cos_t], atol=1e-7)
    np.testing.assert_allclose(left, [-sin_t, 0.0, -cos_t], atol=1e-7)

    for v in (top, right, bot, left):
        assert abs(float(np.linalg.norm(v)) - 1.0) < 1e-6
        assert v[2] < 0.0

    # Multi-LED masks: Top+Right (3) points (+X, -Y, -Z); All-4 (15) points straight [0, 0, -1]
    tr_vec = hypermesh_poses.led_mask_to_dir_cam(3, ring_radius_mm=r, working_dist_mm=d)
    assert tr_vec[0] > 0.0 and tr_vec[1] < 0.0 and tr_vec[2] < 0.0
    assert abs(float(np.linalg.norm(tr_vec)) - 1.0) < 1e-6
    all4 = hypermesh_poses.led_mask_to_dir_cam(15, ring_radius_mm=r, working_dist_mm=d)
    np.testing.assert_allclose(all4, [0.0, 0.0, -1.0], atol=1e-7)

    # Strict validation rejects 0, out-of-range, bool, and non-positive/non-finite geometry
    for bad_mask in (0, -1, 16, 255, True, False, "1", None):
        with pytest.raises(ValueError):
            hypermesh_poses.led_mask_to_dir_cam(bad_mask)  # type: ignore[arg-type]

    for bad_r, bad_d in ((0.0, 300.0), (-10.0, 300.0), (100.0, 0.0), (float("nan"), 300.0), (100.0, float("inf"))):
        with pytest.raises(ValueError):
            hypermesh_poses.led_mask_to_dir_cam(1, ring_radius_mm=bad_r, working_dist_mm=bad_d)


def test_rig_poses_v1_w3c_extensions_auto_led_dir_and_security(tmp_path: Path) -> None:
    """rig_poses.json v1 preserves schema_version=1, auto-derives led_dir_cam, and rejects unsafe paths/fields."""
    in_dir = tmp_path / "scan_ws"
    (in_dir / "normals").mkdir(parents=True)
    (in_dir / "depth").mkdir(parents=True)

    for name in ("shot_0.png", "shot_1.png", "shot_legacy.png"):
        Image.fromarray(np.full((64, 96, 3), 120, dtype=np.uint8)).save(in_dir / name)
    (in_dir / "normals" / "shot_0.bin").write_bytes(b"\x00" * 64)
    (in_dir / "depth" / "shot_0.bin").write_bytes(b"\x00" * 64)

    R, t = _look_at_w2c(np.array([240.0, 0.0, 120.0]), np.array([0.0, 0.0, 20.0]))
    K = [[120.0, 0.0, 48.0], [0.0, 120.0, 32.0], [0.0, 0.0, 1.0]]
    base_pose = {"width": 96, "height": 64, "K": K, "R_world_to_cam": R.tolist(), "t_world_to_cam_mm": t.tolist()}

    frames: List[Dict[str, Any]] = [
        {
            "id": 0,
            "image_path": "shot_0.png",
            "depth_bin_path": "depth/shot_0.bin",
            "depth_width": 16,
            "depth_height": 12,
            "depth_source": "TrueDepth",
            "normal_bin_path": "normals/shot_0.bin",
            "ps_group_id": "ring0_stop00",
            "led_mask": 2,  # Right -> auto-derived led_dir_cam
            **base_pose,
        },
        {
            "id": 1,
            "image_path": "shot_1.png",
            "depth_source": "lidar",
            "ps_group_id": "ring0_stop00",
            "led_mask": 4,
            "led_dir_cam": [0.0, 0.5, -0.8660254],  # Explicit calibrated vector overrides geometric default
            **base_pose,
        },
        {
            "id": 2,
            "image_path": "shot_legacy.png",  # Legacy v1 frame without W3-C fields
            **base_pose,
        },
    ]

    out_json = tmp_path / "rig_poses.json"
    manifest = hypermesh_poses.build_hypermesh_poses_manifest(
        frames,
        in_dir,
        out_json,
        led_ring_radius_mm=100.0,
        led_working_dist_mm=300.0,
    )
    assert manifest["schema_version"] == 1
    assert json.loads(out_json.read_text(encoding="utf-8")) == manifest

    v0, v1, v2 = manifest["views"]
    expected_right = hypermesh_poses.led_mask_to_dir_cam(2, 100.0, 300.0)
    assert v0["ps_group_id"] == "ring0_stop00"
    assert v0["led_mask"] == 2
    np.testing.assert_allclose(v0["led_dir_cam"], expected_right, atol=1e-5)
    assert v0["depth_source"] == "truedepth"
    assert v0["normal_bin_path"] == "normals/shot_0.bin"

    # Explicit led_dir_cam preserved alongside led_mask
    assert v1["led_mask"] == 4
    np.testing.assert_allclose(v1["led_dir_cam"], [0.0, 0.5, -0.8660254], atol=1e-5)
    assert v1["depth_source"] == "lidar"
    assert v1["normal_bin_path"] is None

    # Backward-compatible legacy v1 frame emits None for all W3-C nullable keys
    assert v2["ps_group_id"] is None
    assert v2["led_mask"] is None
    assert v2["led_dir_cam"] is None
    assert v2["depth_source"] is None
    assert v2["normal_bin_path"] is None

    # Security & allowlist checks
    sym_norm = in_dir / "normals" / "sym.bin"
    sym_norm.symlink_to(in_dir / "normals" / "shot_0.bin")
    with pytest.raises(ValueError, match="symlink"):
        hypermesh_poses.build_hypermesh_poses_manifest(
            [{**frames[2], "normal_bin_path": "normals/sym.bin"}], in_dir, out_json
        )
    with pytest.raises(ValueError, match="traversal|invalid|Unsafe"):
        hypermesh_poses.build_hypermesh_poses_manifest(
            [{**frames[2], "normal_bin_path": "../escape.bin"}], in_dir, out_json
        )
    with pytest.raises(ValueError, match="depth_source"):
        hypermesh_poses.build_hypermesh_poses_manifest(
            [{**frames[2], "depth_source": "radar"}], in_dir, out_json
        )
    with pytest.raises(ValueError, match="led_mask"):
        hypermesh_poses.build_hypermesh_poses_manifest(
            [{**frames[2], "led_mask": 0}], in_dir, out_json
        )


def test_calibrate_led_directions_from_matte_and_chrome_sphere() -> None:
    """calibrate_led_directions_from_sphere recovers 4 LED vectors < 1° on both matte and chrome spheres."""
    H, W = 256, 256
    cx, cy, rad = 128.0, 128.0, 96.0
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float64)
    nx = (xx - cx) / rad
    ny = (yy - cy) / rad
    r2 = nx * nx + ny * ny
    in_sphere = r2 < 0.995
    nz = np.where(in_sphere, -np.sqrt(np.maximum(1.0 - r2, 0.0)), 0.0)
    N = np.stack([nx, ny, nz], axis=-1)

    # Asymmetric tilted real-world LED directions in OpenCV camera coordinates (lz < 0)
    true_dirs = [
        np.array([0.04, -0.34, -0.93957], dtype=np.float64),
        np.array([0.36, 0.02, -0.93274], dtype=np.float64),
        np.array([-0.03, 0.31, -0.95026], dtype=np.float64),
        np.array([-0.33, -0.05, -0.94265], dtype=np.float64),
    ]
    true_dirs = [v / np.linalg.norm(v) for v in true_dirs]
    masks = [1, 2, 4, 8]

    # 1. Matte Lambertian sphere images (float linear intensity + realistic albedo)
    matte_imgs: List[np.ndarray] = []
    for l_vec in true_dirs:
        shade = np.where(in_sphere, np.maximum(0.0, np.einsum("hwj,j->hw", N, l_vec)) * 0.82, 0.0)
        srgb = np.clip(np.power(np.clip(shade, 0.0, 1.0), 1.0 / 2.2) * 255.0, 0, 255).astype(np.uint8)
        matte_imgs.append(np.stack([srgb, srgb, srgb], axis=-1))

    res_matte = mesh_metrology.calibrate_led_directions_from_sphere(
        matte_imgs, (cx, cy), rad, mode="matte", led_masks=masks
    )
    assert res_matte["mode"] == "matte"
    assert res_matte["led_count"] == 4
    assert res_matte["mean_residual"] < 0.02
    assert set(res_matte["led_directions_by_mask"].keys()) == {"1", "2", "4", "8"}
    for est, gt in zip(res_matte["led_directions_cam"], true_dirs, strict=True):
        est_v = np.asarray(est, dtype=np.float64)
        assert abs(float(np.linalg.norm(est_v)) - 1.0) < 1e-6
        ang_deg = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(est_v, gt))))))
        assert ang_deg < 0.5, f"Matte sphere LED error {ang_deg:.3f} deg >= 0.5 deg"

    # 2. Chrome specular highlight sphere images (sharp Blinn-Phong lobe around half-vector h = norm(l + v))
    v_cam = np.array([0.0, 0.0, -1.0], dtype=np.float64)
    chrome_imgs: List[np.ndarray] = []
    for l_vec in true_dirs:
        h_vec = l_vec + v_cam
        h_vec /= np.linalg.norm(h_vec)
        ndoth = np.maximum(0.0, np.einsum("hwj,j->hw", N, h_vec))
        spec = np.where(in_sphere, np.power(ndoth, 400.0), 0.0)
        chrome_imgs.append(spec.astype(np.float32))

    res_chrome = mesh_metrology.calibrate_led_directions_from_sphere(
        chrome_imgs, (cx, cy), rad, mode="chrome", led_masks=masks
    )
    assert res_chrome["mode"] == "chrome"
    for est, gt in zip(res_chrome["led_directions_cam"], true_dirs, strict=True):
        est_v = np.asarray(est, dtype=np.float64)
        assert abs(float(np.linalg.norm(est_v)) - 1.0) < 1e-6
        ang_deg = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(est_v, gt))))))
        assert ang_deg < 1.0, f"Chrome sphere LED error {ang_deg:.3f} deg >= 1.0 deg"

    # Validation guards
    with pytest.raises(ValueError, match="mode"):
        mesh_metrology.calibrate_led_directions_from_sphere(matte_imgs, (cx, cy), rad, mode="glossy")
    with pytest.raises(ValueError, match="at least 3"):
        mesh_metrology.calibrate_led_directions_from_sphere(matte_imgs[:2], (cx, cy), rad)
    with pytest.raises(ValueError, match="Invalid sphere"):
        mesh_metrology.calibrate_led_directions_from_sphere(matte_imgs, (cx, cy), 0.0)


def test_4led_synthetic_lambertian_normal_recovery_sub_1deg() -> None:
    """End-to-end 4-LED OpenCV W3-C light directions recover smooth PLA normals to < 1.0°."""
    H, W = 128, 128
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float64)
    u = (xx - W * 0.5) / (W * 0.5)
    v = (yy - H * 0.5) / (H * 0.5)

    # Smooth curved dome + beveled cheek in OpenCV camera frame (+X right, +Y down, normals point -Z)
    nx_cv = 0.35 * u
    ny_cv = 0.30 * v
    nz_cv = -np.sqrt(np.clip(1.0 - nx_cv * nx_cv - ny_cv * ny_cv, 0.25, 1.0))
    N_cv_true = np.stack([nx_cv, ny_cv, nz_cv], axis=-1)
    N_cv_true /= np.linalg.norm(N_cv_true, axis=-1, keepdims=True)

    # W3-C OpenCV LED directions for masks 1, 2, 4, 8
    L_cv = np.array(
        [hypermesh_poses.led_mask_to_dir_cam(m, 100.0, 300.0) for m in (1, 2, 4, 8)],
        dtype=np.float64,
    )

    # Render 4 Lambertian uint8 sRGB images (uniform smooth yellow PLA albedo)
    pla_albedo_lin = np.array([0.85, 0.72, 0.16], dtype=np.float64)
    imgs_rgb: List[np.ndarray] = []
    for k in range(4):
        ndotl = np.maximum(0.0, np.einsum("hwj,j->hw", N_cv_true, L_cv[k]))
        lin = np.clip(ndotl[:, :, None] * pla_albedo_lin[None, None, :], 0.0, 1.0)
        srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1.0 / 2.4) - 0.055)
        imgs_rgb.append(np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8))

    # Map OpenCV camera frame (+X right, +Y down, +Z forward) -> photometric_stereo tangent frame (+X right, +Y up, +Z toward cam)
    cv_to_tan = np.diag([1.0, -1.0, -1.0])
    L_tan = (L_cv @ cv_to_tan).astype(np.float32)
    N_tan_est, _, _, stats = photometric_stereo.solve_photometric_stereo(imgs_rgb, light_dirs=L_tan)
    N_cv_est = N_tan_est.astype(np.float64) @ cv_to_tan

    dots = np.clip(np.sum(N_cv_est * N_cv_true, axis=-1), -1.0, 1.0)
    ang_err_deg = np.degrees(np.arccos(dots))
    mean_err = float(np.mean(ang_err_deg))
    p95_err = float(np.percentile(ang_err_deg, 95))
    assert stats["mean_lambertian_residual"] < 0.01
    assert mean_err < 0.5, f"Expected <0.5 deg mean normal error, got {mean_err:.3f} deg"
    assert p95_err < 1.0, f"Expected <1.0 deg P95 normal error, got {p95_err:.3f} deg"


def test_calibrate_and_export_mesh_preserves_truedepth_and_ps_metadata(tmp_path: Path) -> None:
    """calibrate_and_export_mesh cleanly preserves TrueDepth & PS metadata in metrology_report.json."""
    box = trimesh.creation.box((40.0, 30.0, 20.0))
    box.apply_translation([0.0, 0.0, 10.0])
    raw_stl = tmp_path / "hm_ps.stl"
    box.export(raw_stl)

    ps_meta = {"enabled": True, "led_count": 4, "ps_groups": 12, "normal_guided": True}
    rep = mesh_metrology.calibrate_and_export_mesh(
        raw_stl,
        tmp_path / "out_fast",
        export_alt_formats=False,
        already_calibrated_mm=True,
        depth_source="TrueDepth",
        photometric_stereo_meta=ps_meta,
    )
    assert rep["depth_source"] == "truedepth"
    assert rep["photometric_stereo"] == ps_meta
    disk_rep = json.loads((tmp_path / "out_fast" / "metrology_report.json").read_text(encoding="utf-8"))
    assert disk_rep["depth_source"] == "truedepth"
    assert disk_rep["photometric_stereo"] == ps_meta

    with pytest.raises(ValueError, match="depth_source"):
        mesh_metrology.calibrate_and_export_mesh(
            raw_stl,
            tmp_path / "out_bad",
            already_calibrated_mm=True,
            depth_source="unknown_sensor",
        )
