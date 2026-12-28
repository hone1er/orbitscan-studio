# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & regression tests for Iteration 2 EXIF MakerNote stripping and turntable-orbit mask fill."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
from PIL import Image
import pytest

from backend import lens_calibration, platter_mask
from backend.recon_engine import stage_frame_for_recon


def _make_pose_at_turntable(
    R0: np.ndarray,
    cam0: np.ndarray,
    tt_deg: float,
    sign: float,
    K: np.ndarray,
    dist: np.ndarray,
    img_size: tuple[int, int] = (4032, 3024),
) -> Dict[str, Any]:
    R = R0 @ platter_mask._rot_z_deg(-sign * tt_deg)
    cam = (platter_mask._rot_z_deg(sign * tt_deg) @ cam0).reshape(3)
    t = (-R @ cam).reshape(3)
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = R
    T[:3, 3] = t
    return {
        "detected_markers": 10,
        "marker_ids": [100, 101, 102],
        "pose_valid": True,
        "T_mat_to_cam": T.tolist(),
        "K": K.tolist(),
        "dist_coeffs": dist.reshape(-1).tolist(),
        "image_size": list(img_size),
        "camera_center_mm": cam.tolist(),
        "distance_mm": float(np.linalg.norm(cam)),
        "mat_layout": "xl_450_platter",
    }


def test_preprocess_strips_makernote_and_gps_preserves_optics(tmp_path: Path) -> None:
    arr = np.full((120, 160, 3), (120, 130, 140), dtype=np.uint8)
    src = tmp_path / "shot.jpg"
    exif = Image.Exif()
    exif[274] = 6  # Non-upright orientation should normalize to 1
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x920A] = 6.765       # FocalLength
    exif_ifd[0xA405] = 24          # FocalLengthIn35mmFilm
    exif_ifd[0x927C] = b"Apple iOS\x00\x00\x01MM\x00\x01fake_makernote"
    gps_ifd = exif.get_ifd(0x8825)
    gps_ifd[1] = "N"
    Image.fromarray(arr).save(src, format="JPEG", quality=95, exif=exif.tobytes())

    dst = tmp_path / "clean.jpg"
    res = lens_calibration.preprocess_frame_single_pass(
        src,
        dst,
        max_dim=0,
        enhance_low_light=False,
        enhance_shadows=False,
        force_clean_jpeg=True,
    )
    assert res["written"] is True
    assert res["did_strip_makernote"] is True
    assert res["method"] == "single_pass_fused"

    with Image.open(dst) as im:
        out_exif = im.getexif()
        assert out_exif[274] == 1
        assert 0x8825 not in out_exif
        out_ifd = out_exif.get_ifd(0x8769)
        assert 0x927C not in out_ifd
        assert float(out_ifd[0x920A]) == pytest.approx(6.765, rel=1e-2)
        assert int(out_ifd[0xA405]) == 24
        assert int(out_ifd[0xA002]) == res["width"]
        assert int(out_ifd[0xA003]) == res["height"]


def test_stage_frame_for_recon_strip_apple_makernote_heic_suffix(tmp_path: Path) -> None:
    arr = np.full((100, 140, 3), (90, 110, 130), dtype=np.uint8)
    src = tmp_path / "frame_001.heic"
    exif = Image.Exif()
    exif[274] = 1
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x920A] = 6.765
    exif_ifd[0x927C] = b"Apple iOS\x00fake_imu"
    Image.fromarray(arr).save(src, format="JPEG", quality=95, exif=exif.tobytes())

    # Default False leaves HEIC staged directly via hardlink/copy without re-encoding
    stage_default = tmp_path / "stage_default"
    r_def = stage_frame_for_recon(
        src,
        stage_default,
        max_dim=0,
        enhance_low_light=False,
        enhance_shadows=False,
        strip_apple_makernote=False,
        stage_depth_sidecars=False,
    )
    assert r_def["staged_path"].suffix.lower() == ".heic"
    sig_def = json.loads((stage_default / ".stage_sig.json").read_text(encoding="utf-8"))
    assert "strip_apple_makernote" not in sig_def

    # Opt-in True re-encodes .heic -> clean .jpg even with enhance_shadows=False and max_dim=0
    stage_strip = tmp_path / "stage_strip"
    r_str = stage_frame_for_recon(
        src,
        stage_strip,
        max_dim=0,
        enhance_low_light=False,
        enhance_shadows=False,
        strip_apple_makernote=True,
        stage_depth_sidecars=False,
    )
    assert r_str["staged_path"].suffix.lower() == ".jpg"
    assert r_str["method"] == "single_pass_fused"
    sig_str = json.loads((stage_strip / ".stage_sig.json").read_text(encoding="utf-8"))
    assert sig_str["strip_apple_makernote"] is True
    with Image.open(r_str["staged_path"]) as im:
        out_ifd = im.getexif().get_ifd(0x8769)
        assert 0x927C not in out_ifd
        assert float(out_ifd[0x920A]) == pytest.approx(6.765, rel=1e-2)


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_orbit_fill_recovers_missing_frames_both_signs_and_generates_all_masks(tmp_path: Path, sign: float) -> None:
    K = np.array([[2855.0, 0.0, 2016.0], [0.0, 2855.0, 1512.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist = np.zeros(5, dtype=np.float64)
    cam0 = np.array([420.0 * math.cos(math.radians(18.0)), 0.0, 420.0 * math.sin(math.radians(18.0))], dtype=np.float64)
    # Camera looking inward from +X toward origin
    fwd = -cam0 / np.linalg.norm(cam0)
    up_w = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    right = np.cross(fwd, up_w)
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    R0 = np.vstack([right, down, fwd])

    angles = [0.0, 60.0, 120.0, 180.0, 240.0, 300.0]
    selected_frames: List[Dict[str, Any]] = []
    poses_by_filename: Dict[str, Dict[str, Any]] = {}
    staged_map: Dict[str, str] = {}
    missing_idx = {1, 4}
    for i, tt in enumerate(angles):
        fname = f"r1_{i:02d}.jpg"
        selected_frames.append({"filename": fname, "rig_pose": {"arm_deg": 18.0, "turntable_deg": tt}})
        staged_map[fname] = fname
        if i not in missing_idx:
            poses_by_filename[fname] = _make_pose_at_turntable(R0, cam0, tt, sign, K, dist)

    filled = platter_mask._fill_missing_ring_poses_by_turntable_orbit(
        selected_frames,
        poses_by_filename,
        K,
        dist,
        (4032, 3024),
        "xl_450_platter",
    )
    assert filled == 2

    for i in missing_idx:
        fname = f"r1_{i:02d}.jpg"
        gt = _make_pose_at_turntable(R0, cam0, angles[i], sign, K, dist)
        got = poses_by_filename[fname]
        assert got["pose_source"] == "turntable_orbit_fill"
        assert got["detected_markers"] == 0
        pos_err = float(np.linalg.norm(np.asarray(got["camera_center_mm"]) - np.asarray(gt["camera_center_mm"])))
        R_gt = np.asarray(gt["T_mat_to_cam"], dtype=np.float64)[:3, :3]
        R_got = np.asarray(got["T_mat_to_cam"], dtype=np.float64)[:3, :3]
        rot_err = math.degrees(math.acos(max(-1.0, min(1.0, (float(np.trace(R_gt.T @ R_got)) - 1.0) * 0.5))))
        assert pos_err < 0.1
        assert rot_err < 0.05

    mask_res = platter_mask.generate_platter_cylinder_masks(
        poses_by_filename,
        staged_map,
        tmp_path / "masks",
        preset_name="xl_450",
    )
    assert mask_res["ok"] is True
    assert mask_res["masks_written"] == 6


def test_orbit_fill_refuses_underdetermined_and_slipped_rings() -> None:
    K = np.array([[2855.0, 0.0, 2016.0], [0.0, 2855.0, 1512.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist = np.zeros(5, dtype=np.float64)
    cam0 = np.array([400.0, 0.0, 140.0], dtype=np.float64)
    R0 = np.eye(3, dtype=np.float64)

    # Case A: only 2 solved poses -> must refuse
    frames_2 = [
        {"filename": f"a_{i}.jpg", "rig_pose": {"arm_deg": 20.0, "turntable_deg": float(i * 90)}}
        for i in range(4)
    ]
    poses_2 = {
        "a_0.jpg": _make_pose_at_turntable(R0, cam0, 0.0, 1.0, K, dist),
        "a_1.jpg": _make_pose_at_turntable(R0, cam0, 90.0, 1.0, K, dist),
    }
    assert (
        platter_mask._fill_missing_ring_poses_by_turntable_orbit(
            frames_2, poses_2, K, dist, (4032, 3024), "xl_450_platter"
        )
        == 0
    )
    assert len(poses_2) == 2

    # Case B: 4 solved poses with severe turntable slip (> 8 mm median residual) -> must refuse
    frames_slip = [
        {"filename": f"s_{i}.jpg", "rig_pose": {"arm_deg": 20.0, "turntable_deg": float(i * 60)}}
        for i in range(5)
    ]
    poses_slip = {
        "s_0.jpg": _make_pose_at_turntable(R0, cam0, 0.0, 1.0, K, dist),
        "s_1.jpg": _make_pose_at_turntable(R0, cam0, 75.0, 1.0, K, dist),   # +15° slip
        "s_2.jpg": _make_pose_at_turntable(R0, cam0, 100.0, 1.0, K, dist),  # -20° slip
        "s_3.jpg": _make_pose_at_turntable(R0, cam0, 210.0, 1.0, K, dist),  # +30° slip
    }
    assert (
        platter_mask._fill_missing_ring_poses_by_turntable_orbit(
            frames_slip, poses_slip, K, dist, (4032, 3024), "xl_450_platter"
        )
        == 0
    )
    assert "s_4.jpg" not in poses_slip
