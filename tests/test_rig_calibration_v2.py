# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for AutoRig calibration v2: inverted white-on-black XL platter detection,
native/joint intrinsic refinement, monotonic backlash-free sweep trajectory, and
isolated non-project calibration channel + upload endpoints.
"""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from typing import Any, Dict, List

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend import auth_matrix, lens_calibration, mesh_metrology, rig_kinematics, server, vision_pipeline
from backend.calibration_mat import compute_xl_platter_layout, get_aruco_dictionary


def _render_synthetic_xl_platter_image(
    *,
    inverted: bool = True,
    width: int = 1600,
    height: int = 1200,
    fx_true: float = 1180.0,
    fy_true: float = 1180.0,
    k1: float = 0.0,
    k2: float = 0.0,
    cam_pos_mm: tuple[float, float, float] = (-90.0, 260.0, 340.0),
    target_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Render a synthetic view of the 24-marker XL built-in platter (IDs 100..123)."""
    layout = compute_xl_platter_layout(printer_scale_factor=1.0)
    aruco_dict = get_aruco_dictionary(layout["dictionary"])

    # Camera look-at rotation (OpenCV: +Z forward, +Y down, +X right)
    eye = np.asarray(cam_pos_mm, dtype=np.float64)
    tgt = np.asarray(target_mm, dtype=np.float64)
    fwd = tgt - eye
    fwd /= np.linalg.norm(fwd)
    world_up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    right = np.cross(fwd, world_up)
    if np.linalg.norm(right) < 1e-6:
        right = np.array([1.0, 0.0, 0.0], dtype=np.float64)
    right /= np.linalg.norm(right)
    down = np.cross(fwd, right)
    R = np.vstack([right, down, fwd])
    t = -R @ eye
    rvec, _ = cv2.Rodrigues(R)

    K_true = np.array([[fx_true, 0.0, width / 2.0], [0.0, fy_true, height / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist_true = np.array([k1, k2, 0.0, 0.0, 0.0], dtype=np.float64)

    bg_val = 28 if inverted else 242
    fg_val = 238 if inverted else 18
    canvas = np.full((height, width, 3), bg_val, dtype=np.uint8)

    # Render each marker's 7x7 cells cleanly via projected quad fillConvexPoly
    obj_pts_all = []
    img_pts_all = []
    for m in layout["markers"].values():
        mid = int(m["id"])
        corners_3d = np.asarray(m["corners_mm"], dtype=np.float64)
        c_tl, c_tr, _c_br, c_bl = corners_3d
        u_vec = (c_tr - c_tl) / 7.0
        v_vec = (c_bl - c_tl) / 7.0
        grid = cv2.aruco.generateImageMarker(aruco_dict, mid, 7)

        # Draw a thin quiet zone border of bg_val around marker for clean segmentation
        q_pad = np.array([
            c_tl - u_vec * 0.6 - v_vec * 0.6,
            c_tr + u_vec * 0.6 - v_vec * 0.6,
            _c_br + u_vec * 0.6 + v_vec * 0.6,
            c_bl - u_vec * 0.6 + v_vec * 0.6,
        ], dtype=np.float64)
        q_2d, _ = cv2.projectPoints(q_pad, rvec, t, K_true, dist_true)
        cv2.fillConvexPoly(canvas, np.round(q_2d.reshape(-1, 2)).astype(np.int32), (bg_val, bg_val, bg_val))

        for r in range(7):
            for c in range(7):
                is_black_cell = int(grid[r, c]) < 128
                # Standard: black cells dark (fg_val), white cells light (bg_val). Inverted: white cells light (fg_val) on dark base (bg_val).
                col = (fg_val, fg_val, fg_val) if is_black_cell else (bg_val, bg_val, bg_val)
                p0 = c_tl + c * u_vec + r * v_vec
                quad = np.array([p0, p0 + u_vec, p0 + u_vec + v_vec, p0 + v_vec], dtype=np.float64)
                p2d, _ = cv2.projectPoints(quad, rvec, t, K_true, dist_true)
                cv2.fillConvexPoly(canvas, np.round(p2d.reshape(-1, 2)).astype(np.int32), col)

        m_2d, _ = cv2.projectPoints(corners_3d, rvec, t, K_true, dist_true)
        obj_pts_all.extend(corners_3d.tolist())
        img_pts_all.extend(m_2d.reshape(-1, 2).tolist())

    return canvas, K_true, np.asarray(obj_pts_all, dtype=np.float64), np.asarray(img_pts_all, dtype=np.float64)


def test_vision_pipeline_detects_inverted_and_standard_xl_platter() -> None:
    for inverted, expected_pol in ((True, "inverted"), (False, "standard")):
        img, K_true, _, _ = _render_synthetic_xl_platter_image(inverted=inverted)
        pose = vision_pipeline.detect_mat_pose(
            img,
            K_true,
            preset_name="xl_450",
            printer_scale_factor=1.0,
            return_correspondences=True,
        )
        assert pose["pose_valid"] is True
        assert pose["detected_markers"] >= 16
        assert pose["marker_polarity"] == expected_pol
        assert pose["mat_layout"] == "xl_450_platter"
        assert pose["reproj_error_px"] < 4.0
        assert "_correspondences" in pose
        assert len(pose["_correspondences"]["obj_pts_mm"]) == pose["detected_markers"] * 4


def test_extract_camera_matrix_from_meta_handles_rescale_and_transpose() -> None:
    meta_same = {
        "calibration_intrinsics": [[1000.0, 0.0, 500.0], [0.0, 1000.0, 375.0], [0.0, 0.0, 1.0]],
        "calibration_ref_dims": [1000, 750],
    }
    K = vision_pipeline.extract_camera_matrix_from_meta(meta_same, 4000, 3000)
    assert K is not None
    assert np.allclose(K, [[4000.0, 0.0, 2000.0], [0.0, 4000.0, 1500.0], [0.0, 0.0, 1.0]])

    # Portrait ref_dims vs landscape image triggers transpose swap
    meta_rot = {
        "calibration_intrinsics": [[900.0, 0.0, 375.0], [0.0, 950.0, 500.0], [0.0, 0.0, 1.0]],
        "calibration_ref_dims": [750, 1000],
    }
    Kr = vision_pipeline.extract_camera_matrix_from_meta(meta_rot, 4000, 3000)
    assert Kr is not None
    assert math.isclose(float(Kr[0, 0]), 950.0 * 4.0, rel_tol=1e-6)
    assert math.isclose(float(Kr[1, 1]), 900.0 * 4.0, rel_tol=1e-6)
    assert math.isclose(float(Kr[0, 2]), 500.0 * 4.0, rel_tol=1e-6)
    assert math.isclose(float(Kr[1, 2]), 375.0 * 4.0, rel_tol=1e-6)

    # Reject non-positive / invalid intrinsics
    assert vision_pipeline.extract_camera_matrix_from_meta(
        {"calibration_intrinsics": [[0.0, 0.0, 500.0], [0.0, 1000.0, 375.0], [0.0, 0.0, 1.0]]},
        4000,
        3000,
    ) is None


def test_joint_intrinsics_recovers_exif_focal_bias_and_distorted_poses() -> None:
    width, height = 8064, 6048
    fx_true = 5910.0
    k1_true = 0.052
    k2_true = -0.02
    K_true = np.array([[fx_true, 0.0, width / 2.0], [0.0, fx_true, height / 2.0], [0.0, 0.0, 1.0]])
    dist_true = np.array([k1_true, k2_true, 0.0, 0.0, 0.0])
    # Biased EXIF guess (~5.4% short like iPhone 17 Pro 48MP 1x reporting 24mm)
    K_exif = np.array([[5591.4, 0.0, width / 2.0], [0.0, 5591.4, height / 2.0], [0.0, 0.0, 1.0]])

    layout = compute_xl_platter_layout()
    corners_all = np.vstack([np.asarray(m["corners_mm"], dtype=np.float64) for m in layout["markers"].values()])

    entries = []
    for arm_deg in (20.0, 48.0):
        r = 370.0 if arm_deg == 20.0 else 277.0
        z = 188.0 if arm_deg == 20.0 else 350.0
        for k in range(6):
            tt_deg = k * 60.0
            rad = math.radians(tt_deg)
            eye = np.array([r * math.cos(rad), r * math.sin(rad), z], dtype=np.float64)
            fwd = -eye / np.linalg.norm(eye)
            right = np.cross(fwd, np.array([0.0, 0.0, 1.0]))
            right /= np.linalg.norm(right)
            down = np.cross(fwd, right)
            R = np.vstack([right, down, fwd])
            t = -R @ eye
            rvec, _ = cv2.Rodrigues(R)
            img_pts, _ = cv2.projectPoints(corners_all, rvec, t, K_true, dist_true)
            entries.append({
                "rig_pose": {"turntable_deg": tt_deg, "arm_deg": arm_deg},
                "obj_pts_mm": corners_all.tolist(),
                "img_pts_px": img_pts.reshape(-1, 2).tolist(),
                "image_size": [width, height],
                "K_init": K_exif.tolist(),
                "marker_polarity": "inverted",
                "mat_layout": "xl_450_platter",
                "frame_id": f"f_{arm_deg}_{k}",
                "detected_markers": 24,
            })

    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    assert len(refined_obs) == 12
    assert abs(float(solved["K"][0][0]) - fx_true) < 30.0
    assert solved["reproj_rms_px"] < 1.0
    assert solved["marker_polarity"] == "inverted"
    assert solved["mat_layout"] == "xl_450_platter"

    cal = rig_kinematics.solve_rig_kinematics(refined_obs, device_fingerprint={"rig_profile": "xl_450"})
    assert cal["status"] == "green"
    assert cal["rms_mm"] < 0.10
    assert cal["reprojection_rms_mm"] == cal["rms_mm"]
    assert cal["pose_count"] == 12


def test_solve_rig_kinematics_robust_polish_ignores_isolated_backlash_outlier() -> None:
    obs = []
    for arm_deg in (20.0, 48.0):
        r = 370.0 if arm_deg == 20.0 else 277.0
        z = 188.0 if arm_deg == 20.0 else 350.0
        for k in range(6):
            tt_deg = k * 60.0
            # Inject 4° reversal backlash on Shot 0 of Ring 1 only
            actual_deg = tt_deg - (4.0 if (arm_deg == 20.0 and k == 0) else 0.0)
            rad = math.radians(actual_deg)
            obs.append({
                "turntable_deg": tt_deg,
                "arm_deg": arm_deg,
                "camera_center_mm": [r * math.cos(rad), r * math.sin(rad), z],
            })
    cal = rig_kinematics.solve_rig_kinematics(obs)
    assert cal["inlier_count"] == 11
    assert cal["outlier_count"] == 1
    assert cal["rms_mm"] < 0.30
    assert cal["all_obs_rms_mm"] > 2.0


def test_lens_calibration_accepts_inverted_platter_images(tmp_path: Path) -> None:
    paths: List[Path] = []
    for idx, eye in enumerate([
        (-90.0, 260.0, 340.0),
        (120.0, 230.0, 310.0),
        (240.0, -110.0, 280.0),
        (-210.0, -140.0, 360.0),
        (40.0, -280.0, 220.0),
    ]):
        img, _, _, _ = _render_synthetic_xl_platter_image(
            inverted=True,
            width=1200,
            height=900,
            fx_true=920.0,
            fy_true=920.0,
            cam_pos_mm=eye,
        )
        p = tmp_path / f"inv_{idx}.jpg"
        cv2.imwrite(str(p), img)
        paths.append(p)

    out_dir = tmp_path / "lens_out"
    out_dir.mkdir()
    res = lens_calibration.calibrate_lens_from_mat_images(
        paths,
        profile_name="inv_test",
        save_dir=out_dir,
        preset_name="xl_450",
        max_detect_dim=1200,
    )
    assert res["frames_used"] >= 4
    assert res["rms_reproj_px"] < 5.0


def test_mesh_metrology_ortho_inverted_detector_helper_sanity() -> None:
    assert hasattr(mesh_metrology, "calibrate_and_export_mesh")
    # Build a synthetic inverted flat platter texture + quad mesh and verify calibration locks!
    layout = compute_xl_platter_layout()
    aruco_dict = get_aruco_dictionary(layout["dictionary"])
    tex_sz = 1024
    span_mm = 560.0
    tex = np.full((tex_sz, tex_sz, 3), 24, dtype=np.uint8)
    for m in layout["markers"].values():
        mid = int(m["id"])
        corners_3d = np.asarray(m["corners_mm"], dtype=np.float64)
        c_tl, c_tr, _c_br, c_bl = corners_3d
        u_vec = (c_tr - c_tl) / 7.0
        v_vec = (c_bl - c_tl) / 7.0
        grid = cv2.aruco.generateImageMarker(aruco_dict, mid, 7)
        for r in range(7):
            for c in range(7):
                if int(grid[r, c]) < 128:
                    p0 = c_tl + c * u_vec + r * v_vec
                    quad = np.array([p0, p0 + u_vec, p0 + u_vec + v_vec, p0 + v_vec], dtype=np.float64)
                    px = np.column_stack([
                        (quad[:, 0] + span_mm / 2.0) / span_mm * (tex_sz - 1),
                        (span_mm / 2.0 - quad[:, 1]) / span_mm * (tex_sz - 1),
                    ])
                    cv2.fillConvexPoly(tex, np.round(px).astype(np.int32), (242, 242, 242))

    # Quick polarity check using vision_pipeline's shared detector logic on the exact inverted texture
    det = mesh_metrology._get_aruco_detector("DICT_5X5_250")
    gray = cv2.cvtColor(tex, cv2.COLOR_RGB2GRAY)
    assert det.detectMarkers(gray)[1] is None or len(det.detectMarkers(gray)[1]) == 0
    _, ids_inv, _ = det.detectMarkers(cv2.bitwise_not(gray))
    assert ids_inv is not None and len(ids_inv) >= 20


def test_calibration_channel_isolated_monotonic_sweep_and_auth_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Auth matrix explicitly covers all 3 new calibration routes
    policy_keys = {(p.method, p.path_template) for p in auth_matrix.ROUTE_AUTH_MATRIX}
    assert ("GET", "/api/rig/calibrate/status") in policy_keys
    assert ("POST", "/api/rig/calibrate/stop") in policy_keys
    assert ("POST", "/api/rig/calibrate/upload") in policy_keys

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    # Create a real scan project and verify calibration NEVER adds frames to it
    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Keep Clean Project"}).json()["id"]
        st0 = client.get("/api/rig/calibrate/status")
        assert st0.status_code == 200
        assert st0.json()["phone_connected"] is False

        # Connect fake phone on dedicated `_rig_calibration` WS channel with zero project open
        captured_moves: List[tuple[float, float]] = []
        sent_capture_cmds: List[Dict[str, Any]] = []
        synth_img, _, _, _ = _render_synthetic_xl_platter_image(inverted=True)
        ok_jpg, jpg_buf = cv2.imencode(".jpg", synth_img)
        assert ok_jpg
        jpg_bytes = jpg_buf.tobytes()

        monkeypatch.setattr(server.hub.rig, "connected", True)
        monkeypatch.setattr(server.hub.rig, "arm_homed", True)
        monkeypatch.setattr(server.hub.rig, "rig_profile", "xl_450")
        monkeypatch.setattr(server.hub.rig, "turntable_deg", 0.0)
        monkeypatch.setattr(server, "_RIG_CAL_PRELOAD_SETTLE_S", 0.0)
        monkeypatch.setattr(server, "_RIG_CAL_ARM_SETTLE_S", 0.0)
        monkeypatch.setattr(server, "_RIG_CAL_SHOT_SETTLE_S", 0.0)

        async def _fake_move(*, turntable_deg: float | None = None, arm_deg: float | None = None) -> Dict[str, Any]:
            if turntable_deg is not None:
                server.hub.rig.turntable_deg = float(turntable_deg)
            if arm_deg is not None:
                server.hub.rig.arm_deg = float(arm_deg)
            captured_moves.append((float(server.hub.rig.turntable_deg), float(server.hub.rig.arm_deg)))
            return server.hub.rig.status_dict()

        async def _fake_home() -> Dict[str, Any]:
            return server.hub.rig.status_dict()

        monkeypatch.setattr(server.hub.rig, "move", _fake_move)
        monkeypatch.setattr(server.hub.rig, "home", _fake_home)

        fake_ws = object()
        fake_meta: Dict[str, Any] = {
            "client_id": "test_phone",
            "role": "single",
            "device_name": "Test iPhone",
            "send_lock": asyncio.Lock(),
            "calibration_channel_supported": True,
            "ready": True,
        }

        async def _fake_send_text_locked(_ws: Any, _meta: Dict[str, Any], text: str, *, timeout: float = 8.0) -> None:
            msg = json.loads(text)
            if msg.get("type") == "capture_photo":
                sent_capture_cmds.append(msg)
                # Simulate phone uploading directly to `/api/rig/calibrate/upload`
                run_id = msg["run_id"]
                pair_id = msg["pair_id"]
                rec = {
                    "id": f"cal_{pair_id}",
                    "pair_id": pair_id,
                    "rig_pose": server.hub.calibration_poses.pop((run_id, pair_id), None),
                    "camera_meta": {"focus_lens_position": 0.58},
                    "analysis": {
                        "quality": {"sharpness_global": 240.0},
                        "pose": {
                            "pose_valid": True,
                            "detected_markers": 24,
                            "marker_polarity": "inverted",
                            "mat_layout": "xl_450_platter",
                            "camera_pos_mm": [
                                370.0 * math.cos(math.radians(server.hub.rig.arm_deg)) * math.cos(math.radians(server.hub.rig.turntable_deg)),
                                370.0 * math.cos(math.radians(server.hub.rig.arm_deg)) * math.sin(math.radians(server.hub.rig.turntable_deg)),
                                80.0 + 370.0 * math.sin(math.radians(server.hub.rig.arm_deg)),
                            ],
                        },
                    },
                }
                waiter = server.hub.calibration_waiters.get((run_id, pair_id))
                if waiter is not None:
                    ev, rec_list = waiter
                    rec_list.append(rec)
                    ev.set()

        monkeypatch.setattr(server.hub, "_send_text_locked", _fake_send_text_locked)
        server.hub.clients[server.RIG_CALIBRATION_WS_ID] = {fake_ws: fake_meta}

        try:
            # Verify traversal / invalid run_id refused cleanly on upload endpoint
            r_bad_run = client.post(
                "/api/rig/calibrate/upload",
                data={"run_id": "../evil", "pair_id": "p1"},
                files={"file": ("shot.jpg", jpg_bytes, "image/jpeg")},
            )
            assert r_bad_run.status_code == 400

            r_cal = client.post("/api/rig/calibrate", json={"mat_preset": "xl_450"})
            assert r_cal.status_code == 200, r_cal.text
            cal = r_cal.json()["rig_calibration"]
            assert cal["backlash_preloaded"] is True
            assert cal["marker_polarity"] == "inverted"
            assert "focus_position" not in (cal.get("device_fingerprint") or {})

            # Verify monotonic forward turntable sweep (preload + 20 shots across 4 rings, zero reversal!)
            tt_seq = [m[0] for m in captured_moves]
            assert tt_seq[0] == 15.0
            assert all(b >= a for a, b in zip(tt_seq, tt_seq[1:], strict=False))
            arm_moves = [m[1] for m in captured_moves]
            arm_pairs = list(zip(arm_moves, arm_moves[1:], strict=False))
            assert (39.0, 42.0) in arm_pairs
            assert (25.0, 28.0) in arm_pairs
            assert (28.0, 50.0) in arm_pairs
            assert (50.0, 65.0) in arm_pairs
            shot_arms = [d["arm_deg"] for d in cal["per_frame_diagnostics"]]
            assert shot_arms == [42.0] * 5 + [28.0] * 5 + [50.0] * 5 + [65.0] * 5
            assert len(sent_capture_cmds) == 20
            assert sent_capture_cmds[0]["upload_path"] == "/api/rig/calibrate/upload"
            assert sent_capture_cmds[0]["purpose"] == "rig_calibration"
            assert sent_capture_cmds[0]["refocus_sweep"] is True
            assert all(c["refocus_sweep"] is False for c in sent_capture_cmds[1:])
            assert cal["per_frame_diagnostics"]
            assert len(cal["per_frame_diagnostics"]) == 20
            assert "_per_frame_map" not in cal
            assert cal["elevation_count"] == 4
            assert cal["calibration_focus_positions"] == [0.58] * 20
            d0 = cal["per_frame_diagnostics"][0]
            d1 = cal["per_frame_diagnostics"][1]
            assert d0["focus_lens_position"] == 0.58
            for field in ("r_xy_mm", "z_mm", "azimuth_deg", "elevation_deg", "move_elapsed_s"):
                assert d0[field] is not None and math.isfinite(float(d0[field]))
            assert d0["d_az_deg"] is None
            assert d1["d_az_deg"] is not None and math.isfinite(float(d1["d_az_deg"]))
            assert abs(float(d1["d_az_deg"]) - 72.0) < 0.5
            assert cal["turntable_step_audit"]["detected"] is False
            assert cal["turntable_step_audit"]["slip_count"] == 0

            # Verify ephemeral work dir cleaned up and project has ZERO frames added!
            assert not (tmp_path / "_rig_calibration_work").exists()
            proj_after = client.get(f"/api/sessions/{sid}").json()
            assert len(proj_after["frames"]) == 0
            assert "rig_calibration" not in proj_after or proj_after["rig_calibration"] is None
            assert (tmp_path / "_rig_calibration.json").is_file()
            assert (tmp_path / "_rig_calibration_last_attempt.json").is_file()

            # Ensure `_rig_calibration*` never leaks into /api/sessions list
            sessions = client.get("/api/sessions").json()
            assert all(not s["id"].startswith("_") for s in sessions)
        finally:
            server.hub.clients.pop(server.RIG_CALIBRATION_WS_ID, None)


def _synth_rig_frame_entries(
    *,
    elevations: tuple[float, ...],
    angle_scale_true: float = 1.049,
    sag_cos_true: float = 0.0,
    fx_true: float = 2910.0,
    k1_true: float = 0.045,
    k2_true: float = -0.09,
    marker_noise_mm: float = 0.0,
    mixed_ring1_8k: bool = False,
    cx_offset_px: float = 0.0,
    cy_offset_px: float = 0.0,
    rot_axis_az_offset_deg: float = 0.0,
    shots_per_ring: int = 6,
    seed: int = 7,
) -> tuple[List[Dict[str, Any]], np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    center_true = np.array([0.8, -0.6, 0.0], dtype=np.float64)
    axis_true = np.array([0.004, -0.003, 1.0], dtype=np.float64)
    axis_true /= np.linalg.norm(axis_true)
    arm_axis_true = np.array([0.93, 0.367, 0.0], dtype=np.float64)
    arm_axis_true -= np.dot(arm_axis_true, axis_true) * axis_true
    arm_axis_true /= np.linalg.norm(arm_axis_true)
    pivot_true = np.array([1.2, -0.9, 60.0], dtype=np.float64)
    cam_off_true = np.cross(np.array([0.0, 0.0, 1.0]), arm_axis_true)
    cam_off_true -= np.dot(cam_off_true, arm_axis_true) * arm_axis_true
    cam_off_true = cam_off_true / np.linalg.norm(cam_off_true) * 370.0

    # Camera looking toward (0,0,0) at arm_deg=0
    eye0 = pivot_true + cam_off_true
    fwd0 = -eye0 / np.linalg.norm(eye0)
    right0 = np.cross(fwd0, np.array([0.0, 0.0, 1.0]))
    right0 /= np.linalg.norm(right0)
    down0 = np.cross(fwd0, right0)
    R_m2c0 = np.vstack([right0, down0, fwd0])
    R_c2a_true = R_m2c0.T

    layout = compute_xl_platter_layout()
    w4, h4 = 4032, 3024
    K4 = np.array(
        [[fx_true, 0.0, w4 / 2.0 + cx_offset_px], [0.0, fx_true, h4 / 2.0 + cy_offset_px], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    dist_true = np.array([k1_true, k2_true, 0.0, 0.0, 0.0], dtype=np.float64)
    K_exif = np.array([[fx_true * 0.96, 0.0, w4 / 2.0], [0.0, fx_true * 0.96, h4 / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    entries: List[Dict[str, Any]] = []
    arm_rot_axis_true = rig_kinematics._arm_rot_axis(arm_axis_true, axis_true, rot_axis_az_offset_deg)
    step_deg = 360.0 / float(shots_per_ring)
    for r_idx, arm_deg in enumerate(elevations):
        eff_arm = rig_kinematics._effective_arm_angle_deg(arm_deg, angle_scale_true, sag_cos_true)
        R_arm_pos = rig_kinematics._rodrigues_matrix(arm_axis_true, math.radians(eff_arm))
        R_arm_rot = rig_kinematics._rodrigues_matrix(arm_rot_axis_true, math.radians(eff_arm))
        for k in range(shots_per_ring):
            tt_deg = k * step_deg
            R_tt = rig_kinematics._rodrigues_matrix(axis_true, math.radians(tt_deg))
            cam_pos = center_true + R_tt @ ((pivot_true + R_arm_pos @ cam_off_true) - center_true)
            R_c2m = R_tt @ R_arm_rot @ R_c2a_true
            R_m2c = R_c2m.T
            t_m2c = -R_m2c @ cam_pos
            rvec, _ = cv2.Rodrigues(R_m2c)

            obj_pts = []
            img_pts = []
            for m in layout["markers"].values():
                c_mm = np.asarray(m["corners_mm"], dtype=np.float64)
                if marker_noise_mm > 0.0:
                    c_obs_mm = c_mm + rng.normal(0.0, marker_noise_mm, size=c_mm.shape)
                else:
                    c_obs_mm = c_mm
                p2d, _ = cv2.projectPoints(c_obs_mm, rvec, t_m2c, K4, dist_true)
                p2d = p2d.reshape(-1, 2)
                # Keep markers inside the 4032x3024 frame (simulates realistic partial 1.0x FOV!)
                if np.all((p2d[:, 0] >= 20.0) & (p2d[:, 0] <= w4 - 20.0) & (p2d[:, 1] >= 20.0) & (p2d[:, 1] <= h4 - 20.0)):
                    obj_pts.extend(c_mm.tolist())
                    img_pts.extend(p2d.tolist())
            if len(obj_pts) < 12:
                continue
            scale_in = 2.0 if (mixed_ring1_8k and r_idx == 0) else 1.0
            img_arr = np.asarray(img_pts, dtype=np.float64) * scale_in
            K_in = K_exif.copy()
            K_in[0, :] *= scale_in
            K_in[1, :] *= scale_in
            entries.append({
                "rig_pose": {"turntable_deg": tt_deg, "arm_deg": arm_deg},
                "obj_pts_mm": obj_pts,
                "img_pts_px": img_arr.tolist(),
                "image_size": [int(w4 * scale_in), int(h4 * scale_in)],
                "K_init": K_in.tolist(),
                "marker_polarity": "inverted",
                "mat_layout": "xl_450_platter",
                "frame_id": f"r{r_idx + 1}_{k + 1}",
                "detected_markers": len(obj_pts) // 4,
            })
    return entries, center_true, axis_true, pivot_true, arm_axis_true, cam_off_true, R_c2a_true


def test_solve_rig_kinematics_recovers_angle_scale_2ring_and_3ring() -> None:
    for elevs in ((20.0, 48.0), (28.0, 44.0, 60.0)):
        entries, c_t, a_t, p_t, u_t, off_t, R_c2a_t = _synth_rig_frame_entries(
            elevations=elevs,
            angle_scale_true=1.049,
            k1_true=0.0,
            k2_true=0.0,
        )
        obs = []
        for arm_deg in elevs:
            R_arm = rig_kinematics._rodrigues_matrix(u_t, math.radians(1.049 * arm_deg))
            for k in range(6):
                tt_deg = k * 60.0
                R_tt = rig_kinematics._rodrigues_matrix(a_t, math.radians(tt_deg))
                cam_pos = c_t + R_tt @ ((p_t + R_arm @ off_t) - c_t)
                R_c2m = R_tt @ R_arm @ R_c2a_t
                R_m2c = R_c2m.T
                t_m2c = -R_m2c @ cam_pos
                T = np.eye(4, dtype=np.float64)
                T[:3, :3] = R_m2c
                T[:3, 3] = t_m2c
                obs.append({"turntable_deg": tt_deg, "arm_deg": arm_deg, "T_mat_to_cam": T.tolist()})
        assert len(entries) >= 10
        cal = rig_kinematics.solve_rig_kinematics(obs)
        assert abs(float(cal["elevation_arm"]["angle_scale"]) - 1.049) < 0.003
        assert abs(float(cal["elevation_arm"]["axis_unit"][2])) < 0.02
        assert cal["rotation_rms_deg"] < 0.05
        assert cal["rms_mm"] < 0.05
        # predict_camera_pose honors angle_scale
        pred = np.asarray(rig_kinematics.predict_camera_pose(cal, 137.0, 52.0)["camera_center_mm"])
        R_arm_h = rig_kinematics._rodrigues_matrix(u_t, math.radians(1.049 * 52.0))
        R_tt_h = rig_kinematics._rodrigues_matrix(a_t, math.radians(137.0))
        expected = c_t + R_tt_h @ ((p_t + R_arm_h @ off_t) - c_t)
        assert float(np.linalg.norm(pred - expected)) < 0.15


def test_joint_intrinsics_normalizes_mixed_8k_and_4k_rings() -> None:
    entries, *_ = _synth_rig_frame_entries(
        elevations=(28.0, 44.0),
        angle_scale_true=1.049,
        mixed_ring1_8k=True,
    )
    assert len(entries) == 12
    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    assert len(refined_obs) == 12
    assert solved["frame_count"] == 12
    assert solved["image_size"] in ([4032, 3024], [8064, 6048])


def test_refine_rig_kinematics_bundle_3ring_noisy_partial_fov() -> None:
    entries, *_ = _synth_rig_frame_entries(
        elevations=(28.0, 44.0, 60.0),
        angle_scale_true=1.049,
        fx_true=2910.0,
        k1_true=0.045,
        k2_true=-0.09,
        marker_noise_mm=0.25,
    )
    assert len(entries) == 18
    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    cal_stage2 = rig_kinematics.solve_rig_kinematics(refined_obs)
    cal_ba = rig_kinematics.refine_rig_kinematics_bundle(cal_stage2, entries, solved)
    assert cal_ba["bundle_adjusted"] is True
    # 0.25 mm 3D corner noise at ~410 mm & fx=2910 has a Cramér-Rao floor of ~2.5 px / ~0.35 mm.
    assert cal_ba["kinematic_reproj_rms_4k_px"] < 3.0
    assert cal_ba["kinematic_surface_rms_mm"] < 0.45
    assert cal_ba["status"] in ("green", "amber")
    assert cal_ba["valid"] is True
    assert abs(float(cal_ba["elevation_arm"]["angle_scale"]) - 1.049) < 0.01
    assert "arm_scale_note" in cal_ba
    assert len(cal_ba["_per_frame_map"]) == 18


def test_detect_mat_pose_4k_focal_refinement_threshold() -> None:
    # Build a 4032x3024 synthetic platter with a 6% short EXIF focal guess so error sits around 5-8 px
    fx_true = 2910.0
    img, _K_true, _, _ = _render_synthetic_xl_platter_image(
        inverted=True,
        width=4032,
        height=3024,
        fx_true=fx_true,
        fy_true=fx_true,
        cam_pos_mm=(-90.0, 260.0, 340.0),
    )
    K_short = np.array([[fx_true * 0.94, 0.0, 2016.0], [0.0, fx_true * 0.94, 1512.0], [0.0, 0.0, 1.0]])
    pose_no_ref = vision_pipeline.detect_mat_pose(img, K_short, preset_name="xl_450", refine_focal=False)
    pose_ref = vision_pipeline.detect_mat_pose(img, K_short, preset_name="xl_450", refine_focal=True)
    assert pose_no_ref["pose_valid"] is True
    assert pose_ref["pose_valid"] is True
    assert pose_ref["reproj_error_px"] <= pose_no_ref["reproj_error_px"]


def test_refine_rig_kinematics_bundle_compensates_nonlinear_gravity_sag() -> None:
    # Gravity sag is enabled only with >= 4 elevation rings (3 rings are collinear with angle_scale).
    entries, c_t, a_t, p_t, u_t, off_t, _R_c2a_t = _synth_rig_frame_entries(
        elevations=(20.0, 36.0, 50.0, 64.0),
        angle_scale_true=0.85,
        sag_cos_true=-18.0,
        fx_true=2910.0,
        k1_true=0.045,
        k2_true=-0.09,
        marker_noise_mm=0.0,
    )
    assert len(entries) == 24
    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    cal_stage2 = rig_kinematics.solve_rig_kinematics(refined_obs)
    cal_ba = rig_kinematics.refine_rig_kinematics_bundle(cal_stage2, entries, solved)
    assert cal_ba["bundle_adjusted"] is True
    assert cal_ba["status"] == "green"
    assert cal_ba["valid"] is True
    assert cal_ba["kinematic_reproj_rms_4k_px"] < 1.0
    assert cal_ba["kinematic_surface_rms_mm"] < 0.20
    assert abs(float(cal_ba["elevation_arm"]["sag_cos_deg"]) - (-18.0)) < 2.5
    assert "sag_cos_deg" in (cal_ba.get("arm_scale_note") or "")

    # Held-out prediction at arm_deg=52.0 honors both angle_scale and sag_cos_deg
    eff_52 = rig_kinematics._effective_arm_angle_deg(52.0, 0.85, -18.0)
    R_arm_h = rig_kinematics._rodrigues_matrix(u_t, math.radians(eff_52))
    R_tt_h = rig_kinematics._rodrigues_matrix(a_t, math.radians(137.0))
    expected = c_t + R_tt_h @ ((p_t + R_arm_h @ off_t) - c_t)
    pred = np.asarray(rig_kinematics.predict_camera_pose(cal_ba, 137.0, 52.0)["camera_center_mm"])
    assert float(np.linalg.norm(pred - expected)) < 0.50


def test_3ring_calibration_disables_sag_cos_deg_collinearity() -> None:
    entries, *_ = _synth_rig_frame_entries(
        elevations=(22.0, 42.0, 62.0),
        angle_scale_true=1.069,
        sag_cos_true=0.0,
        fx_true=2856.0,
        k1_true=0.14,
        k2_true=-0.44,
        marker_noise_mm=0.20,
    )
    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    cal_stage2 = rig_kinematics.solve_rig_kinematics(refined_obs)
    assert cal_stage2["elevation_arm"]["sag_cos_deg"] == 0.0
    cal_ba = rig_kinematics.refine_rig_kinematics_bundle(cal_stage2, entries, solved)
    assert cal_ba["elevation_arm"]["sag_cos_deg"] == 0.0
    assert abs(float(cal_ba["elevation_arm"]["angle_scale"]) - 1.069) < 0.015


def test_detect_turntable_step_slips_flags_real_world_skips_and_passes_clean_rings() -> None:
    clean_rows = [
        {"pair_id": f"r1_{i + 1}", "arm_deg": 28.0, "tt_deg": 100.0 + i * 60.0, "d_az_deg": None if i == 0 else 60.05}
        for i in range(6)
    ] + [
        {"pair_id": f"r2_{i + 1}", "arm_deg": 44.0, "tt_deg": 460.0 + i * 60.0, "d_az_deg": None if i == 0 else 59.85}
        for i in range(6)
    ]
    clean_audit = rig_kinematics.detect_turntable_step_slips(clean_rows)
    assert clean_audit["detected"] is False
    assert clean_audit["slip_count"] == 0
    assert clean_audit["warning"] is None

    slip_rows = [
        {"pair_id": "rcal_r3_01", "arm_deg": 60.0, "tt_deg": 5775.0, "d_az_deg": None},
        {"pair_id": "rcal_r3_02", "arm_deg": 60.0, "tt_deg": 5835.0, "d_az_deg": 55.61},
        {"pair_id": "rcal_r3_03", "arm_deg": 60.0, "tt_deg": 5895.0, "d_az_deg": 59.68},
        {"pair_id": "rcal_r3_04", "arm_deg": 60.0, "tt_deg": 5955.0, "d_az_deg": 60.55},
        {"pair_id": "rcal_r3_05", "arm_deg": 60.0, "tt_deg": 6015.0, "d_az_deg": 60.02},
        {"pair_id": "rcal_r3_06", "arm_deg": 60.0, "tt_deg": 6075.0, "d_az_deg": 56.72},
    ]
    slip_audit = rig_kinematics.detect_turntable_step_slips(slip_rows)
    assert slip_audit["detected"] is True
    assert slip_audit["slip_count"] == 2
    assert math.isclose(float(slip_audit["max_slip_deg"]), 4.39, abs_tol=1e-2)
    assert slip_audit["warning"] and "rcal_r3_02" in slip_audit["warning"]


def test_calibrate_and_export_mesh_falls_back_to_rig_kinematics_when_no_aruco_visible(tmp_path: Path) -> None:
    """When detect_aruco_mat=True yields zero markers (e.g. 1.5x/2x zoom crop), RealityKit falls back to rig_camera_poses_mm."""
    import json
    import trimesh
    from backend import mesh_metrology

    # Build a synthetic unit-scale box centered at (0, 0, 0.5) inside a 1x1x1 RK space
    raw_dir = tmp_path / "rk_raw"
    raw_dir.mkdir()
    box = trimesh.creation.box(extents=[0.4, 0.4, 0.6])
    box.apply_translation([0.0, 0.0, 0.3])
    box.export(raw_dir / "model.obj")

    # Known Sim(3): scale=100 mm/unit, identity rotation, zero translation
    scale_true = 100.0
    poses_rk = []
    rig_poses_mm = {}
    for idx in range(8):
        ang = math.radians(idx * 45.0)
        c_mm = [300.0 * math.cos(ang), 300.0 * math.sin(ang), 200.0]
        c_rk = [v / scale_true for v in c_mm]
        fname = f"frame_{idx:02d}.jpg"
        poses_rk.append({"filename": fname, "position": c_rk, "rotation_xyzw": [0.0, 0.0, 0.0, 1.0]})
        rig_poses_mm[fname] = {"camera_center_mm": c_mm}
    rk_poses_path = tmp_path / "rk_poses.json"
    rk_poses_path.write_text(json.dumps({"poses": poses_rk}), encoding="utf-8")

    out_dir = tmp_path / "out"
    report = mesh_metrology.calibrate_and_export_mesh(
        raw_dir,
        out_dir,
        preset_name="xl_450",
        detect_aruco_mat=True,
        rk_poses_path=rk_poses_path,
        frame_aruco_poses={},
        rig_camera_poses_mm=rig_poses_mm,
        export_alt_formats=False,
    )
    assert report["calibrated"] is True
    assert report["calibration_method"] == "pose_direct_rig_kinematics_sim3"
    assert report["markers_detected_on_mesh"] == 0
    assert math.isclose(float(report["scale_factor_applied"]), scale_true, rel_tol=1e-3)


def test_center_puck_layout_3mf_card_and_endpoints(tmp_path: Path) -> None:
    """Removable Ø110 mm center calibration puck/card: 12/12 ArUco detection (<0.25 mm error), watertight .3mf, and API."""
    import io
    import json
    import zipfile
    import trimesh
    from xml.etree import ElementTree as ET
    from fastapi.testclient import TestClient
    from backend import calibration_mat as cm
    from backend.server import app

    puck_layout = cm.compute_center_puck_layout()
    assert puck_layout["preset"]["name"] == "center_puck"
    assert puck_layout["marker_count"] == 12
    assert set(puck_layout["markers"].keys()) == {str(i) for i in range(140, 152)}

    std_layout = cm.compute_mat_layout("standard")
    paper_xl = cm.compute_mat_layout("xl_450")
    assert cm.select_matching_layout(std_layout, [140, 141, 148])["preset"]["name"] == "center_puck"
    assert cm.select_matching_layout(paper_xl, [140, 144, 151])["preset"]["name"] == "center_puck"
    assert cm.select_matching_layout(paper_xl, [100, 101, 102])["preset"]["name"] == "xl_450_platter"
    assert cm.select_matching_layout(paper_xl, [0, 1, 2, 3])["preset"]["name"] == "xl_450"

    # 1. Multi-color .3mf watertightness, Bambu config, and bottom-face 12/12 ArUco accuracy
    raw_3mf = cm.build_multicolor_calibration_mat_3mf("center_puck")
    with zipfile.ZipFile(io.BytesIO(raw_3mf), "r") as zf:
        names = set(zf.namelist())
        assert "Metadata/project_settings.config" in names
        assert "Metadata/model_settings.config" in names
        obj_xml = ET.fromstring(zf.read("3D/Objects/object_1.model"))
    ns = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}
    meshes = {}
    for obj in obj_xml.findall(".//m:object", ns):
        verts = np.array(
            [[float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])] for v in obj.findall(".//m:vertex", ns)],
            dtype=np.float64,
        )
        faces = np.array(
            [[int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"])] for t in obj.findall(".//m:triangle", ns)],
            dtype=np.int64,
        )
        meshes[obj.attrib["name"]] = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    assert meshes["Matte_White_Base"].is_watertight is True
    assert meshes["Matte_Black_ArUco_Inlay"].is_watertight is True

    b_m = meshes["Matte_Black_ArUco_Inlay"]
    f_verts = b_m.vertices[b_m.faces]
    bot_tris = f_verts[np.max(np.abs(f_verts[:, :, 2]), axis=1) < 0.05]
    res = 1600
    span_mm = 116.0
    img_3mf = np.full((res, res), 250, dtype=np.uint8)
    for tri in bot_tris:
        # Undo face-down 180° X flip to recover top-down (+X right, +Y up) coordinates
        px = np.round((tri[:, 0] + span_mm / 2.0) / span_mm * (res - 1)).astype(np.int32)
        py = np.round((span_mm / 2.0 + tri[:, 1]) / span_mm * (res - 1)).astype(np.int32)
        cv2.fillConvexPoly(img_3mf, np.stack([px, py], axis=-1), 10)
    det = cv2.aruco.ArucoDetector(cm.get_aruco_dictionary("DICT_5X5_250"), cv2.aruco.DetectorParameters())
    corners, ids, _ = det.detectMarkers(img_3mf)
    assert ids is not None and {int(i) for i in ids.reshape(-1)} == set(range(140, 152))
    max_err_3mf = 0.0
    for c_arr, mid_val in zip(corners, ids.reshape(-1), strict=True):
        expected = np.asarray(puck_layout["markers"][str(int(mid_val))]["corners_mm"], dtype=np.float64)[:, :2]
        c2d = c_arr.reshape(4, 2)
        got = np.column_stack([
            -span_mm / 2.0 + (c2d[:, 0] / (res - 1)) * span_mm,
            span_mm / 2.0 - (c2d[:, 1] / (res - 1)) * span_mm,
        ])
        max_err_3mf = max(max_err_3mf, float(np.max(np.linalg.norm(got - expected, axis=1))))
    assert max_err_3mf < 0.25, f"Center puck .3mf corner error too high: {max_err_3mf:.3f} mm"

    # 2. Printable 300 DPI PNG + vector Letter PDF + JSON spec
    card = cm.generate_center_puck_card_files(tmp_path, paper="letter", dpi=300)
    assert card["pdf"].read_bytes().startswith(b"%PDF-")
    json_data = json.loads(card["json"].read_text(encoding="utf-8"))
    assert json_data["marker_count"] == 12
    img_card = cv2.imread(str(card["png"]), cv2.IMREAD_GRAYSCALE)
    assert img_card is not None
    c_card, ids_card, _ = det.detectMarkers(img_card)
    assert ids_card is not None and {int(i) for i in ids_card.reshape(-1)} == set(range(140, 152))
    px_per_mm = 300.0 / 25.4
    half_canvas_mm = 116.0 / 2.0
    max_err_png = 0.0
    for c_arr, mid_val in zip(c_card, ids_card.reshape(-1), strict=True):
        expected = np.asarray(puck_layout["markers"][str(int(mid_val))]["corners_mm"], dtype=np.float64)[:, :2]
        c2d = c_arr.reshape(4, 2)
        got = np.column_stack([
            c2d[:, 0] / px_per_mm - half_canvas_mm,
            half_canvas_mm - c2d[:, 1] / px_per_mm,
        ])
        max_err_png = max(max_err_png, float(np.max(np.linalg.norm(got - expected, axis=1))))
    assert max_err_png < 0.25, f"Center puck PNG corner error too high: {max_err_png:.3f} mm"

    # 3. REST API routes
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        r_3mf = client.get("/api/calibration-mat/3mf?preset=center_puck")
        assert r_3mf.status_code == 200 and r_3mf.headers["content-type"].startswith("model/3mf")
        r_pdf = client.get("/api/calibration-mat?preset=center_puck&paper=letter")
        assert r_pdf.status_code == 200 and r_pdf.headers["content-type"].startswith("application/pdf")
        r_bad = client.get("/api/calibration-mat?preset=center_puck&paper=poster")
        assert r_bad.status_code == 400


def test_joint_intrinsics_and_bundle_recover_offcenter_principal_point() -> None:
    w4, h4 = 4032, 3024
    cx_off, cy_off = 48.0, -36.0
    entries, *_ = _synth_rig_frame_entries(
        elevations=(42.0, 28.0, 60.0),
        angle_scale_true=1.045,
        fx_true=2910.0,
        k1_true=0.045,
        k2_true=-0.09,
        cx_offset_px=cx_off,
        cy_offset_px=cy_off,
        marker_noise_mm=0.0,
    )
    assert len(entries) == 18
    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    assert abs(float(solved["K"][0][2]) - (w4 / 2.0 + cx_off)) < 3.0
    assert abs(float(solved["K"][1][2]) - (h4 / 2.0 + cy_off)) < 3.0

    cal_stage2 = rig_kinematics.solve_rig_kinematics(refined_obs)
    cal_ba = rig_kinematics.refine_rig_kinematics_bundle(cal_stage2, entries, solved)
    assert cal_ba["bundle_adjusted"] is True
    assert cal_ba["status"] == "green"
    assert cal_ba["valid"] is True
    assert cal_ba["kinematic_reproj_rms_4k_px"] < 1.0
    assert cal_ba["kinematic_surface_rms_mm"] < 0.20
    K_fin = cal_ba["solved_intrinsics"]["K"]
    assert abs(float(K_fin[0][2]) - (w4 / 2.0 + cx_off)) < 3.0
    assert abs(float(K_fin[1][2]) - (h4 / 2.0 + cy_off)) < 3.0


def test_analyze_frame_high_precision_fullres_corner_refinement(tmp_path: Path) -> None:
    img, _K_true, _, _ = _render_synthetic_xl_platter_image(
        inverted=True,
        width=4032,
        height=3024,
        fx_true=2910.0,
        fy_true=2910.0,
        cam_pos_mm=(-90.0, 260.0, 340.0),
    )
    img_path = tmp_path / "xl_4k.jpg"
    cv2.imwrite(str(img_path), img, [int(cv2.IMWRITE_JPEG_QUALITY), 96])
    analysis = vision_pipeline.analyze_frame(
        img_path,
        preset_name="xl_450",
        return_correspondences=True,
        high_precision=True,
    )
    pose = analysis["pose"]
    assert pose["pose_valid"] is True
    assert pose["detected_markers"] >= 16
    assert pose["reproj_error_px"] < 1.5
    assert pose["_correspondences"]["image_size"] == [4032, 3024]


def test_failed_calibration_preserves_valid_file_and_writes_last_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    valid_seed = {
        "valid": True,
        "status": "green",
        "rms_mm": 0.22,
        "saved": True,
        "note": "keep-existing-valid",
    }
    valid_path = tmp_path / "_rig_calibration.json"
    valid_path.write_text(json.dumps(valid_seed, indent=2), encoding="utf-8")

    def _fake_fail_solver(_observations: Any, **_kwargs: Any) -> Dict[str, Any]:
        return {
            "valid": False,
            "status": "fail",
            "rms_mm": 4.2,
            "per_frame_diagnostics": [],
        }

    monkeypatch.setattr(rig_kinematics, "solve_rig_kinematics", _fake_fail_solver)

    obs = [
        {"turntable_deg": float(k * 60), "arm_deg": 42.0, "camera_center_mm": [280.0, 0.0, 260.0]}
        for k in range(6)
    ]
    with TestClient(server.app) as client:
        resp = client.post("/api/rig/calibrate", json={"observations": obs, "auto_capture": False})
        assert resp.status_code == 200, resp.text
        body = resp.json()["rig_calibration"]
        assert body["status"] == "fail"
        assert body["saved"] is False

    kept = json.loads(valid_path.read_text(encoding="utf-8"))
    assert kept == valid_seed
    last_attempt_path = tmp_path / "_rig_calibration_last_attempt.json"
    assert last_attempt_path.is_file()
    last_attempt = json.loads(last_attempt_path.read_text(encoding="utf-8"))
    assert last_attempt["status"] == "fail"
    assert last_attempt["saved"] is False
    assert last_attempt["rms_mm"] == 4.2


def test_refine_rig_kinematics_bundle_recovers_arm_rot_axis_az_offset_and_prunes_spike_corners() -> None:
    entries, c_t, a_t, p_t, u_t, off_t, R_c2a_t = _synth_rig_frame_entries(
        elevations=(42.0, 28.0, 50.0, 60.0),
        angle_scale_true=1.016,
        sag_cos_true=0.0,
        fx_true=2910.0,
        k1_true=0.045,
        k2_true=-0.09,
        marker_noise_mm=0.0,
        rot_axis_az_offset_deg=1.35,
        shots_per_ring=5,
    )
    assert len(entries) == 20
    # Inject 4 severe 18 px single-corner glare/border spikes into 4 distinct frames
    for idx in (0, 5, 11, 17):
        pts = np.asarray(entries[idx]["img_pts_px"], dtype=np.float64)
        pts[0, 0] += 18.0
        entries[idx]["img_pts_px"] = pts.tolist()

    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    assert solved["pruned_corner_count"] >= 4
    cal_stage2 = rig_kinematics.solve_rig_kinematics(refined_obs)
    cal_ba = rig_kinematics.refine_rig_kinematics_bundle(cal_stage2, entries, solved)
    assert cal_ba["bundle_adjusted"] is True
    assert cal_ba["status"] == "green"
    assert cal_ba["valid"] is True
    assert cal_ba["elevation_arm"]["sag_cos_deg"] == 0.0
    assert abs(float(cal_ba["elevation_arm"]["rot_axis_az_offset_deg"]) - 1.35) < 0.20
    assert abs(float(cal_ba["elevation_arm"]["angle_scale"]) - 1.016) < 0.006
    assert cal_ba["rms_mm"] < 0.35
    assert cal_ba["rotation_rms_deg"] < 0.10
    assert cal_ba["kinematic_reproj_rms_4k_px"] < 1.0

    # Held-out prediction at (tt=137°, arm=55°) honors decoupled rotation axis azimuth skew
    eff_55 = rig_kinematics._effective_arm_angle_deg(55.0, 1.016, 0.0)
    u_rot_t = rig_kinematics._arm_rot_axis(u_t, a_t, 1.35)
    R_arm_pos_t = rig_kinematics._rodrigues_matrix(u_t, math.radians(eff_55))
    R_arm_rot_t = rig_kinematics._rodrigues_matrix(u_rot_t, math.radians(eff_55))
    R_tt_t = rig_kinematics._rodrigues_matrix(a_t, math.radians(137.0))
    expected_pos = c_t + R_tt_t @ ((p_t + R_arm_pos_t @ off_t) - c_t)
    expected_R_c2m = R_tt_t @ R_arm_rot_t @ R_c2a_t
    pred = rig_kinematics.predict_camera_pose(cal_ba, 137.0, 55.0)
    assert float(np.linalg.norm(np.asarray(pred["camera_center_mm"]) - expected_pos)) < 0.30
    T_pred = np.asarray(pred["T_mat_to_cam"], dtype=np.float64)
    R_pred_c2m = T_pred[:3, :3].T
    cos_err = max(-1.0, min(1.0, 0.5 * (float(np.trace(expected_R_c2m.T @ R_pred_c2m)) - 1.0)))
    assert math.degrees(math.acos(cos_err)) < 0.12
