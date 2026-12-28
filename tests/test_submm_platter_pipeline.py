# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & regression tests for Iteration-1 sub-mm ArUco platter pipeline."""

from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path
from typing import Any, Dict, List

import cv2
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend import calibration_mat, lens_calibration, mesh_metrology, platter_mask, server
from backend.recon_engine import EngineCapabilities, resolve_recon_preset, stage_frame_for_recon


def _rot_xyz(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    Rx = np.array([[1, 0, 0], [0, math.cos(rx), -math.sin(rx)], [0, math.sin(rx), math.cos(rx)]], dtype=np.float64)
    Ry = np.array([[math.cos(ry), 0, math.sin(ry)], [0, 1, 0], [-math.sin(ry), 0, math.cos(ry)]], dtype=np.float64)
    Rz = np.array([[math.cos(rz), -math.sin(rz), 0], [math.sin(rz), math.cos(rz), 0], [0, 0, 1]], dtype=np.float64)
    return Rz @ Ry @ Rx


def _make_camera_look_at(cam_pos: np.ndarray, target: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Build OpenCV world-to-camera (R, t) looking from `cam_pos` toward `target`."""
    tgt = np.zeros(3, dtype=np.float64) if target is None else np.asarray(target, dtype=np.float64)
    fwd = tgt - cam_pos
    fwd /= np.linalg.norm(fwd)
    up_w = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if abs(float(np.dot(fwd, up_w))) > 0.98:
        up_w = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    right = np.cross(fwd, up_w)
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    R = np.vstack([right, down, fwd])
    t = -R @ cam_pos
    return R, t


def _render_synthetic_mat_view(
    layout: Dict[str, Any],
    K: np.ndarray,
    dist: np.ndarray,
    cam_pos: np.ndarray,
    img_w: int = 800,
    img_h: int = 600,
    *,
    inverted: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Render a crisp synthetic camera view of ArUco markers on a flat mat."""
    bg = 25 if inverted else 235
    canvas = np.full((img_h, img_w, 3), bg, dtype=np.uint8)
    R, t = _make_camera_look_at(cam_pos)
    rvec, _ = cv2.Rodrigues(R)
    aruco_dict = calibration_mat.get_aruco_dictionary(layout["dictionary"])

    for m in layout["markers"].values():
        mid = int(m["id"])
        corners_3d = np.asarray(m["corners_mm"], dtype=np.float64)
        cam_pts = (corners_3d @ R.T) + t[None, :]
        if np.any(cam_pts[:, 2] <= 20.0):
            continue
        proj, _ = cv2.projectPoints(corners_3d, rvec, t.reshape(3, 1), K, dist)
        dst = proj.reshape(4, 2).astype(np.float32)
        if np.any(dst[:, 0] < -40) or np.any(dst[:, 0] > img_w + 40) or np.any(dst[:, 1] < -40) or np.any(dst[:, 1] > img_h + 40):
            continue
        m_img = cv2.aruco.generateImageMarker(aruco_dict, mid, 64)
        if inverted:
            m_img = 255 - m_img
        m_rgb = cv2.cvtColor(m_img, cv2.COLOR_GRAY2RGB)
        src = np.array([[0, 0], [63, 0], [63, 63], [0, 63]], dtype=np.float32)
        H = cv2.getPerspectiveTransform(src, dst)
        warped = cv2.warpPerspective(m_rgb, H, (img_w, img_h), flags=cv2.INTER_NEAREST)
        mask = np.zeros((img_h, img_w), dtype=np.uint8)
        cv2.fillConvexPoly(mask, np.round(dst).astype(np.int32), 255)
        canvas[mask > 0] = warped[mask > 0]
    return canvas, R, t


# ---------------------------------------------------------------------------
# 1. lens_calibration.py & ingest_pipeline.py
# ---------------------------------------------------------------------------


def test_is_lens_profile_physically_valid_rejects_rational_blowup() -> None:
    corrupt_rational = {
        "image_width": 4032,
        "image_height": 3024,
        "K": [[2833.1, 0.0, 2020.6], [0.0, 2823.5, 1459.0], [0.0, 0.0, 1.0]],
        "dist_coeffs": [11.58, -160.98, -0.0058, 0.0009, 721.8, 11.15, -157.2, 706.5],
    }
    assert lens_calibration.is_lens_profile_physically_valid(corrupt_rational) is False

    non_finite = {
        "image_width": 4032,
        "image_height": 3024,
        "K": [[2855.0, 0.0, 2016.0], [0.0, 2855.0, 1512.0], [0.0, 0.0, 1.0]],
        "dist_coeffs": [0.1, float("nan"), 0.0, 0.0, 0.0],
    }
    assert lens_calibration.is_lens_profile_physically_valid(non_finite) is False

    valid_k123 = {
        "image_width": 4032,
        "image_height": 3024,
        "K": [[2853.1, 0.0, 2014.2], [0.0, 2853.1, 1527.8], [0.0, 0.0, 1.0]],
        "dist_coeffs": [0.127, -0.391, 0.0, 0.0, 0.320],
    }
    assert lens_calibration.is_lens_profile_physically_valid(valid_k123) is True


def test_calibrate_lens_avoids_rational_model_and_falls_back_fix_k3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout = calibration_mat.compute_mat_layout("standard")
    K_true = np.array([[620.0, 0.0, 400.0], [0.0, 620.0, 300.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    img_paths: List[Path] = []
    for i in range(12):
        az = math.radians(i * 30.0)
        el = math.radians(40.0 + 18.0 * (i % 2))
        cam = np.array([290 * math.cos(el) * math.cos(az), 290 * math.cos(el) * math.sin(az), 290 * math.sin(el)])
        img, _, _ = _render_synthetic_mat_view(layout, K_true, np.zeros((5, 1)), cam, 800, 600)
        p = tmp_path / f"cal_{i:02d}.png"
        Image.fromarray(img).save(p)
        img_paths.append(p)

    seen_flags: List[int] = []
    real_cal = cv2.calibrateCamera

    def _spy_cal(*args: Any, **kwargs: Any) -> Any:
        flags = int(kwargs.get("flags", 0))
        seen_flags.append(flags)
        assert (flags & cv2.CALIB_RATIONAL_MODEL) == 0
        if len(seen_flags) == 1:
            # Force blown-up k1 on first call to prove CALIB_FIX_K3 fallback triggers
            return (1.2, K_true.copy(), np.array([[3.5, 0.0, 0.0, 0.0, 0.0]]), [], [])
        return real_cal(*args, **kwargs)

    monkeypatch.setattr(cv2, "calibrateCamera", _spy_cal)
    prof = lens_calibration.calibrate_lens_from_mat_images(img_paths, "test_bounded", tmp_path / "cal", preset_name="standard")
    assert len(seen_flags) == 2
    assert (seen_flags[1] & cv2.CALIB_FIX_K3) != 0
    assert lens_calibration.is_lens_profile_physically_valid(prof) is True


def test_preprocess_shadow_lift_and_corrupt_profile_guard_preserve_exif(tmp_path: Path) -> None:
    arr = np.zeros((160, 200, 3), dtype=np.uint8)
    # Dark shadowed cavity band (left) and bright highlight/marker patch (right)
    arr[:, :100] = (55, 48, 22)
    arr[:, 100:] = (242, 240, 232)
    src = tmp_path / "src.jpg"
    im = Image.fromarray(arr)
    exif = Image.Exif()
    exif[274] = 1
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x920A] = 6.765  # FocalLength
    exif_ifd[0xA405] = 24     # FocalLengthIn35mmFilm
    im.save(src, format="JPEG", quality=98, exif=exif.tobytes())

    corrupt_profile = {
        "image_width": 200,
        "image_height": 160,
        "K": [[180.0, 0.0, 100.0], [0.0, 180.0, 80.0], [0.0, 0.0, 1.0]],
        "dist_coeffs": [11.58, -160.98, 0.0, 0.0, 721.8, 11.1, -157.2, 706.5],
    }
    dst = tmp_path / "dst.jpg"
    res = lens_calibration.preprocess_frame_single_pass(
        src,
        dst,
        lens_profile=corrupt_profile,
        max_dim=0,
        enhance_shadows=True,
    )
    assert res["written"] is True
    assert res["did_undistort"] is False
    assert res["did_shadow_lift"] is True

    with Image.open(dst) as out_im:
        assert out_im.size == (200, 160)
        out_arr = np.asarray(out_im)
        out_exif = out_im.getexif()
        assert out_exif[274] == 1
        out_ifd = out_exif.get_ifd(0x8769)
        assert float(out_ifd[0x920A]) == pytest.approx(6.765, rel=1e-2)
        assert int(out_ifd[0xA405]) == 24
        assert int(out_ifd[0xA002]) == 200
        assert int(out_ifd[0xA003]) == 160

    dark_before = float(arr[:, :100].mean())
    dark_after = float(out_arr[:, :100].mean())
    bright_before = float(arr[:, 100:].mean())
    bright_after = float(out_arr[:, 100:].mean())
    assert dark_after > dark_before + 10.0
    assert abs(bright_after - bright_before) < 4.0

    # Verify ingest_pipeline writes enhance_shadows into .stage_sig.json
    stage_dir = tmp_path / "stage"
    st = stage_frame_for_recon(src, stage_dir, enhance_shadows=True, stage_depth_sidecars=False)
    assert st["method"] == "single_pass_fused"
    sig = json.loads((stage_dir / ".stage_sig.json").read_text(encoding="utf-8"))
    assert sig["enhance_shadows"] is True


# ---------------------------------------------------------------------------
# 2. platter_mask.py
# ---------------------------------------------------------------------------


def test_joint_aruco_and_2tier_platter_cylinder_masks_plus_security(tmp_path: Path) -> None:
    layout = calibration_mat.compute_mat_layout("standard")
    K_true = np.array([[620.0, 0.0, 400.0], [0.0, 620.0, 300.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist_true = np.array([[0.12, -0.35, 0.0, 0.0, 0.25]], dtype=np.float64)

    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    frames_meta: List[Dict[str, Any]] = []
    staged_map: Dict[str, str] = {}
    for i in range(8):
        az = math.radians(i * 45.0)
        el = math.radians(38.0 if i % 2 == 0 else 58.0)
        cam = np.array([310 * math.cos(el) * math.cos(az), 310 * math.cos(el) * math.sin(az), 310 * math.sin(el)])
        img, _, _ = _render_synthetic_mat_view(layout, K_true, dist_true, cam, 800, 600)
        fname = f"frame_{i:02d}.png"
        Image.fromarray(img).save(frames_dir / fname)
        frames_meta.append({"id": f"f{i}", "filename": fname, "camera_meta": {}})
        staged_map[fname] = f"frame_{i:02d}.jpg"

    joint = platter_mask.solve_session_joint_aruco_poses(
        frames_meta,
        frames_dir,
        preset_name="standard",
        max_workers=2,
        max_detect_dim=800,
    )
    assert joint["ok"] is True
    assert joint["frames_used"] == 8
    assert joint["joint_rms_px"] < 2.5

    masks_dir = tmp_path / "masks"
    res = platter_mask.generate_platter_cylinder_masks(
        joint["poses_by_filename"],
        staged_map,
        masks_dir,
        preset_name="standard",
        mask_max_dim=400,
    )
    assert res["ok"] is True
    assert res["masks_written"] == 8
    sample_mask = np.asarray(Image.open(masks_dir / "frame_00.png"))
    assert sample_mask.dtype == np.uint8
    assert sample_mask.shape == (300, 400)
    assert set(np.unique(sample_mask).tolist()).issubset({0, 255})
    assert int(sample_mask[150, 200]) == 255  # Center part area preserved
    assert int(sample_mask[0, 0]) == 0        # Static outer room masked out

    # Behind-camera projection clipping (z_cam <= 20 mm) must never crash or wrap around
    R_bh = np.eye(3, dtype=np.float64)
    t_bh = np.array([0.0, 0.0, -50.0], dtype=np.float64)
    rvec_bh, _ = cv2.Rodrigues(R_bh)
    ring_behind = [np.array([[10.0, 0.0, 0.0], [-10.0, 0.0, 0.0], [0.0, 10.0, 0.0]], dtype=np.float64)]
    assert platter_mask._project_circle_hull(ring_behind, R_bh, t_bh, rvec_bh, K_true, dist_true, 400, 300) is None

    # Traversal staged_name must be rejected cleanly before extracting stem
    trav_dir = tmp_path / "trav_masks"
    trav_res = platter_mask.generate_platter_cylinder_masks(
        joint["poses_by_filename"],
        {"frame_00.png": "../../evil.jpg"},
        trav_dir,
        preset_name="standard",
        mask_max_dim=400,
    )
    assert trav_res["masks_written"] == 0
    assert not (trav_dir / "evil.png").exists()

    # Symlink refusal
    link_dir = tmp_path / "link_masks"
    os.symlink(masks_dir, link_dir)
    with pytest.raises(ValueError, match="symlink"):
        platter_mask.generate_platter_cylinder_masks(joint["poses_by_filename"], staged_map, link_dir)


# ---------------------------------------------------------------------------
# 3. mesh_metrology.py Stage-2 platter leveling + ortho lock + albedo crop
# ---------------------------------------------------------------------------


def _build_platter_and_hollow_shell_obj(
    out_obj: Path,
    layout: Dict[str, Any],
    *,
    s_rk: float,
    R_rk: np.ndarray,
    t_rk: np.ndarray,
    ortho_scale_bias: float = 0.97,
) -> tuple[Path, np.ndarray]:
    """Export textured OBJ with a black inverted-ArUco platter + bright yellow hollow cup."""
    tex_sz = 1024
    half_span = 265.0
    tex = np.full((tex_sz, tex_sz, 3), 24, dtype=np.uint8)  # dark black platter
    aruco_dict = calibration_mat.get_aruco_dictionary(layout["dictionary"])

    def _mm_to_px(x_mm: float, y_mm: float) -> tuple[int, int]:
        u = int(round((x_mm + half_span) / (2.0 * half_span) * (tex_sz - 1)))
        v = int(round((half_span - y_mm) / (2.0 * half_span) * (tex_sz - 1)))
        return u, v

    for m in layout["markers"].values():
        mid = int(m["id"])
        c_arr = np.asarray(m["corners_mm"], dtype=np.float64)
        pts_px = np.array([_mm_to_px(c[0], c[1]) for c in c_arr], dtype=np.float32)
        m_img = 255 - cv2.aruco.generateImageMarker(aruco_dict, mid, 64)
        m_rgb = cv2.cvtColor(m_img, cv2.COLOR_GRAY2RGB)
        src = np.array([[0, 0], [63, 0], [63, 63], [0, 63]], dtype=np.float32)
        H = cv2.getPerspectiveTransform(src, pts_px)
        warped = cv2.warpPerspective(m_rgb, H, (tex_sz, tex_sz), flags=cv2.INTER_NEAREST)
        mask = np.zeros((tex_sz, tex_sz), dtype=np.uint8)
        cv2.fillConvexPoly(mask, np.round(pts_px).astype(np.int32), 255)
        tex[mask > 0] = warped[mask > 0]

    # Put a bright yellow patch in bottom-left UV corner for the hollow cup walls
    tex[tex_sz - 64 :, :64] = (238, 210, 42)
    tex_path = out_obj.with_suffix(".png")
    mtl_path = out_obj.with_suffix(".mtl")
    Image.fromarray(tex).save(tex_path)
    mtl_path.write_text(f"newmtl mat0\nmap_Kd {tex_path.name}\n", encoding="utf-8")

    # Platter ring grid (-half_span..half_span, 24x24 quads -> 1152 faces) at Z=0
    grid_n = 24
    xs = np.linspace(-half_span, half_span, grid_n + 1)
    ys = np.linspace(-half_span, half_span, grid_n + 1)
    verts_list: List[np.ndarray] = []
    uv_list: List[np.ndarray] = []
    faces_list: List[tuple[int, int, int]] = []
    for _iy, yv in enumerate(ys):
        for _ix, xv in enumerate(xs):
            verts_list.append(np.array([xv, yv, 0.0], dtype=np.float64))
            uv_list.append(np.array([(xv + half_span) / (2.0 * half_span), (yv + half_span) / (2.0 * half_span)], dtype=np.float64))
    for iy in range(grid_n):
        for ix in range(grid_n):
            a = iy * (grid_n + 1) + ix
            b = a + 1
            c = a + (grid_n + 1) + 1
            d = a + (grid_n + 1)
            faces_list.append((a, b, c))
            faces_list.append((a, c, d))

    # Hollow yellow cylindrical shell (outer R=40, inner R=34, height=55 mm, open top!)
    n_seg = 24
    r_out, r_in, h_cup = 40.0, 34.0, 55.0
    ang = np.linspace(0.0, 2.0 * math.pi, n_seg, endpoint=False)
    base_v = len(verts_list)
    for r_val in (r_out, r_in):
        for z_val in (0.5, h_cup):
            for th in ang:
                verts_list.append(np.array([r_val * math.cos(th), r_val * math.sin(th), z_val], dtype=np.float64))
                uv_list.append(np.array([0.02, 0.02], dtype=np.float64))
    for i in range(n_seg):
        j = (i + 1) % n_seg
        ob_i, ob_j = base_v + i, base_v + j
        ot_i, ot_j = base_v + n_seg + i, base_v + n_seg + j
        ib_i, ib_j = base_v + 2 * n_seg + i, base_v + 2 * n_seg + j
        it_i, it_j = base_v + 3 * n_seg + i, base_v + 3 * n_seg + j
        # outer wall
        faces_list.append((ob_i, ob_j, ot_j))
        faces_list.append((ob_i, ot_j, ot_i))
        # inner wall (inward facing)
        faces_list.append((ib_i, it_j, ib_j))
        faces_list.append((ib_i, it_i, it_j))
        # top rim
        faces_list.append((ot_i, ot_j, it_j))
        faces_list.append((ot_i, it_j, it_i))
        # bottom rim
        faces_list.append((ob_i, ib_j, ob_j))
        faces_list.append((ob_i, ib_i, ib_j))

    v_mm = np.vstack(verts_list)
    # Apply subtle 1.5° platter tilt + 3% Sim(3) scale bias in mat frame, then map to RK space
    v_biased = (v_mm * ortho_scale_bias) @ _rot_xyz(1.5, -1.0, 0.0).T
    v_rk = ((v_biased - t_rk) @ R_rk) / s_rk
    uv_arr = np.vstack(uv_list)

    lines = [f"mtllib {mtl_path.name}", "usemtl mat0"]
    for vx, vy, vz in v_rk:
        lines.append(f"v {vx:.6f} {vy:.6f} {vz:.6f}")
    for u, v in uv_arr:
        lines.append(f"vt {u:.6f} {v:.6f}")
    for a, b, c in faces_list:
        lines.append(f"f {a + 1}/{a + 1} {b + 1}/{b + 1} {c + 1}/{c + 1}")
    out_obj.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_obj, v_mm


def test_stage2_platter_level_ortho_lock_and_albedo_crop(tmp_path: Path) -> None:
    layout = calibration_mat.compute_xl_platter_layout()
    s_true = 850.0
    R_true = _rot_xyz(12.0, -18.0, 40.0)
    t_true = np.array([10.0, -6.0, 4.0], dtype=np.float64)
    raw_obj = tmp_path / "platter_and_cup.obj"
    _build_platter_and_hollow_shell_obj(raw_obj, layout, s_rk=s_true, R_rk=R_true, t_rk=t_true, ortho_scale_bias=0.97)

    rk_poses: List[Dict[str, Any]] = []
    aruco_poses: Dict[str, Dict[str, Any]] = {}
    for i in range(10):
        az = math.radians(i * 36.0)
        el = math.radians(32.0 + 25.0 * (i % 2))
        cam_mm = np.array([430 * math.cos(el) * math.cos(az), 430 * math.cos(el) * math.sin(az), 430 * math.sin(el)])
        cam_rk = (R_true.T @ (cam_mm - t_true)) / s_true
        fname = f"shot_{i:02d}.jpg"
        rk_poses.append({"id": i, "filename": fname, "position": cam_rk.tolist(), "rotation_quat_xyzw": [0, 0, 0, 1]})
        aruco_poses[fname] = {"camera_center_mm": cam_mm.tolist()}
    rk_poses_path = tmp_path / "rk_poses.json"
    rk_poses_path.write_text(json.dumps({"poses": rk_poses}), encoding="utf-8")

    out_dir = tmp_path / "out"
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_obj,
        out_dir,
        preset_name="xl_450",
        z_crop_mm=0.45,
        rk_poses_path=rk_poses_path,
        frame_aruco_poses=aruco_poses,
        export_alt_formats=False,
    )
    assert report["calibrated"] is True
    assert report["calibration_method"] == "pose_direct_plus_ortho_aruco"
    ortho_ref = report["pose_direct_calibration"]["ortho_refinement"]
    assert ortho_ref["platter_leveled"] is True
    assert ortho_ref["ortho_applied"] is True
    assert ortho_ref["ortho_markers_found"] >= 20
    assert report["rms_error_mm"] is not None and report["rms_error_mm"] < 1.0
    assert report["platter_crop"]["albedo_aware"] is True
    assert report["platter_crop"]["color_delta_e"] > 40.0

    # Verify black platter removed & hollow cup dimensions recovered accurately (NOT solid filled!)
    m = trimesh.load(out_dir / "calibrated_part_mm.stl", force="mesh")
    assert m.extents[0] == pytest.approx(80.0, abs=1.5)
    assert m.extents[1] == pytest.approx(80.0, abs=1.5)
    assert m.extents[2] == pytest.approx(54.5, abs=1.5)
    solid_cyl_cm3 = math.pi * (40.0 ** 2) * 54.5 / 1000.0
    assert report["volume_cm3"] is not None and report["volume_cm3"] < 0.45 * solid_cyl_cm3


# ---------------------------------------------------------------------------
# 4. server.py & presets.py defaults + Contract W3-E preservation
# ---------------------------------------------------------------------------


def test_presets_and_16gb_raw_guard_preserve_w3e(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_RECON_MAX_IMAGE_DIM", raising=False)
    for pid in ("cad_precision", "extreme_multi", "dual_flip"):
        p = resolve_recon_preset(pid)
        assert p.detail == "raw"
        assert p.max_image_dim == 4032

    assert server._resolve_recon_max_image_dim("raw", 4032, host_ram_gb=16.0, frame_count=96, explicit=False) == 3600
    assert server._resolve_recon_max_image_dim("raw", 4032, host_ram_gb=16.0, frame_count=48, explicit=False) == 3600
    assert server._resolve_recon_max_image_dim("raw", 4032, host_ram_gb=24.0, frame_count=96, explicit=False) == 4032
    assert server._resolve_recon_max_image_dim("raw", 4032, host_ram_gb=16.0, frame_count=47, explicit=False) == 4032
    assert server._resolve_recon_max_image_dim("raw", 4032, host_ram_gb=16.0, frame_count=96, explicit=True) == 4032
    assert server._resolve_recon_max_image_dim("raw") == 0


def test_aruco_rig_launch_defaults_and_precomputed_masks_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = "scan_platter_defaults"
    sdir = tmp_path / sid
    fdir = sdir / "frames"
    fdir.mkdir(parents=True)
    frames: List[Dict[str, Any]] = []
    for i in range(12):
        fname = f"auto_{i:02d}.jpg"
        Image.new("RGB", (64, 48), (180, 170, 50)).save(fdir / fname)
        frames.append({
            "id": f"f{i}",
            "filename": fname,
            "depth_source": "lidar",
            "rig_pose": {"turntable_deg": float(i * 30), "arm_deg": 18.0 if i < 6 else 50.0},
            "analysis": {"verdict": "pass", "pose": {"detected_markers": 8, "pose_valid": True}},
        })
    sess = {"session_id": sid, "mat_preset": "xl_450", "frames": frames}
    (sdir / "session.json").write_text(json.dumps(sess), encoding="utf-8")

    captured: Dict[str, Any] = {}

    async def _fake_probe() -> EngineCapabilities:
        return EngineCapabilities(ready=True, abi=2, vision_masking=True, custom_detail_supported=True)

    def _fake_submit(**kwargs: Any) -> Any:
        captured["coro"] = kwargs["coro_factory"]
        class _Dummy:
            def add_done_callback(self, _cb: Any) -> None:
                pass
        return _Dummy()

    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *_a, **_kw: None)
    monkeypatch.setattr(server.hub, "probe_swift_engine_capabilities", _fake_probe)
    monkeypatch.setattr(server.hub, "broadcast", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(server.heavy_job_runner, "submit", _fake_submit)
    monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9000.0})

    async def _check_launch() -> None:
        server.hub.active_jobs.clear()
        job = await server._launch_reconstruction_job(sid, {}, preloaded_data=sess)
        assert job["detail"] == "full"
        assert job["max_image_dim"] == 2400
        assert job["ordering"] == "unordered"
        assert job["vision_mask"] is False
        assert job["object_masking"] is False
        assert job["background_blur_mask"] is True
        assert job["enhance_shadows"] is True
        assert job["use_lens_undistort"] is False
        assert job["use_depth_sidecars"] is False

    asyncio.run(_check_launch())

    # Verify explicit object_masking=True, background_blur_mask=False still passes
    # --precomputed-masks-dir and omits --use-depth-sidecars
    inv_log = tmp_path / "inv.jsonl"
    fake_bin = tmp_path / "fake-engine"
    fake_bin.write_text(
        f"""#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
with open({str(inv_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
out_dir = pathlib.Path(args[args.index("--output-dir") + 1])
(out_dir / "obj").mkdir(parents=True, exist_ok=True)
(out_dir / "obj" / "model.obj").write_text("v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n", encoding="utf-8")
print(json.dumps({{"event": "completed"}}), flush=True)
""",
        encoding="utf-8",
    )
    os.chmod(fake_bin, 0o755)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_bin)
    monkeypatch.setattr(
        server,
        "solve_session_joint_aruco_poses",
        lambda *_a, **_kw: {
            "ok": True,
            "joint_rms_px": 2.1,
            "poses_by_filename": {f["filename"]: {"pose_valid": True, "camera_center_mm": [0, 0, 300]} for f in frames},
        },
    )

    def _fake_gen_masks(_poses: Any, _map: Any, out_dir: Path, **_kw: Any) -> Dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "masks_dir": str(out_dir), "masks_written": 12, "expected_frames": 12, "median_fg_frac": 0.65, "elapsed_s": 0.1}

    monkeypatch.setattr(server, "generate_platter_cylinder_masks", _fake_gen_masks)
    monkeypatch.setattr(
        server,
        "calibrate_and_export_mesh",
        lambda *_a, **_kw: {"calibrated": True, "dimensions_mm": {"x": 80.0, "y": 80.0, "z": 50.0}, "outputs": {}},
    )

    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="raw",
            sensitivity="high",
            object_masking=True,
            vision_mask=False,
            enhance_low_light=False,
            enhance_shadows=True,
            use_lens_undistort=False,
            use_depth_sidecars=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=3600,
            detect_aruco_mat=True,
            ordering="unordered",
            engine_capabilities=EngineCapabilities(ready=True, abi=2, vision_masking=True, custom_detail_supported=True),
        )
    )
    calls = [json.loads(line) for line in inv_log.read_text(encoding="utf-8").splitlines() if line]
    assert len(calls) == 1
    cmd = calls[0]
    assert "--precomputed-masks-dir" in cmd
    assert "--use-depth-sidecars" not in cmd
    assert cmd[cmd.index("--ordering") + 1] == "unordered"
    assert cmd[cmd.index("--vision-mask") + 1] == "false"
