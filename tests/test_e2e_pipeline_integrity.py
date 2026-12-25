# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end pipeline integrity tests covering real-world scan regressions.

Verifies the 6 failure modes uncovered by the RackMac 192-shot bare-platter forensic audit:
1. EXIF preservation (Make/Model/FocalLength/FocalLengthIn35mmFilm/Orientation=1) through
   `preprocess_frame_single_pass` and `stage_frame_for_recon` (CLAHE-enhanced AND untouched).
2. Stage cache invalidation when `max_dim` / `lens_profile` / `enhance_low_light` change.
3. Smooth-part edge-aware sharpness gate (`sharpness_edge_p95`) keeping sharp smooth parts
   while still rejecting genuinely blurred photos.
4. Turntable-safe RealityKit retry ladder (rig sessions NEVER fall back to unmasked tracking;
   handheld sessions still allow unmasked fallback).
5. Masked-part protection (`preserve_y_up=True` skips support-plane removal and keeps faces).
6. `parse_engine_capabilities` honoring `vision_masking_supported`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend.lens_calibration import preprocess_frame_single_pass
from backend.mesh_metrology import calibrate_and_export_mesh
from backend.recon_engine.contracts import parse_engine_capabilities
from backend.recon_engine.ingest_pipeline import stage_frame_for_recon
import backend.server as server
from backend.vision_pipeline import analyze_frame


def _make_exif_bytes() -> bytes:
    ex = Image.Exif()
    ex[271] = "Apple"
    ex[272] = "iPhone 17 Pro"
    ex[274] = 6  # Portrait orientation (must reset to 1 on rewritten upright JPEG)
    exif_ifd = ex.get_ifd(0x8769)
    exif_ifd[37386] = 6.765
    exif_ifd[41989] = 24
    return ex.tobytes()


def test_exif_preserved_through_single_pass_and_noop_hardlink(tmp_path: Path) -> None:
    # 1. Dim image (triggers LAB-CLAHE write)
    dim_arr = np.full((600, 800, 3), 45, dtype=np.uint8)
    dim_arr[150:450, 200:600] = (90, 80, 30)
    dim_src = tmp_path / "dim_photo.jpg"
    Image.fromarray(dim_arr).save(dim_src, format="JPEG", quality=95, exif=_make_exif_bytes())

    dim_out = tmp_path / "dim_out.jpg"
    info_dim = preprocess_frame_single_pass(
        dim_src,
        dim_out,
        lens_profile=None,
        max_dim=0,
        enhance_low_light=True,
    )
    assert info_dim["did_enhance"] is True
    assert info_dim["written"] is True
    with Image.open(dim_out) as im_check:
        ex_out = im_check.getexif()
        assert ex_out.get(271) == "Apple"
        assert ex_out.get(272) == "iPhone 17 Pro"
        assert ex_out.get(274) == 1
        sub_out = ex_out.get_ifd(0x8769)
        assert abs(float(sub_out.get(37386)) - 6.765) < 0.01
        assert int(sub_out.get(41989)) == 24

    # 2. Bright image (no undistort, no resize, no enhance -> must skip redundant JPEG encode)
    bright_arr = np.full((600, 800, 3), 180, dtype=np.uint8)
    bright_src = tmp_path / "bright_photo.jpg"
    Image.fromarray(bright_arr).save(bright_src, format="JPEG", quality=95, exif=_make_exif_bytes())

    bright_out = tmp_path / "bright_out.jpg"
    info_bright = preprocess_frame_single_pass(
        bright_src,
        bright_out,
        lens_profile=None,
        max_dim=0,
        enhance_low_light=True,
    )
    assert info_bright["written"] is False
    assert info_bright["method"] == "noop_unmodified"
    assert not bright_out.exists()

    stage_dir = tmp_path / "stage"
    st_bright = stage_frame_for_recon(
        bright_src,
        stage_dir,
        lens_profile=None,
        max_dim=0,
        enhance_low_light=True,
        frame_maybe_dim=True,
    )
    assert st_bright["turned_upright"] is False
    assert st_bright["staged_path"].read_bytes() == bright_src.read_bytes()


def test_stage_cache_invalidates_when_max_dim_changes(tmp_path: Path) -> None:
    arr = np.full((1200, 1600, 3), 60, dtype=np.uint8)
    arr[300:900, 400:1200] = (100, 85, 25)
    src = tmp_path / "frame_001.jpg"
    Image.fromarray(arr).save(src, format="JPEG", quality=95, exif=_make_exif_bytes())

    stage_dir = tmp_path / "recon_input"
    st_small = stage_frame_for_recon(
        src,
        stage_dir,
        lens_profile=None,
        max_dim=640,
        enhance_low_light=True,
        frame_maybe_dim=True,
    )
    assert st_small["skipped_already_staged"] is False
    with Image.open(st_small["staged_path"]) as im_small:
        assert max(im_small.size) == 640

    # Switching from 640 -> 0 (native raw) MUST invalidate stale 640px cache
    st_raw = stage_frame_for_recon(
        src,
        stage_dir,
        lens_profile=None,
        max_dim=0,
        enhance_low_light=True,
        frame_maybe_dim=True,
    )
    assert st_raw["skipped_already_staged"] is False
    with Image.open(st_raw["staged_path"]) as im_raw:
        # Source EXIF Orientation=6 is properly transposed upright to 1200x1600 at native res
        assert im_raw.size == (1200, 1600)
        assert im_raw.getexif().get(274) == 1


def test_smooth_part_edge_sharpness_keeps_crisp_part_and_rejects_blur(tmp_path: Path) -> None:
    # Crisp smooth solid-yellow part on dark uniform background (low global variance, high edge p95)
    sharp = np.full((768, 1024, 3), 24, dtype=np.uint8)
    cv2.rectangle(sharp, (310, 190), (710, 570), (235, 200, 35), -1)
    cv2.circle(sharp, (510, 380), 90, (24, 24, 24), -1)
    sharp_path = tmp_path / "smooth_sharp.png"
    Image.fromarray(sharp).save(sharp_path)

    res_sharp = analyze_frame(sharp_path)
    assert "sharpness_edge_p95" in res_sharp["quality"]
    assert res_sharp["quality"]["sharpness_edge_p95"] >= 110.0
    assert res_sharp["verdict"] != "reject"

    # Heavily Gaussian-blurred copy MUST still be rejected
    blur = cv2.GaussianBlur(sharp, (31, 31), sigmaX=9.0)
    blur_path = tmp_path / "smooth_blur.png"
    Image.fromarray(blur).save(blur_path)

    res_blur = analyze_frame(blur_path)
    assert res_blur["verdict"] == "reject"


def test_legacy_smooth_part_false_reject_rescue_predicate() -> None:
    legacy_smooth = {
        "analysis": {
            "verdict": "reject",
            "quality": {"sharpness_global": 28.5, "sharpness_center": 42.0},
        }
    }
    legacy_blur = {
        "analysis": {
            "verdict": "reject",
            "quality": {"sharpness_global": 9.0, "sharpness_center": 11.0},
        }
    }
    new_gate_reject = {
        "analysis": {
            "verdict": "reject",
            "quality": {"sharpness_global": 28.5, "sharpness_center": 42.0, "sharpness_edge_p95": 40.0},
        }
    }
    assert server._is_smooth_part_false_reject(legacy_smooth) is True
    assert server._is_smooth_part_false_reject(legacy_blur) is False
    assert server._is_smooth_part_false_reject(new_gate_reject) is False


def test_turntable_retry_ladder_never_drops_masking_on_rig_sessions() -> None:
    rig_plan = server._build_realitykit_attempt_plan(
        object_masking=True,
        vision_mask=False,
        ordering="sequential",
        sensitivity="high",
        detect_aruco_mat=False,
        vision_masking_supported=True,
        is_rig_turntable=True,
    )
    assert [(a[0], a[1], a[2]) for a in rig_plan] == [
        (True, False, "sequential"),
        (True, False, "unordered"),
        (True, True, "unordered"),
    ]
    assert all(a[0] is True for a in rig_plan), "Rig turntable must NEVER fall back to unmasked"

    handheld_plan = server._build_realitykit_attempt_plan(
        object_masking=True,
        vision_mask=False,
        ordering="sequential",
        sensitivity="high",
        detect_aruco_mat=False,
        vision_masking_supported=True,
        is_rig_turntable=False,
    )
    assert handheld_plan[-1][0] is False
    assert handheld_plan[-1][1] is False


def test_masked_part_skips_support_plane_removal_and_keeps_faces(tmp_path: Path) -> None:
    # Single connected flat-bottomed flanged solid sitting on Y=0 (RealityKit Y-up).
    # Without `allow_support_plane_removal=False`, the wide flat flange triggers floor removal.
    import manifold3d as m3d

    body_m = m3d.Manifold.cube([0.10, 0.08, 0.10], center=True).translate([0.0, 0.05, 0.0])
    flange_m = m3d.Manifold.cube([0.20, 0.01, 0.20], center=True).translate([0.0, 0.005, 0.0])
    solid_m = (body_m + flange_m).to_mesh()
    mesh = trimesh.Trimesh(vertices=np.asarray(solid_m.vert_properties), faces=np.asarray(solid_m.tri_verts), process=True)
    mesh_path = tmp_path / "masked_part.obj"
    mesh.export(mesh_path)
    orig_faces = len(mesh.faces)

    out_dir = tmp_path / "out"
    report: dict[str, Any] = calibrate_and_export_mesh(
        mesh_path,
        out_dir,
        detect_aruco_mat=False,
        preserve_y_up=True,
    )
    assert report["handheld_extraction"]["support_plane_removed"] is False
    assert report["triangle_count"] >= int(0.98 * orig_faces)


def test_parse_engine_capabilities_recognizes_vision_masking_supported() -> None:
    raw = {
        "event": "check",
        "ok": True,
        "supported": True,
        "abi": 2,
        "vision_masking_supported": True,
        "hypermesh_metal_supported": True,
    }
    caps = parse_engine_capabilities(json.loads(json.dumps(raw)))
    assert caps.ready is True
    assert caps.abi == 2
    assert caps.vision_masking is True
    assert caps.hypermesh_metal_supported is True


def test_stage_sig_symlink_inside_stage_dir_is_unlinked_without_clobbering_target(tmp_path: Path) -> None:
    arr = np.full((240, 320, 3), 180, dtype=np.uint8)
    src = tmp_path / "src_frame.jpg"
    Image.fromarray(arr).save(src, format="JPEG", quality=95)

    stage_dir = tmp_path / "recon_input"
    stage_dir.mkdir(parents=True)
    precious = stage_dir / "precious.jpg"
    sentinel = b"SENTINEL_KEEP_UNTOUCHED"
    precious.write_bytes(sentinel)

    sig_link = stage_dir / ".stage_sig.json"
    sig_link.symlink_to(precious)

    stage_frame_for_recon(
        src,
        stage_dir,
        lens_profile=None,
        max_dim=0,
        enhance_low_light=False,
        frame_maybe_dim=False,
    )

    assert precious.read_bytes() == sentinel
    assert sig_link.is_file() and not sig_link.is_symlink()
    assert json.loads(sig_link.read_text(encoding="utf-8"))["max_dim"] == 0


def test_filter_handheld_frame_outliers_preserves_rescued_smooth_yellow_session() -> None:
    """Reproduces the 192-frame hobbit-light session: 91 pass/warn + 100 legacy smooth false-rejects + 1 blur."""
    from backend.vision_pipeline import filter_handheld_frame_outliers

    frames = [
        {
            "id": f"pass_{i:03d}",
            "analysis": {
                "verdict": "pass" if i % 2 == 0 else "warn",
                "quality": {"sharpness_global": 42.0 + (i % 15), "sharpness_center": 65.0, "mean_luma": 135.0},
            },
        }
        for i in range(91)
    ]
    frames.extend(
        {
            "id": f"smooth_{i:03d}",
            "analysis": {
                "verdict": "reject",
                "quality": {
                    "sharpness_global": 20.0 + (i % 14),
                    "sharpness_center": 30.0 + (i % 35),
                    "mean_luma": 138.0,
                },
            },
        }
        for i in range(100)
    )
    frames.append(
        {
            "id": "real_blur_001",
            "analysis": {
                "verdict": "reject",
                "quality": {"sharpness_global": 8.0, "sharpness_center": 10.0, "mean_luma": 130.0},
            },
        }
    )

    selected = [f for f in frames if f["analysis"]["verdict"] != "reject"]
    rescued_ids: set[str] = set()
    for f in frames:
        if f["analysis"]["verdict"] == "reject" and server._is_smooth_part_false_reject(f):
            selected.append(f)
            rescued_ids.add(f["id"])
    assert len(rescued_ids) == 100
    assert len(selected) == 191

    kept, dropped = filter_handheld_frame_outliers(selected, min_keep=12, rescued_ids=rescued_ids)
    kept_ids = {f["id"] for f in kept}
    assert len(kept) == 191
    assert len(dropped) == 0
    assert "real_blur_001" not in kept_ids


def test_calibrated_edge_p95_accepts_smooth_yellow_62_and_rejects_sigma3_blur(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empirical threshold check: edge_p95=62 passes while sigma=3.5 blur & edge_p95=40 reject."""
    from backend import vision_pipeline as vp

    # Smooth solid-yellow frame with subtle crisp edge -> force edge_p95 in 60..95 range via monkeypatch
    dummy = np.full((384, 512, 3), 120, dtype=np.uint8)
    dummy_path = tmp_path / "dummy.png"
    Image.fromarray(dummy).save(dummy_path)

    monkeypatch.setattr(
        vp,
        "compute_quality_metrics",
        lambda rgb, gray=None: {
            "sharpness_global": 22.0,
            "sharpness_center": 24.0,
            "sharpness_edge_p95": 62.1,
            "specular_clip_pct": 0.0,
            "dark_crush_pct": 0.0,
            "mean_luma": 135.0,
            "contrast_std": 40.0,
        },
    )
    res_smooth = vp.analyze_frame(dummy_path)
    assert res_smooth["verdict"] != "reject"

    # Simulated sigma=3.5 blur below 55.0 edge cutoff must reject
    monkeypatch.setattr(
        vp,
        "compute_quality_metrics",
        lambda rgb, gray=None: {
            "sharpness_global": 13.1,
            "sharpness_center": 18.2,
            "sharpness_edge_p95": 50.8,
            "specular_clip_pct": 0.0,
            "dark_crush_pct": 0.0,
            "mean_luma": 135.0,
            "contrast_std": 40.0,
        },
    )
    res_blur = vp.analyze_frame(dummy_path)
    assert res_blur["verdict"] == "reject"

    # Rescue predicate recovers frames falsely rejected under old 110.0 gate, not real blur
    old_110_false_reject = {
        "analysis": {
            "verdict": "reject",
            "quality": {"sharpness_global": 24.0, "sharpness_center": 32.0, "sharpness_edge_p95": 75.0},
        }
    }
    true_edge_blur = {
        "analysis": {
            "verdict": "reject",
            "quality": {"sharpness_global": 24.0, "sharpness_center": 32.0, "sharpness_edge_p95": 40.0},
        }
    }
    assert server._is_smooth_part_false_reject(old_110_false_reject) is True
    assert server._is_smooth_part_false_reject(true_edge_blur) is False


def test_16gb_host_ram_guard_caps_dense_full_scan_to_3024_and_preserves_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ORBITSCAN_RECON_MAX_IMAGE_DIM", raising=False)
    assert server._resolve_recon_max_image_dim("full", host_ram_gb=16.0, frame_count=192, explicit=False) == 3024
    assert server._resolve_recon_max_image_dim("full", 4032, host_ram_gb=16.0, frame_count=192, explicit=False) == 3024
    assert server._resolve_recon_max_image_dim("full", host_ram_gb=24.0, frame_count=192, explicit=False) == 4032
    assert server._resolve_recon_max_image_dim("full", host_ram_gb=16.0, frame_count=48, explicit=False) == 4032
    assert server._resolve_recon_max_image_dim("full", 4032, host_ram_gb=16.0, frame_count=192, explicit=True) == 4032
    assert server._resolve_recon_max_image_dim("full") == 4032
