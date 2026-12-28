# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for Iteration-2 foundation upgrades.

Covers:
  1. Thin-wall normal-compatibility filter in `backend.dual_pass_stitch`
  2. Photometric-invariant CavityTex lift in `backend.lens_calibration`
  3. Elevation-gated `auto_torch` (with guaranteed `finally:` off) in `backend.server`
  4. `strip_apple_makernote=True` wiring and `.stage_sig.json` parity in `backend.server`
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List

import cv2
from fastapi.testclient import TestClient
import manifold3d as m3d
import numpy as np
from PIL import Image
from scipy.spatial import cKDTree
import trimesh

from backend import dual_pass_stitch, lens_calibration, server
from backend.recon_engine import EngineCapabilities
from backend.server import app, hub


def _mf_to_trimesh(mf: m3d.Manifold) -> trimesh.Trimesh:
    out = mf.to_mesh()
    verts = np.asarray(out.vert_properties[:, :3], dtype=np.float64)
    faces = np.asarray(out.tri_verts, dtype=np.int64)
    return trimesh.Trimesh(vertices=verts, faces=faces, process=False)


def _make_hollow_cup(
    *,
    outer_r: float = 40.0,
    wall: float = 4.0,
    height: float = 50.0,
    segments: int = 48,
) -> trimesh.Trimesh:
    outer = m3d.Manifold.cylinder(height, outer_r, outer_r, segments)
    inner = m3d.Manifold.cylinder(height + 2.0, outer_r - wall, outer_r - wall, segments).translate([0.0, 0.0, wall])
    cup = outer - inner
    tm = _mf_to_trimesh(cup)
    tm.apply_translation([0.0, 0.0, -float(tm.bounds[0][2])])
    return tm


# ---------------------------------------------------------------------------
# 1. dual_pass_stitch thin-wall normal-compatibility filter
# ---------------------------------------------------------------------------


def test_query_normal_compatible_reference_blocks_opposite_wall_culling() -> None:
    """An outer-wall point near a closer opposite-facing inner wall must not be culled."""
    # Single inner-wall ref point at r=36 pointing inward (-X), and farther outer-wall ref at r=45 pointing +X
    ref_pts = np.array([[36.0, 0.0, 10.0], [45.0, 0.0, 10.0]], dtype=np.float64)
    ref_nrms = np.array([[-1.0, 0.0, 0.0], [1.0, 0.0, 0.0]], dtype=np.float64)
    ref_vis = np.array([True, True], dtype=bool)
    tree = cKDTree(ref_pts)

    # Case A: outer wall query has NO same-facing ref within max_same_face_dist_mm -> opposite wall blocked
    q_pts = np.array([[40.0, 0.0, 10.0]], dtype=np.float64)
    q_nrms = np.array([[1.0, 0.0, 0.0]], dtype=np.float64)
    _d, _vis, _prot, allow_cull = dual_pass_stitch._query_normal_compatible_reference(
        q_pts, q_nrms, tree, ref_pts, ref_nrms, ref_vis, max_same_face_dist_mm=2.0
    )
    assert bool(allow_cull[0]) is False

    # Case B: same-facing ref exists within max_same_face_dist_mm -> selects outer wall, not closer inner wall
    d2, _vis2, prot2, allow_cull2 = dual_pass_stitch._query_normal_compatible_reference(
        q_pts, q_nrms, tree, ref_pts, ref_nrms, ref_vis, max_same_face_dist_mm=8.0
    )
    assert bool(allow_cull2[0]) is True
    assert float(d2[0]) == np.float64(5.0)
    assert float(prot2[0]) == np.float64(-5.0)

    # Case C: perpendicular resting-bulge sidewall (dot = 0.0) remains cullable
    q_side = np.array([[36.0, 0.0, 0.0]], dtype=np.float64)
    q_side_nrm = np.array([[0.0, 0.0, -1.0]], dtype=np.float64)
    _d3, _vis3, _prot3, allow_cull3 = dual_pass_stitch._query_normal_compatible_reference(
        q_side, q_side_nrm, tree, ref_pts, ref_nrms, ref_vis, max_same_face_dist_mm=2.0
    )
    assert bool(allow_cull3[0]) is True


def test_dual_pass_stitch_preserves_thin_4mm_hollow_cup_outer_wall(tmp_path: Path) -> None:
    """Pass A (upright) + Pass B (mouth-up) on a 4 mm cup keeps outer wall points and hollow volume."""
    cup_a = _make_hollow_cup(outer_r=40.0, wall=4.0, height=50.0)
    true_vol_cm3 = abs(float(cup_a.volume)) / 1000.0

    # Pass B is flipped 180 deg around X (mouth-up) and shifted to Z >= 0
    cup_b = cup_a.copy()
    R_flip = trimesh.transformations.rotation_matrix(np.deg2rad(180.0), [1.0, 0.0, 0.0])[:3, :3]
    cup_b.vertices = cup_b.vertices @ R_flip.T
    z_shift = -float(cup_b.bounds[0][2])
    cup_b.apply_translation([0.0, 0.0, z_shift])

    # Inverse transform from B back to A: X_a = R_flip.T @ (X_b - [0, 0, z_shift])
    # Slightly perturb Pass B radially inward by 2.5 mm ONLY? No — keep exact alignment with small pose bias
    # so distance from A's outer wall to B's inner wall (~4 mm) would falsely cull without normal filtering.
    t_ba = R_flip.T @ np.array([0.0, 0.0, -z_shift], dtype=np.float64)
    pts_cloud, nrms_cloud = dual_pass_stitch._sample_visibility_trimmed_oriented_cloud(
        cup_a,
        cup_b,
        R_flip.T,
        t_ba,
        1.0,
        vis_median_mm=0.4,
        samples_per_pass=30_000,
        max_total_points=80_000,
    )
    # Check outer-wall band in the bottom 30% zone (z in [5, 14] mm, r >= 39.2 mm, outward normal)
    radii = np.hypot(pts_cloud[:, 0], pts_cloud[:, 1])
    radial_dot = (
        pts_cloud[:, 0] * nrms_cloud[:, 0] + pts_cloud[:, 1] * nrms_cloud[:, 1]
    ) / np.maximum(radii, 1e-6)
    low_outer = (pts_cloud[:, 2] >= 5.0) & (pts_cloud[:, 2] <= 14.0) & (radii >= 39.2) & (radial_dot > 0.7)
    assert int(np.sum(low_outer)) > 1500, f"Too few outer-wall points preserved: {int(np.sum(low_outer))}"

    # Verify full stitch preserves hollow cup volume closely (not filled solid ~251 cm3)
    pa = tmp_path / "cup_a.stl"
    pb = tmp_path / "cup_b.stl"
    out = tmp_path / "cup_stitched.stl"
    cup_a.export(str(pa))
    cup_b.export(str(pb))
    report = dual_pass_stitch.stitch_dual_pass_meshes(pa, pb, out, flip_pass_b=True, merge_mode="auto")
    assert out.is_file()
    assert report["is_watertight"] is True
    stitched_vol_cm3 = float(report["volume_mm3"]) / 1000.0
    assert abs(stitched_vol_cm3 - true_vol_cm3) < 0.20 * true_vol_cm3, (
        f"Expected hollow volume near {true_vol_cm3:.1f} cm3, got {stitched_vol_cm3:.1f} cm3"
    )


# ---------------------------------------------------------------------------
# 2. lens_calibration CavityTex lift
# ---------------------------------------------------------------------------


def test_cavity_tex_lift_enhances_shadows_and_midtones_without_touching_highlights() -> None:
    """Dark cavities lift > +10, midtone texture sharpens without clipping, white L=235 stays flat."""
    h, w = 128, 384
    lab = np.zeros((h, w, 3), dtype=np.uint8)
    lab[:, :, 1] = 128
    lab[:, :, 2] = 128

    # Left third: dark cavity (L=45)
    lab[:, :128, 0] = 45
    # Middle third: torch-lit yellow/matte midtone (L=145) with subtle ±4 sinusoidal micro-texture
    yy, xx = np.mgrid[0:h, 0:128]
    mid_tex = 145.0 + 4.0 * np.sin(2.0 * np.pi * xx / 12.0) * np.cos(2.0 * np.pi * yy / 12.0)
    lab[:, 128:256, 0] = np.clip(np.round(mid_tex), 0, 255).astype(np.uint8)
    lab[:, 128:256, 1] = 122
    lab[:, 128:256, 2] = 165
    # Right third: bright white ArUco border (L=235)
    lab[:, 256:, 0] = 235

    rgb_in = cv2.cvtColor(lab, cv2.COLOR_LAB2RGB)
    rgb_out = lens_calibration._apply_shadow_only_cavity_lift(rgb_in)
    lab_in = cv2.cvtColor(rgb_in, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab_out = cv2.cvtColor(rgb_out, cv2.COLOR_RGB2LAB).astype(np.float32)

    dark_before = float(np.mean(lab_in[:, :128, 0]))
    dark_after = float(np.mean(lab_out[:, :128, 0]))
    assert dark_after > dark_before + 10.0

    mid_in = lab_in[12:-12, 140:244, 0]
    mid_out = lab_out[12:-12, 140:244, 0]
    assert float(np.std(mid_out)) > float(np.std(mid_in)) * 1.15
    assert float(np.max(lab_out[:, 128:256, 0])) < 255.0
    assert abs(float(np.mean(mid_out)) - float(np.mean(mid_in))) < 4.0

    bright_diff = abs(float(np.mean(lab_out[:, 256:, 0])) - float(np.mean(lab_in[:, 256:, 0])))
    assert bright_diff < 0.5


# ---------------------------------------------------------------------------
# 3. Elevation-gated auto_torch in Auto-Scan
# ---------------------------------------------------------------------------


def test_autoscan_elevation_gated_auto_torch_and_finally_off(tmp_path: Path, monkeypatch: Any) -> None:
    """auto_torch turns ON for arm < 50°, OFF at >= 50°, and ALWAYS OFF in finally on error."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path / "scans")
    rig = hub.rig
    monkeypatch.setattr(rig, "connected", True)
    monkeypatch.setattr(rig, "elev_mode", "stepper")
    monkeypatch.setattr(rig, "arm_homed", True)
    monkeypatch.setattr(rig, "turntable_deg", 0.0)
    monkeypatch.setattr(rig, "arm_deg", 15.0)
    monkeypatch.setattr(rig, "_stop_requested", False)

    torch_events: List[tuple[float, bool]] = []
    fail_on_shot = {"armed": False}

    async def _fake_move(turntable_deg: float | None = None, arm_deg: float | None = None) -> Dict[str, Any]:
        if arm_deg is not None:
            rig.arm_deg = float(arm_deg)
        if turntable_deg is not None:
            rig.turntable_deg = float(turntable_deg)
        return rig.status_dict()

    async def _fake_home() -> Dict[str, Any]:
        rig.arm_deg = 20.0
        rig.arm_homed = True
        return rig.status_dict()

    async def _fake_broadcast(session_id: str, payload: Dict[str, Any], roles: Any = None) -> None:
        if payload.get("type") == "set_torch":
            torch_events.append((float(rig.arm_deg), bool(payload["enabled"])))
        elif payload.get("type") == "fire_shutter":
            if fail_on_shot["armed"]:
                raise RuntimeError("simulated shutter failure")
            pid = str(payload["pair_id"])
            waiter = hub.upload_waiters.get((session_id, pid))
            if waiter is not None:
                ev, rec = waiter
                rec.append({"id": f"f_{pid}", "pair_id": pid, "analysis": {"verdict": "pass"}})
                ev.set()

    async def _fake_estop(**_kw: Any) -> Dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(rig, "move", _fake_move)
    monkeypatch.setattr(rig, "home", _fake_home)
    monkeypatch.setattr(hub, "broadcast", _fake_broadcast)
    monkeypatch.setattr(hub, "emergency_stop_rig", _fake_estop)
    monkeypatch.setattr(hub, "connected_devices", lambda _sid: [{"client_id": "p1", "role": "single", "ready": True}])

    def _init_state(sid: str, angles: List[float], shots: int) -> None:
        hub.auto_scans[sid] = {
            "status": "running",
            "stop_requested": False,
            "manual_arm": False,
            "auto_reconstruct": False,
            "dry_run": False,
            "settle_ms": 0,
            "upload_timeout_s": 2.0,
            "elevation_angles": angles,
            "shots_per_ring": shots,
            "ring_index": 1,
            "total_rings": len(angles),
            "ring_completed_shots": 0,
            "completed_shots": 0,
            "captured_photos": 0,
            "total_shots": len(angles) * shots,
            "next_suggested_deg": None,
            "arm_deg": rig.arm_deg,
            "turntable_deg": rig.turntable_deg,
            "torch_enabled": False,
            "message": "",
        }

    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "AutoTorch Test"}).json()["id"]
        _init_state(sid, [15.0, 30.0, 42.0, 60.0], 2)
        asyncio.run(
            server._run_auto_scan_loop(
                session_id=sid,
                elevation_angles=[15.0, 30.0, 42.0, 60.0],
                shots_per_ring=2,
                settle_ms=0,
                upload_timeout_s=2.0,
                auto_reconstruct=False,
                recon_detail="preview",
                dry_run=False,
                auto_torch=True,
                auto_torch_below_deg=50.0,
            )
        )
        # Single ON transition at 15°, stays ON at 30° & 42°, turns OFF at 60°, and ensured OFF in finally
        assert torch_events[0] == (15.0, True)
        assert (60.0, False) in torch_events
        assert torch_events[-1][1] is False
        assert sum(1 for _, en in torch_events if en is True) == 1
        assert hub.auto_scans[sid]["torch_enabled"] is False

        # Abort mid-ring at 15° -> finally MUST turn torch OFF
        torch_events.clear()
        fail_on_shot["armed"] = True
        _init_state(sid, [15.0, 30.0], 2)
        asyncio.run(
            server._run_auto_scan_loop(
                session_id=sid,
                elevation_angles=[15.0, 30.0],
                shots_per_ring=2,
                settle_ms=0,
                upload_timeout_s=2.0,
                auto_reconstruct=False,
                recon_detail="preview",
                dry_run=False,
                auto_torch=True,
                auto_torch_below_deg=50.0,
            )
        )
        assert torch_events == [(15.0, True), (15.0, False)]
        assert hub.auto_scans[sid]["torch_enabled"] is False

        # Validate auto_torch_below_deg HTTP 400 on invalid values
        bad = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"dry_run": True, "auto_torch_below_deg": -5},
        )
        assert bad.status_code == 400
        bad_bool = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"dry_run": True, "auto_torch_below_deg": True},
        )
        assert bad_bool.status_code == 400


# ---------------------------------------------------------------------------
# 4. strip_apple_makernote=True wiring & .stage_sig.json parity
# ---------------------------------------------------------------------------


def test_reconstruction_pipeline_wires_strip_apple_makernote(tmp_path: Path, monkeypatch: Any) -> None:
    """ArUco-mat scans pass strip_apple_makernote=True and persist matching .stage_sig.json."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path / "scans")
    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "MakerNote Wire Test"}).json()["id"]

    sdir = server._session_dir(sid)
    frames_dir = sdir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    frames: List[Dict[str, Any]] = []
    for i in range(6):
        fname = f"f_{i:02d}.jpg"
        Image.new("RGB", (64, 48), (120, 120, 120)).save(frames_dir / fname, format="JPEG")
        frames.append(
            {
                "id": f"id_{i}",
                "filename": fname,
                "analysis": {"verdict": "pass", "pose": {"detected_markers": 4}},
                "rig_pose": {"turntable_deg": float(i * 60), "arm_deg": 25.0},
            }
        )
    sess = server._load_session(sid)
    sess["frames"] = frames
    server._save_session(sid, sess)

    seen_calls: List[Dict[str, Any]] = []
    orig_stage = server.stage_frame_for_recon

    def _spy_stage(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        seen_calls.append(dict(kwargs))
        return orig_stage(*args, **kwargs)

    fake_bin = tmp_path / "fake-engine"
    fake_bin.write_text(
        """#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
out_dir = pathlib.Path(args[args.index("--output-dir") + 1])
(out_dir / "obj").mkdir(parents=True, exist_ok=True)
(out_dir / "obj" / "model.obj").write_text("v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n", encoding="utf-8")
print(json.dumps({"event": "completed"}), flush=True)
""",
        encoding="utf-8",
    )
    os.chmod(fake_bin, 0o755)
    monkeypatch.setattr(server, "stage_frame_for_recon", _spy_stage)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_bin)
    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *_a, **_kw: None)
    monkeypatch.setattr(server.hub, "broadcast", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(
        server,
        "solve_session_joint_aruco_poses",
        lambda *_a, **_kw: {"ok": False, "reason": "skip_in_unit_test", "poses_by_filename": {}},
    )
    monkeypatch.setattr(
        server,
        "calibrate_and_export_mesh",
        lambda *_a, **_kw: {"calibrated": True, "dimensions_mm": {"x": 50.0, "y": 50.0, "z": 50.0}, "outputs": {}},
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
            enhance_shadows=False,
            use_lens_undistort=False,
            use_depth_sidecars=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=0,
            detect_aruco_mat=True,
            ordering="unordered",
            engine_capabilities=EngineCapabilities(ready=True, abi=2, vision_masking=True, custom_detail_supported=True),
        )
    )
    assert len(seen_calls) == 6
    assert all(c.get("strip_apple_makernote") is True for c in seen_calls)
    sig = json.loads((sdir / "recon_input" / ".stage_sig.json").read_text(encoding="utf-8"))
    assert sig == {
        "max_dim": 0,
        "has_lens": False,
        "enhance_low_light": False,
        "enhance_shadows": False,
        "strip_apple_makernote": True,
    }


# ---------------------------------------------------------------------------
# 5. Soft-blurred exterior background compositor (platter_mask.py)
# ---------------------------------------------------------------------------


def test_composite_blurred_exterior_frames_preserves_sharp_core_exif_and_blocks_symlinks(tmp_path: Path) -> None:
    """Core pixels stay bit-exact, exterior blurs, EXIF keeps optics & drops MakerNote/GPS, symlinks refused."""
    import math
    import pytest

    from backend import platter_mask

    # 1. Exact bit-identity check on sharp interior mask pixels + strong exterior blur
    h, w = 240, 320
    yy, xx = np.mgrid[0:h, 0:w]
    checker = (((xx // 4) + (yy // 4)) % 2 * 220 + 15).astype(np.uint8)
    rgb = np.stack([checker, np.roll(checker, 2, axis=1), np.roll(checker, 2, axis=0)], axis=2)
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.circle(mask, (w // 2, h // 2), 60, 255, -1)
    comp = platter_mask._composite_one_blurred_exterior(rgb, mask, blur_sigma_px=45.0, feather_px=12.0)
    assert int(np.max(np.abs(comp[mask == 255].astype(np.int32) - rgb[mask == 255].astype(np.int32)))) == 0
    ext_only = mask == 0
    ext_far = cv2.erode(ext_only.astype(np.uint8), np.ones((25, 25), np.uint8)) > 0
    lap_before = float(cv2.Laplacian(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), cv2.CV_64F)[ext_far].var())
    lap_after = float(cv2.Laplacian(cv2.cvtColor(comp, cv2.COLOR_RGB2GRAY), cv2.CV_64F)[ext_far].var())
    assert lap_after < 0.15 * lap_before

    # 2. Full directory compositor: EXIF optics preserved, GPS & MakerNote stripped
    src_dir = tmp_path / "src"
    out_dir = tmp_path / "out_blur"
    src_dir.mkdir()
    exif = Image.Exif()
    exif[274] = 1
    exif[0x8825] = {1: "N", 2: (37.0, 0.0, 0.0)}
    exif_ifd = exif.get_ifd(0x8769)
    exif_ifd[0x920A] = 6.765
    exif_ifd[0xA405] = 24
    exif_ifd[0x927C] = b"FAKE_MAKERAPPLE_IMU"
    exif_bytes = exif.tobytes()

    # Overhead poses pointing straight at platter center so platter fills central region & exterior stays visible
    poses: Dict[str, Dict[str, Any]] = {}
    staged_map: Dict[str, str] = {}
    K = [[500.0, 0.0, 160.0], [0.0, 500.0, 120.0], [0.0, 0.0, 1.0]]
    R = np.diag([1.0, -1.0, -1.0])
    for i in range(6):
        ang = math.radians(i * 60.0)
        cam = np.array([40.0 * math.cos(ang), 40.0 * math.sin(ang), 900.0], dtype=np.float64)
        T = np.eye(4, dtype=np.float64)
        T[:3, :3] = R
        T[:3, 3] = -R @ cam
        fname = f"frame_{i:02d}.jpg"
        Image.fromarray(rgb, mode="RGB").save(src_dir / fname, format="JPEG", quality=98, exif=exif_bytes)
        poses[fname] = {
            "pose_valid": True,
            "marker_ids": [100, 101, 102, 103],
            "distance_mm": float(np.linalg.norm(cam)),
            "T_mat_to_cam": T.tolist(),
            "K": K,
            "dist_coeffs": [0.0, 0.0, 0.0, 0.0, 0.0],
            "image_size": [w, h],
        }
        staged_map[fname] = fname

    res = platter_mask.composite_blurred_exterior_frames(
        poses,
        staged_map,
        src_dir,
        out_dir,
        preset_name="xl_450",
        blur_sigma_px=45.0,
        feather_px=12.0,
        max_workers=2,
    )
    assert res["ok"] is True
    assert res["composited_frames"] == 6
    assert res["expected_frames"] == 6
    assert 0.05 <= res["median_sharp_frac"] <= 0.96

    with Image.open(out_dir / "frame_00.jpg") as im_out:
        out_exif = im_out.getexif()
        assert 0x8825 not in out_exif
        out_ifd = out_exif.get_ifd(0x8769)
        assert 0x927C not in out_ifd
        assert float(out_ifd[0x920A]) == pytest.approx(6.765, rel=1e-2)
        assert int(out_ifd[0xA405]) == 24
        assert int(out_ifd[0xA002]) == w
        assert int(out_ifd[0xA003]) == h

    # 3. Symlink refusals on src_dir, out_dir, and source file
    sym_src = tmp_path / "sym_src"
    sym_src.symlink_to(src_dir)
    with pytest.raises(ValueError, match="symlink"):
        platter_mask.composite_blurred_exterior_frames(poses, staged_map, sym_src, out_dir, preset_name="xl_450")

    sym_out = tmp_path / "sym_out"
    sym_out.symlink_to(out_dir)
    with pytest.raises(ValueError, match="symlink"):
        platter_mask.composite_blurred_exterior_frames(poses, staged_map, src_dir, sym_out, preset_name="xl_450")

    evil_dir = tmp_path / "evil_src"
    evil_dir.mkdir()
    outside = tmp_path / "outside.jpg"
    Image.fromarray(rgb, mode="RGB").save(outside, format="JPEG")
    (evil_dir / "frame_00.jpg").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        platter_mask.composite_blurred_exterior_frames(
            {"frame_00.jpg": poses["frame_00.jpg"]},
            {"frame_00.jpg": "frame_00.jpg"},
            evil_dir,
            tmp_path / "out_evil",
            preset_name="xl_450",
        )


# ---------------------------------------------------------------------------
# 6. Upgraded arch_bridge_guard (peephole & open-polyline cross-sections)
# ---------------------------------------------------------------------------


def test_arch_bridge_guard_catches_peephole_loop_and_open_thin_wall() -> None:
    """Single-merged loop with interior peephole & open thin-wall slice both skip flat-slab bridging."""
    from backend.cad_cleanup import close_mesh_watertight

    # Case A: 2-ear arch with an interior peephole loop (>5% area) inside the giant base loop
    ear_l = trimesh.creation.box(extents=[30.0, 12.0, 40.0])
    ear_l.apply_translation([0.0, -40.0, 20.0])
    ear_r = trimesh.creation.box(extents=[30.0, 12.0, 40.0])
    ear_r.apply_translation([0.0, 40.0, 20.0])
    arch = trimesh.creation.box(extents=[30.0, 92.0, 24.0])
    arch.apply_translation([0.0, 0.0, 28.0])
    base_plate = trimesh.creation.box(extents=[30.0, 92.0, 1.2])
    base_plate.apply_translation([0.0, 0.0, 0.6])
    peephole_cut = trimesh.creation.box(extents=[12.0, 30.0, 4.0])
    peephole_cut.apply_translation([0.0, 0.0, 0.6])
    shell = trimesh.boolean.union([ear_l, ear_r, arch, base_plate])
    shell = trimesh.boolean.difference([shell, peephole_cut])
    keep_mask = ~((shell.face_normals[:, 2] < -0.9) & (shell.triangles_center[:, 2] <= 0.1))
    peep_arch = shell.submesh([np.where(keep_mask)[0]], append=True)

    closed_p, info_p = close_mesh_watertight(peep_arch, taubin_iterations=0)
    assert info_p["closure_method"] == "skipped_arch_bridge", info_p
    assert info_p["arch_bridge_guard"]["detected"] is True
    assert info_p["arch_bridge_guard"]["area_ratio"] > 2.2
    assert len(closed_p.faces) == len(peep_arch.faces)

    # Case B: Single bottom open loop at z=0 with an open U-shaped thin-wall cross-section at z=3.5 mm
    # (low 2 mm front sill + tall 40 mm side/back walls missing the front +X face above z=2 mm)
    verts_b = np.array([
        # Bottom outer ring at z=0 (60x60)
        [-30.0, -30.0, 0.0],
        [30.0, -30.0, 0.0],
        [30.0, 30.0, 0.0],
        [-30.0, 30.0, 0.0],
        # Mid ring at z=2.0 (sill stops here on +X edge)
        [-30.0, -30.0, 2.0],
        [30.0, -30.0, 2.0],
        [30.0, 30.0, 2.0],
        [-30.0, 30.0, 2.0],
        # Top ring at z=40.0 (U-shape: back + two sides)
        [-30.0, -30.0, 40.0],
        [30.0, -30.0, 40.0],
        [30.0, 30.0, 40.0],
        [-30.0, 30.0, 40.0],
    ], dtype=np.float64)
    faces_b = np.array([
        # Lower collar z=0..2 all 4 sides
        [0, 1, 5], [0, 5, 4],
        [1, 2, 6], [1, 6, 5],
        [2, 3, 7], [2, 7, 6],
        [3, 0, 4], [3, 4, 7],
        # Upper walls z=2..40 on 3 sides only (leaving +X side 5-6-10-9 open!)
        [4, 5, 9], [4, 9, 8],
        [6, 7, 11], [6, 11, 10],
        [7, 4, 8], [7, 8, 11],
    ], dtype=np.int64)
    open_wall_box = trimesh.Trimesh(vertices=verts_b, faces=faces_b, process=False)
    closed_o, info_o = close_mesh_watertight(open_wall_box, taubin_iterations=0)
    assert info_o["closure_method"] == "skipped_arch_bridge", info_o
    assert info_o["arch_bridge_guard"]["detected"] is True
    assert info_o["arch_bridge_guard"]["reason"] == "open_thin_wall_cross_section"
    assert len(closed_o.faces) == len(open_wall_box.faces)


# ---------------------------------------------------------------------------
# 7. RealityKit blur_bg launch & fail-safe fallback + metrology closure key
# ---------------------------------------------------------------------------


def test_reconstruction_pipeline_blurbg_cli_and_failsafe_fallback(tmp_path: Path, monkeypatch: Any) -> None:
    """background_blur_mask=True launches recon_input_blurbg unmasked, and falls back masked on failure."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path / "scans")
    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "BlurBG Wire Test"}).json()["id"]

    sdir = server._session_dir(sid)
    frames_dir = sdir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    frames: List[Dict[str, Any]] = []
    for i in range(6):
        fname = f"b_{i:02d}.jpg"
        Image.new("RGB", (64, 48), (120, 120, 120)).save(frames_dir / fname, format="JPEG")
        frames.append(
            {
                "id": f"bf_{i}",
                "filename": fname,
                "analysis": {"verdict": "pass", "pose": {"detected_markers": 6}},
                "rig_pose": {"turntable_deg": float(i * 60), "arm_deg": 25.0},
            }
        )
    sess = server._load_session(sid)
    sess["frames"] = frames
    server._save_session(sid, sess)

    inv_log = tmp_path / "rk_inv.jsonl"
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
    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *_a, **_kw: None)
    monkeypatch.setattr(server.hub, "broadcast", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(
        server,
        "solve_session_joint_aruco_poses",
        lambda *_a, **_kw: {
            "ok": True,
            "joint_rms_px": 1.8,
            "poses_by_filename": {f["filename"]: {"pose_valid": True, "camera_center_mm": [0, 0, 300]} for f in frames},
        },
    )
    monkeypatch.setattr(
        server,
        "calibrate_and_export_mesh",
        lambda *_a, **_kw: {"calibrated": True, "dimensions_mm": {"x": 50.0, "y": 50.0, "z": 50.0}, "outputs": {}},
    )

    def _fake_blur_ok(_poses: Any, _map: Any, _src: Path, out_dir: Path, **_kw: Any) -> Dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        return {
            "ok": True,
            "out_dir": str(out_dir),
            "composited_frames": 6,
            "expected_frames": 6,
            "median_sharp_frac": 0.55,
            "blur_sigma_px": 45.0,
            "feather_px": 12.0,
            "r_platter_mm": 150.0,
            "r_part_mm": 90.0,
            "elapsed_s": 0.1,
        }

    monkeypatch.setattr(server, "composite_blurred_exterior_frames", _fake_blur_ok)
    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="full",
            sensitivity="high",
            object_masking=False,
            vision_mask=False,
            background_blur_mask=True,
            enhance_low_light=False,
            enhance_shadows=True,
            use_lens_undistort=False,
            use_depth_sidecars=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=2400,
            detect_aruco_mat=True,
            ordering="unordered",
            engine_capabilities=EngineCapabilities(ready=True, abi=2, vision_masking=True, custom_detail_supported=True),
        )
    )
    calls = [json.loads(line) for line in inv_log.read_text(encoding="utf-8").splitlines() if line]
    assert len(calls) == 1
    cmd = calls[0]
    assert Path(cmd[cmd.index("--input-dir") + 1]).name == "recon_input_blurbg"
    assert cmd[cmd.index("--masking") + 1] == "false"
    assert cmd[cmd.index("--vision-mask") + 1] == "false"
    assert "--precomputed-masks-dir" not in cmd

    # Fail-safe fallback: if blur compositing fails, NEVER launch unmasked raw room
    inv_log.unlink()
    monkeypatch.setattr(
        server,
        "composite_blurred_exterior_frames",
        lambda *_a, **_kw: {"ok": False, "composited_frames": 0, "expected_frames": 6},
    )
    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="full",
            sensitivity="high",
            object_masking=False,
            vision_mask=False,
            background_blur_mask=True,
            enhance_low_light=False,
            enhance_shadows=True,
            use_lens_undistort=False,
            use_depth_sidecars=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=2400,
            detect_aruco_mat=True,
            ordering="unordered",
            engine_capabilities=EngineCapabilities(ready=True, abi=2, vision_masking=True, custom_detail_supported=True),
        )
    )
    calls2 = [json.loads(line) for line in inv_log.read_text(encoding="utf-8").splitlines() if line]
    assert len(calls2) == 1
    cmd2 = calls2[0]
    assert Path(cmd2[cmd2.index("--input-dir") + 1]).name == "recon_input"
    assert cmd2[cmd2.index("--masking") + 1] == "true"


def test_mesh_metrology_persists_closure_key(tmp_path: Path) -> None:
    """calibrate_and_export_mesh writes `closure` metadata into metrology_report.json."""
    from backend import mesh_metrology

    box = trimesh.creation.box(extents=[40.0, 40.0, 30.0])
    box.apply_translation([0.0, 0.0, 15.0])
    raw_obj = tmp_path / "box.obj"
    box.export(str(raw_obj))
    out_dir = tmp_path / "met_out"
    report = mesh_metrology.calibrate_and_export_mesh(raw_obj, out_dir, export_alt_formats=False)
    assert "closure" in report
    saved = json.loads((out_dir / "metrology_report.json").read_text(encoding="utf-8"))
    assert "closure" in saved
    assert saved["closure"]["closure_method"] == "already_watertight"


def test_arch_bridge_guard_handles_ndarray_entities_and_no_double_count(monkeypatch: Any) -> None:
    """_detect_arch_bridge_base_loop handles multi-element ndarray sec.entities without ValueError."""
    from backend import cad_cleanup

    # Hollow open square tube (bottom loop passes base filter)
    outer = m3d.Manifold.cube([50.0, 50.0, 40.0], center=True).translate([0.0, 0.0, 20.0])
    inner = m3d.Manifold.cube([42.0, 42.0, 42.0], center=True).translate([0.0, 0.0, 20.0])
    hollow = _mf_to_trimesh(outer - inner)
    # Remove bottom cap faces at z ~ 0 so there is an open base loop
    keep = hollow.triangles_center[:, 2] > 0.5
    open_box = trimesh.Trimesh(vertices=hollow.vertices, faces=hollow.faces[keep], process=True)

    class _FakeEntity:
        def __init__(self, pts: list[int], closed: bool = False) -> None:
            self.points = pts
            self.closed = closed

    class _FakeSec:
        vertices = np.array([[0.0, 0.0, 8.0], [100.0, 0.0, 8.0], [0.0, 100.0, 8.0]], dtype=np.float64)
        discrete: list[np.ndarray] = []
        # Multi-element np.ndarray previously raised ValueError on `getattr(...) or ()`
        entities = np.array([_FakeEntity([0, 1]), _FakeEntity([0, 2])], dtype=object)

    monkeypatch.setattr(open_box, "section", lambda **_kw: _FakeSec())
    res = cad_cleanup._detect_arch_bridge_base_loop(open_box)
    assert res["detected"] is True
    assert res["reason"] == "open_thin_wall_cross_section"

    # When sec.discrete already accumulated open polyline length, entities must NOT be double-counted
    class _FakeSecDiscrete:
        vertices = np.array([[0.0, 0.0, 8.0], [50.0, 0.0, 8.0]], dtype=np.float64)
        # Length = 50 mm (below 0.35 * ~200 mm = 70 mm threshold); double-counting would falsely hit 100 mm
        discrete = [np.array([[0.0, 0.0, 8.0], [50.0, 0.0, 8.0]], dtype=np.float64)]
        entities = np.array([_FakeEntity([0, 1]), _FakeEntity([0, 1])], dtype=object)

    monkeypatch.setattr(open_box, "section", lambda **_kw: _FakeSecDiscrete())
    res2 = cad_cleanup._detect_arch_bridge_base_loop(open_box)
    assert res2["detected"] is False


def test_composite_blurred_exterior_frames_cleans_temp_on_save_failure(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """If Image.save fails, no lingering .tmp.jpg file remains in out_dir."""
    from backend import platter_mask

    src_dir = tmp_path / "src"
    out_dir = tmp_path / "out"
    src_dir.mkdir()
    img_path = src_dir / "f1.jpg"
    Image.new("RGB", (64, 48), color=(120, 140, 160)).save(img_path, format="JPEG")

    poses = {
        "f1.jpg": {
            "pose_valid": True,
            "K": [[100.0, 0.0, 32.0], [0.0, 100.0, 24.0], [0.0, 0.0, 1.0]],
            "rvec": [0.0, 0.0, 0.0],
            "tvec_mm": [0.0, 0.0, 400.0],
        }
    }
    monkeypatch.setattr(
        platter_mask,
        "_extract_platter_and_part_radii",
        lambda *_a, **_kw: (200.0, 100.0),
    )
    monkeypatch.setattr(
        platter_mask,
        "_composite_one_blurred_exterior",
        lambda rgb, *_a, **_kw: (rgb, 0.5),
    )

    def _boom_save(self: Any, *_a: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Image.Image, "save", _boom_save)
    platter_mask.composite_blurred_exterior_frames(
        poses,
        {"f1.jpg": "f1.jpg"},
        src_dir,
        out_dir,
        max_workers=1,
    )
    assert list(out_dir.glob("*.tmp.jpg")) == []
