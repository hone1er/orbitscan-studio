# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and API tests for 'Aim Rig to Current 3D View' solver and FastAPI route."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from backend import active_vision, active_vision_routes, server


def _make_sample_calibration() -> Dict[str, Any]:
    return {
        "valid": True,
        "turntable": {
            "center_mm": [0.0, 0.0, 0.0],
            "axis_unit": [0.0, 0.0, 1.0],
            "rotation_sign": 1.0,
        },
        "elevation_arm": {
            "pivot_mm": [0.0, 0.0, 0.0],
            "axis_unit": [0.0, -1.0, 0.0],
            "rotation_sign": 1.0,
            "angle_scale": 1.0,
            "sag_cos_deg": 0.0,
        },
        "camera_to_arm_extrinsic": {
            "offset_mm": [280.0, 0.0, 0.0],
            "R_cam_to_arm": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        },
        "solved_intrinsics": {
            "K": [[3000.0, 0.0, 1512.0], [0.0, 3000.0, 2016.0], [0.0, 0.0, 1.0]],
            "image_size": [3024, 4032],
        },
        "device_fingerprint": {"zoom_factor": 1.0},
    }


def _make_frames_orbit(*, r_mm: float = 260.0, az0_deg: float = 30.0, tt_sign: float = -1.0) -> list[Dict[str, Any]]:
    frames: list[Dict[str, Any]] = []
    for tt_deg in (0.0, 90.0, 180.0, 270.0):
        az = math.radians(az0_deg + tt_sign * tt_deg)
        el = math.radians(35.0)
        horiz = r_mm * math.cos(el)
        frames.append(
            {
                "rig_pose": {"turntable_deg": tt_deg, "arm_deg": 35.0},
                "analysis": {
                    "pose": {
                        "pose_valid": True,
                        "camera_center_mm": [
                            horiz * math.cos(az),
                            horiz * math.sin(az),
                            r_mm * math.sin(el),
                        ],
                    }
                },
            }
        )
    return frames


def _setup_session(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sid: str = "scan_aim_01") -> Path:
    scans_dir = tmp_path / "scans"
    sdir = scans_dir / sid
    (sdir / "output").mkdir(parents=True, exist_ok=True)
    session = {
        "id": sid,
        "name": "Aim Test Part",
        "mat_preset": "standard",
        "frames": [],
        "active_scan_pass": 1,
    }
    (sdir / "session.json").write_text(json.dumps(session), encoding="utf-8")
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    server._SESSION_JSON_CACHE.clear()
    return sdir


def _reset_rig_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server.hub.rig, "connected", False)
    monkeypatch.setattr(server.hub.rig, "is_simulated", True)
    monkeypatch.setattr(server.hub.rig, "elev_mode", "servo")
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "turntable_deg", 0.0)
    monkeypatch.setattr(server.hub.rig, "arm_deg", 35.0)
    monkeypatch.setattr(server.hub.rig, "busy", False)
    monkeypatch.setattr(server.hub.rig, "_stop_requested", False)
    monkeypatch.setattr(server.hub.rig, "url", "sim://local")
    monkeypatch.setattr(active_vision_routes, "_ACTIVE_VISION_BUSY_SESSION", None)
    server.hub.auto_scans.clear()


def test_solve_rig_pose_for_view_nominal_and_unwrap() -> None:
    el = math.radians(40.0)
    az = math.radians(140.0)
    view_dir = [math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)]

    res = active_vision.solve_rig_pose_for_view(
        view_dir,
        current_turntable_deg=2520.0,
    )
    assert res["pose_source"] == "nominal_orbit"
    assert abs(res["turntable_deg"] - 140.0) < 0.5
    assert abs(res["arm_deg"] - 40.0) < 0.5
    assert abs(res["unwrapped_turntable_deg"] - 2660.0) < 0.5
    assert res["arm_clamped"] is False
    assert res["arm_clamped_reason"] is None
    assert res["reachable"] is True


def test_solve_rig_pose_for_view_session_frames_sign_and_offset() -> None:
    frames = _make_frames_orbit(r_mm=260.0, az0_deg=30.0, tt_sign=-1.0)
    # Camera at azimuth 300 deg corresponds to tt = 90 deg when az0=30, tt_sign=-1
    el = math.radians(35.0)
    az = math.radians(300.0)
    view_dir = [math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)]

    res = active_vision.solve_rig_pose_for_view(view_dir, session_frames=frames)
    assert res["pose_source"] == "session_frames"
    assert abs(res["turntable_deg"] - 90.0) < 1.0
    assert abs(res["arm_deg"] - 35.0) < 1.0


def test_solve_rig_pose_for_view_rig_calibration_and_cad_transform() -> None:
    cal = _make_sample_calibration()
    # +90 deg Z rotation maps CAD +X to mat +Y (az=90 deg)
    cad_to_mat_90z = [
        [0.0, -1.0, 0.0, 0.0],
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
    el = math.radians(30.0)
    cad_dir = [math.cos(el), 0.0, math.sin(el)]

    res = active_vision.solve_rig_pose_for_view(
        cad_dir,
        cad_to_mat_4x4=cad_to_mat_90z,
        rig_calibration=cal,
    )
    assert res["pose_source"] == "rig_calibration"
    assert abs(res["requested_azimuth_deg"] - 90.0) < 0.2
    assert abs(res["turntable_deg"] - 90.0) < 1.0
    assert abs(res["arm_deg"] - 30.0) < 1.0


def test_solve_rig_pose_for_view_clamps_elevation_bounds() -> None:
    low_res = active_vision.solve_rig_pose_for_view([0.99, 0.0, -0.15])
    assert low_res["arm_deg"] == pytest.approx(15.0, abs=0.1)
    assert low_res["arm_clamped"] is True
    assert low_res["arm_clamped_reason"] == "below_min"

    high_res = active_vision.solve_rig_pose_for_view([0.05, 0.0, 0.998])
    assert high_res["arm_deg"] == pytest.approx(65.0, abs=0.1)
    assert high_res["arm_clamped"] is True
    assert high_res["arm_clamped_reason"] == "above_max"

    with pytest.raises(ValueError, match="non-zero"):
        active_vision.solve_rig_pose_for_view([0.0, 0.0, 0.0])


def test_rig_aim_to_view_route_interlocks_and_simulated_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_session(monkeypatch, tmp_path)
    _reset_rig_state(monkeypatch)
    client = TestClient(server.app, base_url="http://127.0.0.1")

    el = math.radians(40.0)
    az = math.radians(140.0)
    view_dir = [math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)]

    # 1. Dry-run works even while rig is disconnected
    r_dry = client.post(
        "/api/sessions/scan_aim_01/rig/aim-to-view",
        json={"view_dir_stl": view_dir, "move": False},
    )
    assert r_dry.status_code == 200
    body_dry = r_dry.json()
    assert body_dry["ok"] is True
    assert body_dry["moved"] is False
    assert abs(body_dry["solved"]["turntable_deg"] - 140.0) < 0.5
    assert abs(body_dry["solved"]["arm_deg"] - 40.0) < 0.5

    # 2. move=True requires confirm_hardware=True
    r_no_confirm = client.post(
        "/api/sessions/scan_aim_01/rig/aim-to-view",
        json={"view_dir_stl": view_dir, "move": True},
    )
    assert r_no_confirm.status_code == 400
    assert "confirm_hardware" in r_no_confirm.json()["detail"]

    # 3. Disconnected rig returns 400
    r_disc = client.post(
        "/api/sessions/scan_aim_01/rig/aim-to-view",
        json={"view_dir_stl": view_dir, "move": True, "confirm_hardware": True},
    )
    assert r_disc.status_code == 400

    # 4. Unhomed stepper returns 409
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "elev_mode", "stepper")
    monkeypatch.setattr(server.hub.rig, "arm_homed", False)
    r_unhomed = client.post(
        "/api/sessions/scan_aim_01/rig/aim-to-view",
        json={"view_dir_stl": view_dir, "move": True, "confirm_hardware": True},
    )
    assert r_unhomed.status_code == 409

    # 5. Active Auto-Scan returns 409
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    server.hub.auto_scans["scan_aim_01"] = {"status": "running"}
    r_scan_busy = client.post(
        "/api/sessions/scan_aim_01/rig/aim-to-view",
        json={"view_dir_stl": view_dir, "move": True, "confirm_hardware": True},
    )
    assert r_scan_busy.status_code == 409
    server.hub.auto_scans.clear()

    # 6. Active Vision busy returns 409
    monkeypatch.setattr(active_vision_routes, "_ACTIVE_VISION_BUSY_SESSION", "scan_aim_01")
    r_av_busy = client.post(
        "/api/sessions/scan_aim_01/rig/aim-to-view",
        json={"view_dir_stl": view_dir, "move": True, "confirm_hardware": True},
    )
    assert r_av_busy.status_code == 409
    monkeypatch.setattr(active_vision_routes, "_ACTIVE_VISION_BUSY_SESSION", None)

    # 7. Simulated move succeeds and uses shortest-path unwrapped turntable angle
    monkeypatch.setattr(server.hub.rig, "turntable_deg", 2520.0)
    r_move = client.post(
        "/api/sessions/scan_aim_01/rig/aim-to-view",
        json={"view_dir_stl": view_dir, "move": True, "confirm_hardware": True},
    )
    assert r_move.status_code == 200
    body_move = r_move.json()
    assert body_move["moved"] is True
    assert abs(server.hub.rig.turntable_deg - 2660.0) < 0.5
    assert abs(server.hub.rig.arm_deg - 40.0) < 0.5
