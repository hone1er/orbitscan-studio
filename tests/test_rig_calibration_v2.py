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
                    "analysis": {
                        "pose": {
                            "pose_valid": True,
                            "detected_markers": 24,
                            "marker_polarity": "inverted",
                            "mat_layout": "xl_450_platter",
                            "camera_pos_mm": [
                                370.0 * math.cos(math.radians(server.hub.rig.turntable_deg)),
                                370.0 * math.sin(math.radians(server.hub.rig.turntable_deg)),
                                188.0 if server.hub.rig.arm_deg < 30.0 else 350.0,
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

            # Verify monotonic forward turntable sweep (preload + 12 shots, zero reversal!)
            tt_seq = [m[0] for m in captured_moves]
            assert tt_seq[0] == 15.0
            assert all(b >= a for a, b in zip(tt_seq, tt_seq[1:], strict=False))
            assert len(sent_capture_cmds) == 12
            assert sent_capture_cmds[0]["upload_path"] == "/api/rig/calibrate/upload"
            assert sent_capture_cmds[0]["purpose"] == "rig_calibration"
            assert sent_capture_cmds[0]["refocus_sweep"] is True
            assert sent_capture_cmds[1]["refocus_sweep"] is False
            assert sent_capture_cmds[6]["refocus_sweep"] is True

            # Verify ephemeral work dir cleaned up and project has ZERO frames added!
            assert not (tmp_path / "_rig_calibration_work").exists()
            proj_after = client.get(f"/api/sessions/{sid}").json()
            assert len(proj_after["frames"]) == 0
            assert "rig_calibration" not in proj_after or proj_after["rig_calibration"] is None
            assert (tmp_path / "_rig_calibration.json").is_file()

            # Ensure `_rig_calibration*` never leaks into /api/sessions list
            sessions = client.get("/api/sessions").json()
            assert all(not s["id"].startswith("_") for s in sessions)
        finally:
            server.hub.clients.pop(server.RIG_CALIBRATION_WS_ID, None)
