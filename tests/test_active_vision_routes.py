# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Track AV-2 Active-Vision Backend Routes & Optics Safety."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import sys
import types
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient
from PIL import Image
import pytest
import trimesh

import backend.active_vision_routes as av_routes
import backend.auth_matrix as auth_matrix
import backend.server as server_mod


def _make_jpeg_bytes(color: tuple[int, int, int] = (120, 140, 160)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color=color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _reset_rig_state(
    *,
    connected: bool = True,
    arm_homed: bool = True,
    arm_deg: float = 25.0,
    turntable_deg: float = 0.0,
    stop_requested: bool = False,
) -> None:
    rig = server_mod.hub.rig
    rig.connected = connected
    rig.is_simulated = True
    rig.url = "mock://simulator" if connected else None
    rig.arm_homed = arm_homed
    rig.arm_deg = arm_deg
    rig.turntable_deg = turntable_deg
    rig.led_mask = 0
    rig.busy = False
    rig._stop_requested = stop_requested
    server_mod.hub.auto_scans.clear()
    server_mod.hub.auto_scan_tasks.clear()
    server_mod.hub.calibration_state = {"active": False, "phase": "idle"}
    server_mod.hub.active_vision_inspect_waiters.clear()
    server_mod.hub.upload_waiters.clear()
    server_mod.hub.shot_rig_poses.clear()
    av_routes._ACTIVE_VISION_BUSY_SESSION = None


@pytest.fixture
def av_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
    monkeypatch.setattr(server_mod, "SCANS_DIR", tmp_path)
    _reset_rig_state(connected=True, arm_homed=True)
    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        sid = client.post("/api/sessions", json={"name": "ActiveVisionTest"}).json()["id"]
        yield client, sid, tmp_path / sid
    _reset_rig_state(connected=False, arm_homed=True)


def _arm_session(
    client: TestClient,
    sid: str,
    *,
    max_shots: Optional[int] = None,
    reset_counter: bool = False,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "armed": True,
        "confirm_hardware": True,
        "reset_counter": reset_counter,
    }
    if max_shots is not None:
        body["max_shots"] = max_shots
    resp = client.post(f"/api/sessions/{sid}/active-vision/arm", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _install_auto_upload_mock(
    monkeypatch: pytest.MonkeyPatch,
    sid: str,
    *,
    recorded_ws: List[Dict[str, Any]],
    recorded_leds: List[int],
    trigger_upload: bool = True,
    fail_on_shot_index: Optional[int] = None,
    estop_after_shot: Optional[int] = None,
) -> None:
    """Mock hub.broadcast & rig.set_leds, optionally simulating phone HTTP upload on `fire_shutter`."""
    orig_set_leds = server_mod.hub.rig.set_leds
    shot_counter = {"n": 0}

    async def fake_set_leds(
        mask: Optional[int] = None,
        index: Optional[int] = None,
        all_on: Optional[bool] = None,
    ) -> Dict[str, Any]:
        if mask is not None:
            recorded_leds.append(int(mask))
        return await orig_set_leds(mask=mask, index=index, all_on=all_on)

    async def fake_broadcast(session_id: str, payload: Dict[str, Any], roles: Optional[set] = None) -> None:
        recorded_ws.append({"session_id": session_id, "roles": set(roles) if roles else None, **payload})
        if payload.get("type") == "fire_shutter" and trigger_upload:
            shot_counter["n"] += 1
            if fail_on_shot_index is not None and shot_counter["n"] == fail_on_shot_index:
                raise RuntimeError("Simulated shutter broadcast failure")
            pair_id = str(payload["pair_id"])
            purpose = str(payload.get("purpose") or "cad_inspect")
            jpg_bytes = _make_jpeg_bytes()

            class _FakeUploadFile:
                filename = f"{pair_id}.jpg"

                def __init__(self, data: bytes) -> None:
                    self._buf = io.BytesIO(data)

                async def read(self, size: int = -1) -> bytes:
                    return self._buf.read(size)

            # Deliver through the real `_ingest_frame` path so cad_inspect vs mesh_nbv routing is truly tested!
            async def _deliver() -> None:
                await asyncio.sleep(0.01)
                await server_mod._ingest_frame(
                    session_id=session_id,
                    file=_FakeUploadFile(jpg_bytes),  # type: ignore[arg-type]
                    pair_id=pair_id,
                    device_name="iPhone Sim",
                    capture_skew_ms=1.5,
                    depth_file=None,
                    depth_meta=None,
                )
                if estop_after_shot is not None and shot_counter["n"] == estop_after_shot:
                    server_mod.hub.rig._stop_requested = True

            asyncio.create_task(_deliver())
            _ = purpose

    monkeypatch.setattr(server_mod.hub, "broadcast", fake_broadcast)
    monkeypatch.setattr(server_mod.hub.rig, "set_leds", fake_set_leds)


# ---------------------------------------------------------------------------
# 1. Fail-Closed 403 Gates (Env Var & Per-Session Arming)
# ---------------------------------------------------------------------------


def test_fail_closed_403_when_env_unset_or_zero(av_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = av_client
    for env_val in (None, "", "0", "false", "true", "2"):
        if env_val is None:
            monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
        else:
            monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", env_val)

        st = client.get(f"/api/sessions/{sid}/active-vision/status")
        assert st.status_code == 200
        assert st.json()["env_enabled"] is False
        assert st.json()["session_armed"] is False

        assert client.post(
            f"/api/sessions/{sid}/active-vision/arm",
            json={"armed": True, "confirm_hardware": True},
        ).status_code == 403
        assert client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 0.0, "arm_deg": 30.0},
        ).status_code == 403
        assert client.post(
            f"/api/sessions/{sid}/active-vision/execute-nbv",
            json={"views": [{"turntable_deg": 0.0, "arm_deg": 30.0}]},
        ).status_code == 403


def test_fail_closed_403_when_session_unarmed(av_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")

    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 45.0, "arm_deg": 30.0},
    ).status_code == 403
    assert client.post(
        f"/api/sessions/{sid}/active-vision/execute-nbv",
        json={"views": [{"turntable_deg": 45.0, "arm_deg": 30.0}]},
    ).status_code == 403

    # Arm, then disarm -> 403 again
    _arm_session(client, sid)
    disarm = client.post(f"/api/sessions/{sid}/active-vision/arm", json={"armed": False})
    assert disarm.status_code == 200
    assert disarm.json()["armed"] is False
    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 45.0, "arm_deg": 30.0},
    ).status_code == 403


# ---------------------------------------------------------------------------
# 2. Hardware Interlocks (400 Disconnected, 409 Unhomed / Auto-Scan / Cal / E-Stop)
# ---------------------------------------------------------------------------


def test_hardware_interlocks_400_and_409(av_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})
    _arm_session(client, sid)

    # Disconnected rig -> 400
    server_mod.hub.rig.connected = False
    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0},
    ).status_code == 400
    server_mod.hub.rig.connected = True

    # Unhomed arm -> 409 (and must NEVER move the rig!)
    moved = {"called": False}
    orig_move = server_mod.hub.rig.move

    async def spy_move(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        moved["called"] = True
        return await orig_move(*args, **kwargs)

    monkeypatch.setattr(server_mod.hub.rig, "move", spy_move)
    server_mod.hub.rig.arm_homed = False
    resp_unhomed = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0},
    )
    assert resp_unhomed.status_code == 409
    assert moved["called"] is False
    assert client.post(
        f"/api/sessions/{sid}/active-vision/execute-nbv",
        json={"views": [{"turntable_deg": 0.0, "arm_deg": 30.0}]},
    ).status_code == 409
    server_mod.hub.rig.arm_homed = True

    # Active Auto-Scan -> 409
    server_mod.hub.auto_scans["other_scan"] = {"status": "running"}
    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0},
    ).status_code == 409
    server_mod.hub.auto_scans.clear()

    # Active calibration -> 409
    server_mod.hub.calibration_state = {"active": True, "phase": "capturing"}
    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0},
    ).status_code == 409
    server_mod.hub.calibration_state = {"active": False, "phase": "idle"}

    # Emergency stop active -> 409
    server_mod.hub.rig._stop_requested = True
    assert client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0},
    ).status_code == 409
    assert moved["called"] is False


# ---------------------------------------------------------------------------
# 3. Strict Input Validation (400 on invalid / bool / out-of-range)
# ---------------------------------------------------------------------------


def test_strict_validation_400_on_bad_inputs(av_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")

    # confirm_hardware=False or non-bool when arming -> 400
    assert client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": False},
    ).status_code == 400
    assert client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True},
    ).status_code == 400
    assert client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": "yes", "confirm_hardware": True},
    ).status_code == 400
    assert client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True, "max_shots": True},
    ).status_code == 400

    _arm_session(client, sid)

    bad_payloads = [
        # Missing pose
        {},
        {"turntable_deg": 10.0},
        # Invalid / out-of-range / bool arm_deg
        {"turntable_deg": 0.0, "arm_deg": 14.9},
        {"turntable_deg": 0.0, "arm_deg": 65.1},
        {"turntable_deg": 0.0, "arm_deg": True},
        {"turntable_deg": 0.0, "arm_deg": "30"},
        {"turntable_deg": True, "arm_deg": 30.0},
        # Invalid focus_position / focus_mode
        {"turntable_deg": 0.0, "arm_deg": 30.0, "focus_mode": "manual"},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "focus_mode": "manual", "focus_position": -0.01},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "focus_mode": "manual", "focus_position": 1.01},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "focus_mode": "manual", "focus_position": True},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "focus_position": "infinity"},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "focus_mode": "bogus"},
        # Invalid ev_bias
        {"turntable_deg": 0.0, "arm_deg": 30.0, "ev_bias": -2.1},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "ev_bias": 2.1},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "ev_bias": True},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "ev_bias": "0.5"},
        # Invalid zoom / torch / led_mask / settle_ms / purpose
        {"turntable_deg": 0.0, "arm_deg": 30.0, "zoom_factor": 0.4},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "zoom_factor": 8.1},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "zoom_factor": True},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "torch": "yes"},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "led_mask": 16},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "led_mask": True},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "settle_ms": 5000},
        {"turntable_deg": 0.0, "arm_deg": 30.0, "purpose": "unknown"},
    ]
    for bad in bad_payloads:
        resp = client.post(f"/api/sessions/{sid}/active-vision/capture", json=bad)
        assert resp.status_code == 400, f"Expected 400 for {bad!r}, got {resp.status_code}: {resp.text}"


# ---------------------------------------------------------------------------
# 4. Shot Budget Cap (429 for 12 cad_inspect and 24 mesh_nbv)
# ---------------------------------------------------------------------------


def test_shot_budget_429_cad_inspect_and_mesh_nbv(av_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, sdir = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    _arm_session(client, sid)

    # Set shots_used = 12 -> cad_inspect must hit 429, while mesh_nbv (hard max 24) still allowed until 24
    meta_path = sdir / "session.json"
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    data["active_vision_shots_used"] = 12
    meta_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    resp_cad = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 10.0, "arm_deg": 35.0, "purpose": "cad_inspect"},
    )
    assert resp_cad.status_code == 429

    # execute-nbv requesting 13 views when 12 already used -> 12 + 13 = 25 > 24 -> 429 before moving!
    views_13 = [{"turntable_deg": float(i * 20), "arm_deg": 35.0} for i in range(13)]
    resp_nbv_over = client.post(
        f"/api/sessions/{sid}/active-vision/execute-nbv",
        json={"views": views_13, "max_views": 13},
    )
    assert resp_nbv_over.status_code == 429

    # Set shots_used = 24 -> mesh_nbv single capture must hit 429
    data["active_vision_shots_used"] = 24
    meta_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    resp_nbv = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 10.0, "arm_deg": 35.0, "purpose": "mesh_nbv"},
    )
    assert resp_nbv.status_code == 429

    # Explicit reset_counter=True via /arm resets shots_used back to 0 and clamps max_shots to 1..MAX_SHOTS_USER_CAP
    armed = _arm_session(client, sid, max_shots=999, reset_counter=True)
    assert armed["shots_used"] == 0
    assert armed["max_shots"] == av_routes.MAX_SHOTS_USER_CAP
    assert armed["max_shots_user_cap"] == 100
    assert armed["shots_remaining"] == 100


# ---------------------------------------------------------------------------
# 5. ALWAYS-Reset Optics/Torch/LEDs in `finally:` (Success, Exception, Timeout)
# ---------------------------------------------------------------------------


def _assert_reset_sent(ws_events: List[Dict[str, Any]], led_calls: List[int]) -> None:
    tail_types = [(e.get("type"), e) for e in ws_events[-4:]]
    assert any(t == "set_torch" and e.get("enabled") is False for t, e in tail_types), ws_events
    assert any(t == "set_zoom" and e.get("zoom") == 1.0 for t, e in tail_types), ws_events
    assert any(t == "set_focus" and e.get("focus_position") == "auto" for t, e in tail_types), ws_events
    assert any(t == "set_exposure_bias" and e.get("ev_bias") == 0.0 for t, e in tail_types), ws_events
    assert led_calls and led_calls[-1] == 0, led_calls


def test_finally_always_resets_optics_on_exception_and_timeout(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})
    _arm_session(client, sid)

    # Case A: Upload timeout -> 504, but ALL 5 optics/LED resets MUST still run!
    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(
        monkeypatch,
        sid,
        recorded_ws=ws_events,
        recorded_leds=led_calls,
        trigger_upload=False,
    )
    resp_timeout = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={
            "turntable_deg": 90.0,
            "arm_deg": 40.0,
            "zoom_factor": 2.5,
            "torch": True,
            "led_mask": 4,
            "focus_mode": "manual",
            "focus_position": 0.35,
            "ev_bias": -1.0,
            "settle_ms": 0,
            "upload_timeout_s": 0.08,
        },
    )
    assert resp_timeout.status_code == 504
    _assert_reset_sent(ws_events, led_calls)
    assert server_mod.hub.rig.led_mask == 0

    # Case B: Exception raised during shutter broadcast -> 500, but ALL 5 optics/LED resets MUST still run!
    ws_events.clear()
    led_calls.clear()
    _install_auto_upload_mock(
        monkeypatch,
        sid,
        recorded_ws=ws_events,
        recorded_leds=led_calls,
        trigger_upload=True,
        fail_on_shot_index=1,
    )
    with pytest.raises(RuntimeError, match="Simulated shutter broadcast failure"):
        client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={
                "turntable_deg": 120.0,
                "arm_deg": 30.0,
                "zoom_factor": 3.0,
                "torch": True,
                "led_mask": 8,
                "focus_mode": "manual",
                "focus_position": 0.6,
                "ev_bias": 1.25,
                "settle_ms": 0,
            },
        )
    _assert_reset_sent(ws_events, led_calls)
    assert server_mod.hub.rig.led_mask == 0


# ---------------------------------------------------------------------------
# 6. Storage Separation (`cad_inspect` vs `mesh_nbv`) & Symlink Hygiene
# ---------------------------------------------------------------------------


def test_cad_inspect_storage_isolation_and_symlink_rejection(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    _arm_session(client, sid)

    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)

    resp = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={
            "turntable_deg": 60.0,
            "arm_deg": 45.0,
            "zoom_factor": 2.0,
            "torch": True,
            "led_mask": 2,
            "focus_mode": "manual",
            "focus_position": 0.4,
            "ev_bias": -0.5,
            "purpose": "cad_inspect",
            "settle_ms": 0,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["purpose"] == "cad_inspect"
    assert body["saved_path"].startswith("cad_job/active_closeups/")
    assert body["shots_used"] == 1
    assert body["shots_remaining"] == 11
    assert body["pose"]["turntable_deg"] == pytest.approx(60.0)
    assert body["pose"]["arm_deg"] == pytest.approx(45.0)
    assert body["optics"]["focus_position"] == pytest.approx(0.4)
    assert body["optics"]["ev_bias"] == pytest.approx(-0.5)

    # Verify file written ONLY under cad_job/active_closeups/ and NOT in frames/ or session["frames"]
    saved_file = sdir / body["saved_path"]
    assert saved_file.is_file()
    frames_dir = sdir / "frames"
    assert not any(frames_dir.iterdir()) if frames_dir.exists() else True
    session_data = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    assert session_data.get("frames") == []
    assert session_data["active_vision_shots_used"] == 1

    # Verify reset ran after successful shot too
    _assert_reset_sent(ws_events, led_calls)

    # Symlinked active_closeups directory MUST be rejected with 400
    outside = sdir.parent / "outside_escape"
    outside.mkdir()
    closeups_dir = sdir / "cad_job" / "active_closeups"
    for p in closeups_dir.iterdir():
        p.unlink()
    closeups_dir.rmdir()
    closeups_dir.symlink_to(outside, target_is_directory=True)
    resp_sym = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0, "purpose": "cad_inspect", "settle_ms": 0},
    )
    assert resp_sym.status_code == 400


def test_mesh_nbv_ingests_with_rig_pose_and_active_vision_nbv_flag(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    _arm_session(client, sid)

    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)

    resp = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={
            "turntable_deg": 135.0,
            "arm_deg": 52.5,
            "zoom_factor": 1.5,
            "torch": False,
            "led_mask": 0,
            "purpose": "mesh_nbv",
            "settle_ms": 0,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["purpose"] == "mesh_nbv"
    assert body["saved_path"].startswith("frames/")
    assert (sdir / body["saved_path"]).is_file()

    session_data = json.loads((sdir / "session.json").read_text(encoding="utf-8"))
    frames = session_data["frames"]
    assert len(frames) == 1
    assert frames[0]["active_vision_nbv"] is True
    assert frames[0]["rig_pose"]["turntable_deg"] == pytest.approx(135.0)
    assert frames[0]["rig_pose"]["arm_deg"] == pytest.approx(52.5)
    assert frames[0]["rig_pose"]["active_vision_nbv"] is True
    _assert_reset_sent(ws_events, led_calls)


# ---------------------------------------------------------------------------
# 7. `plan-nbv`, Feature Aim (`target_xyz_mm`), and `execute-nbv` + Emergency Stop
# ---------------------------------------------------------------------------


def test_plan_nbv_503_when_module_missing_and_works_with_mock_av1(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = av_client
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((20.0, 20.0, 20.0)).export(out_dir / "calibrated_part_mm.stl")

    # 1. Clean 503 when backend.active_vision is absent
    monkeypatch.setitem(sys.modules, "backend.active_vision", None)
    resp_503 = client.post(f"/api/sessions/{sid}/active-vision/plan-nbv", json={"max_views": 4})
    assert resp_503.status_code == 503

    # 2. Works cleanly with a mock Track AV-1 module
    fake_av = types.ModuleType("backend.active_vision")

    def fake_plan_nbv_mesh_views(
        *,
        mesh_path: str,
        max_views: int = 12,
        min_views_threshold: int = 2,
        prefer_closeup_zoom: float = 1.5,
        enable_torch_below_deg: float = 45.0,
    ) -> Dict[str, Any]:
        return {
            "mesh_checked": Path(mesh_path).name,
            "views": [
                {
                    "turntable_deg": 30.0,
                    "arm_deg": 25.0,
                    "zoom_factor": prefer_closeup_zoom,
                    "torch": 25.0 < enable_torch_below_deg,
                },
                {
                    "turntable_deg": 210.0,
                    "arm_deg": 55.0,
                    "zoom_factor": 1.0,
                    "torch": False,
                },
            ][:max_views],
            "min_views_threshold": min_views_threshold,
        }

    def fake_solve_aim_pose_for_feature(
        *,
        target_xyz_mm: List[float],
        normal_xyz: Optional[List[float]] = None,
        feature_span_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        # Deliberately return out-of-range arm_deg=88.0 to verify route clamps strictly to [15, 65]!
        return {"turntable_deg": 77.5, "arm_deg": 88.0, "zoom_factor": 2.0, "torch": True}

    fake_av.plan_nbv_mesh_views = fake_plan_nbv_mesh_views  # type: ignore[attr-defined]
    fake_av.solve_aim_pose_for_feature = fake_solve_aim_pose_for_feature  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.active_vision", fake_av)

    # Read-only plan-nbv succeeds even when unarmed / env disabled
    plan_resp = client.post(f"/api/sessions/{sid}/active-vision/plan-nbv", json={"max_views": 4})
    assert plan_resp.status_code == 200, plan_resp.text
    plan_body = plan_resp.json()
    assert plan_body["ok"] is True
    assert plan_body["mesh_file"] == "calibrated_part_mm.stl"
    assert len(plan_body["views"]) == 2

    # Symlinked scan mesh rejected with 400
    outside_stl = sdir.parent / "evil.stl"
    trimesh.creation.box((10.0, 10.0, 10.0)).export(outside_stl)
    (out_dir / "calibrated_part_mm.stl").unlink()
    (out_dir / "calibrated_part_mm.stl").symlink_to(outside_stl)
    assert client.post(f"/api/sessions/{sid}/active-vision/plan-nbv", json={}).status_code == 400
    (out_dir / "calibrated_part_mm.stl").unlink()
    trimesh.creation.box((20.0, 20.0, 20.0)).export(out_dir / "calibrated_part_mm.stl")

    # Feature-aim capture clamps arm_deg strictly to 65.0
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    _arm_session(client, sid)
    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)

    aim_resp = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={
            "target_xyz_mm": [10.0, 5.0, 15.0],
            "normal_xyz": [0.0, 0.0, 1.0],
            "feature_span_mm": 8.0,
            "settle_ms": 0,
        },
    )
    assert aim_resp.status_code == 200, aim_resp.text
    assert aim_resp.json()["pose"]["arm_deg"] == pytest.approx(65.0)
    assert aim_resp.json()["pose"]["turntable_deg"] == pytest.approx(77.5)

    # execute-nbv (omitting views -> calls plan_nbv_mesh_views) + emergency stop after view 1
    ws_events.clear()
    led_calls.clear()
    _install_auto_upload_mock(
        monkeypatch,
        sid,
        recorded_ws=ws_events,
        recorded_leds=led_calls,
        estop_after_shot=1,
    )
    exec_resp = client.post(
        f"/api/sessions/{sid}/active-vision/execute-nbv",
        json={"max_views": 4, "settle_ms": 0},
    )
    assert exec_resp.status_code == 200, exec_resp.text
    eb = exec_resp.json()
    assert eb["aborted"] is True
    assert eb["abort_reason"] == "emergency_stop"
    assert eb["captured_count"] == 1
    assert eb["requested_views"] == 2
    _assert_reset_sent(ws_events, led_calls)


# ---------------------------------------------------------------------------
# 8. WebSocket Relay Validation (`set_focus`, `set_exposure_bias`) & Phone Capabilities
# ---------------------------------------------------------------------------


def test_ws_set_focus_and_set_exposure_bias_strict_relay_and_status(
    av_client,
) -> None:
    client, sid, _ = av_client
    with (
        client.websocket_connect(f"/ws/{sid}?role=single&device_name=iPhone16Pro") as phone,
        client.websocket_connect(f"/ws/{sid}?role=studio") as studio,
    ):
        # Drain initial devices_updated broadcasts
        assert phone.receive_json()["type"] == "devices_updated"
        assert studio.receive_json()["type"] == "devices_updated"
        assert phone.receive_json()["type"] == "devices_updated"

        # Invalid status values are ignored; valid capability & optics values are parsed/bounded
        phone.send_text(
            json.dumps(
                {
                    "type": "device_status",
                    "device_name": "iPhone16Pro",
                    "resolution": "4032x3024",
                    "torch_available": True,
                    "torch_enabled": False,
                    "zoom_stops": [0.5, 1.0, 2.0, 5.0],
                    "zoom_factor": 1.0,
                    "focus_supported": True,
                    "exposure_bias_supported": True,
                    "focus_position": 0.425,
                    "exposure_bias": -0.75,
                }
            )
        )
        dev_msg = phone.receive_json()
        assert dev_msg["type"] == "devices_updated"
        dev = dev_msg["devices"][0]
        assert dev["focus_supported"] is True
        assert dev["exposure_bias_supported"] is True
        assert dev["focus_position"] == pytest.approx(0.425)
        assert dev["exposure_bias"] == pytest.approx(-0.75)
        assert studio.receive_json()["type"] == "devices_updated"

        # Verify GET /active-vision/status reflects phone_capabilities cleanly
        st = client.get(f"/api/sessions/{sid}/active-vision/status").json()
        assert st["phone_connected"] is True
        assert st["max_shots_cad_inspect"] == 12
        assert st["max_shots_mesh_nbv"] == 24
        caps = st["phone_capabilities"]
        assert caps["focus_supported"] is True
        assert caps["exposure_bias_supported"] is True
        assert caps["torch_available"] is True
        assert caps["zoom_stops"] == [0.5, 1.0, 2.0, 5.0]
        assert caps["resolution"] == "4032x3024"
        assert caps["zoom_factor"] == pytest.approx(1.0)
        assert caps["torch_enabled"] is False

        # Non-studio role MUST NOT relay set_focus or set_exposure_bias
        phone.send_json({"type": "set_focus", "focus_position": 0.5})
        phone.send_json({"type": "set_exposure_bias", "ev_bias": 1.0})

        # Studio sends invalid set_focus payloads -> all MUST be dropped silently
        for bad_focus in (None, True, False, -0.01, 1.01, "manual", "0.5", [0.5], float("nan"), float("inf")):
            studio.send_text(json.dumps({"type": "set_focus", "focus_position": bad_focus}))
        studio.send_json({"type": "set_focus"})

        # First valid set_focus heard by phone proves every invalid one above was dropped
        studio.send_json({"type": "set_focus", "focus_position": 0.35})
        assert phone.receive_json() == {"type": "set_focus", "focus_position": 0.35}

        studio.send_json({"type": "set_focus", "focus_position": "AUTO"})
        assert phone.receive_json() == {"type": "set_focus", "focus_position": "auto"}

        # Valid platter and point set_focus commands relay cleanly; invalid point payloads are dropped
        for bad_point in (
            {"type": "set_focus", "focus_position": "point"},
            {"type": "set_focus", "focus_position": "point", "x": 0.5},
            {"type": "set_focus", "focus_position": "point", "x": True, "y": 0.5},
            {"type": "set_focus", "focus_position": "point", "x": -0.1, "y": 0.5},
            {"type": "set_focus", "focus_position": "point", "x": 0.5, "y": 1.2},
            {"type": "set_focus", "focus_position": "point", "x": "0.5", "y": 0.5},
            {"type": "set_focus", "focus_position": "point", "x": float("nan"), "y": 0.5},
        ):
            studio.send_text(json.dumps(bad_point))

        studio.send_json({"type": "set_focus", "focus_position": "platter"})
        assert phone.receive_json() == {"type": "set_focus", "focus_position": "platter"}

        studio.send_json({"type": "set_focus", "focus_position": "point", "x": 0.41234, "y": 0.67891})
        assert phone.receive_json() == {"type": "set_focus", "focus_position": "point", "x": 0.4123, "y": 0.6789}

        # focus_complete updates camera status fields and resolves focus_waiters
        import asyncio as _asyncio

        waiter = _asyncio.Event()
        server_mod.hub.focus_waiters[sid] = waiter
        try:
            phone.send_json(
                {
                    "type": "focus_complete",
                    "focus_supported": True,
                    "focus_locked": True,
                    "focus_busy": True,  # server clears focus_busy=False on focus_complete
                    "focus_source": "platter",
                    "focus_position": 0.5732,
                }
            )
            fc_dev = phone.receive_json()
            assert fc_dev["type"] == "devices_updated"
            d0 = fc_dev["devices"][0]
            assert d0["focus_locked"] is True
            assert d0["focus_busy"] is False
            assert d0["focus_source"] == "platter"
            assert d0["focus_position"] == pytest.approx(0.5732)
            assert studio.receive_json()["type"] == "devices_updated"
            assert waiter.is_set() is True
        finally:
            server_mod.hub.focus_waiters.pop(sid, None)

        # Studio sends invalid set_exposure_bias payloads -> all MUST be dropped silently
        for bad_ev in (None, True, False, -2.01, 2.01, "0.5", [0.0], float("nan"), float("inf")):
            studio.send_text(json.dumps({"type": "set_exposure_bias", "ev_bias": bad_ev}))
        studio.send_json({"type": "set_exposure_bias"})

        # First valid set_exposure_bias heard by phone proves every invalid one above was dropped
        studio.send_json({"type": "set_exposure_bias", "ev_bias": -1.25})
        assert phone.receive_json() == {"type": "set_exposure_bias", "ev_bias": -1.25}

        studio.send_json({"type": "set_exposure_bias", "ev_bias": 2.0})
        assert phone.receive_json() == {"type": "set_exposure_bias", "ev_bias": 2.0}

        # Battery telemetry parses valid pct/state and ignores invalid values
        phone.send_text(
            json.dumps(
                {
                    "type": "device_status",
                    "battery_pct": 84.4,
                    "battery_state": "CHARGING",
                }
            )
        )
        b_ok = phone.receive_json()["devices"][0]
        assert b_ok["battery_pct"] == 84
        assert b_ok["battery_state"] == "charging"
        assert studio.receive_json()["type"] == "devices_updated"

        for bad_pct in (True, False, -1, 101, "50", float("nan"), float("inf")):
            phone.send_text(
                json.dumps(
                    {
                        "type": "device_status",
                        "battery_pct": bad_pct,
                        "battery_state": "bogus",
                    }
                )
            )
            b_keep = phone.receive_json()["devices"][0]
            assert b_keep["battery_pct"] == 84
            assert b_keep["battery_state"] == "charging"
            assert studio.receive_json()["type"] == "devices_updated"


# ---------------------------------------------------------------------------
# 9. Soren AV-S Audit Regression Tests (Auth Matrix, AV-1 Parity, Reload, One-Hot LED)
# ---------------------------------------------------------------------------


def test_active_vision_auth_matrix_tiers_and_complete_coverage() -> None:
    expected = {
        ("GET", "/api/sessions/{session_id}/active-vision/status"): auth_matrix.TIER_PAIRED_DEVICE,
        ("POST", "/api/sessions/{session_id}/active-vision/plan-nbv"): auth_matrix.TIER_PAIRED_DEVICE,
        ("POST", "/api/sessions/{session_id}/active-vision/arm"): auth_matrix.TIER_MASTER,
        ("POST", "/api/sessions/{session_id}/active-vision/capture"): auth_matrix.TIER_MASTER,
        ("POST", "/api/sessions/{session_id}/active-vision/execute-nbv"): auth_matrix.TIER_MASTER,
    }
    for (method, tpl), tier in expected.items():
        sample_path = tpl.replace("{session_id}", "scan_demo")
        assert auth_matrix.policy_tier_for_request(sample_path, method) == tier

    total, missing, orphans = auth_matrix.audit_app_route_coverage(server_mod.app)
    assert total >= 120
    assert missing == []
    assert orphans == []


def test_av1_exact_signatures_rig_calibration_and_torch_recommended(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = av_client
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((20.0, 20.0, 20.0)).export(out_dir / "calibrated_part_mm.stl")

    # Seed a global rig calibration file under SCANS_DIR/_rig_calibration.json and a sample frame
    global_cal = {"valid": True, "source": "global_rig_cal", "rms_mm": 0.41}
    (sdir.parent / "_rig_calibration.json").write_text(json.dumps(global_cal), encoding="utf-8")
    sess_path = sdir / "session.json"
    sess_data = json.loads(sess_path.read_text(encoding="utf-8"))
    sess_data["frames"] = [{"filename": "shot_01.jpg", "rig_pose": {"turntable_deg": 0.0, "arm_deg": 25.0}}]
    sess_path.write_text(json.dumps(sess_data, indent=2), encoding="utf-8")

    seen_plan: Dict[str, Any] = {}
    seen_aim: Dict[str, Any] = {}
    fake_av = types.ModuleType("backend.active_vision")

    # Exact AV-1 signature (required session_frames, rig_calibration, arm_bounds_deg; NO **kwargs!)
    def strict_plan_nbv_mesh_views(
        mesh_path: str,
        session_frames: List[Dict[str, Any]],
        *,
        rig_calibration: Optional[Dict[str, Any]] = None,
        max_views: int = 12,
        min_views_threshold: int = 2,
        prefer_closeup_zoom: float = 1.5,
        enable_torch_below_deg: float = 45.0,
        arm_bounds_deg: tuple[float, float] = (15.0, 65.0),
    ) -> Dict[str, Any]:
        seen_plan.update(
            {
                "mesh_path": mesh_path,
                "session_frames": session_frames,
                "rig_calibration": rig_calibration,
                "arm_bounds_deg": arm_bounds_deg,
            }
        )
        return {
            "views": [{"turntable_deg": 45.0, "arm_deg": 32.0, "zoom_factor": prefer_closeup_zoom, "torch": True}]
        }

    def strict_solve_aim_pose_for_feature(
        target_xyz_mm: List[float],
        *,
        normal_xyz: Optional[List[float]] = None,
        feature_span_mm: Optional[float] = None,
        canonical_to_mat_4x4: Optional[List[List[float]]] = None,
        session_frames: Optional[List[Dict[str, Any]]] = None,
        rig_calibration: Optional[Dict[str, Any]] = None,
        arm_bounds_deg: tuple[float, float] = (15.0, 65.0),
    ) -> Dict[str, Any]:
        seen_aim.update(
            {
                "target_xyz_mm": target_xyz_mm,
                "session_frames": session_frames,
                "rig_calibration": rig_calibration,
                "arm_bounds_deg": arm_bounds_deg,
            }
        )
        # Return torch_recommended (without "torch") to verify fallback mapping!
        return {"turntable_deg": 42.0, "arm_deg": 35.0, "zoom_factor": 2.0, "torch_recommended": True}

    fake_av.plan_nbv_mesh_views = strict_plan_nbv_mesh_views  # type: ignore[attr-defined]
    fake_av.solve_aim_pose_for_feature = strict_solve_aim_pose_for_feature  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.active_vision", fake_av)

    # 1. plan-nbv forwards session_frames, global rig_calibration, and arm_bounds_deg without TypeError
    plan_resp = client.post(f"/api/sessions/{sid}/active-vision/plan-nbv", json={"max_views": 4})
    assert plan_resp.status_code == 200, plan_resp.text
    assert seen_plan["session_frames"] == sess_data["frames"]
    assert seen_plan["rig_calibration"] == global_cal
    assert seen_plan["arm_bounds_deg"] == (15.0, 65.0)

    # 2. capture via target_xyz_mm forwards session_frames, rig_calibration, arm_bounds_deg & honors torch_recommended
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    _arm_session(client, sid)
    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)

    cap_resp = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"target_xyz_mm": [5.0, 10.0, 12.0], "settle_ms": 0},
    )
    assert cap_resp.status_code == 200, cap_resp.text
    assert seen_aim["session_frames"] == sess_data["frames"]
    assert seen_aim["rig_calibration"] == global_cal
    assert seen_aim["arm_bounds_deg"] == (15.0, 65.0)
    assert cap_resp.json()["optics"]["torch"] is True
    assert any(e.get("type") == "set_torch" and e.get("enabled") is True for e in ws_events)


def test_execute_nbv_reloads_session_after_planning_for_disarm_and_budget(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((20.0, 20.0, 20.0)).export(out_dir / "calibrated_part_mm.stl")
    _arm_session(client, sid)

    moved = {"called": False}

    async def spy_move(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        moved["called"] = True
        return {}

    monkeypatch.setattr(server_mod.hub.rig, "move", spy_move)

    mode = {"action": "disarm"}
    fake_av = types.ModuleType("backend.active_vision")

    def plan_with_concurrent_mutation(mesh_path: str, session_frames: List[Dict[str, Any]], **_kw: Any) -> Dict[str, Any]:
        sess_path = sdir / "session.json"
        cur = json.loads(sess_path.read_text(encoding="utf-8"))
        if mode["action"] == "disarm":
            cur["active_vision_armed"] = False
        elif mode["action"] == "spend_budget":
            cur["active_vision_shots_used"] = 23
        sess_path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
        return {
            "views": [
                {"turntable_deg": 20.0, "arm_deg": 30.0},
                {"turntable_deg": 120.0, "arm_deg": 40.0},
            ]
        }

    fake_av.plan_nbv_mesh_views = plan_with_concurrent_mutation  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.active_vision", fake_av)

    # Case A: Session disarmed while plan_nbv_mesh_views ran -> 403 and zero rig motion
    resp_disarmed = client.post(f"/api/sessions/{sid}/active-vision/execute-nbv", json={"max_views": 4, "settle_ms": 0})
    assert resp_disarmed.status_code == 403
    assert moved["called"] is False

    # Case B: Shots consumed while plan_nbv_mesh_views ran (23 + 2 > 24) -> 429 and zero rig motion
    _arm_session(client, sid, reset_counter=True)
    mode["action"] = "spend_budget"
    resp_budget = client.post(f"/api/sessions/{sid}/active-vision/execute-nbv", json={"max_views": 4, "settle_ms": 0})
    assert resp_budget.status_code == 429
    assert moved["called"] is False


def test_led_mask_enforces_one_hot_5v_rail_safety(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})
    _arm_session(client, sid)

    # Multi-bit LED masks MUST be rejected with HTTP 400 (popcount > 1 violates 5V rail safety)
    for multi_mask in (3, 5, 6, 7, 9, 10, 11, 12, 13, 14, 15):
        resp = client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 0.0, "arm_deg": 30.0, "led_mask": multi_mask, "settle_ms": 0},
        )
        assert resp.status_code == 400, f"Expected 400 for multi-bit led_mask={multi_mask}, got {resp.status_code}"
        assert "one-hot" in resp.json()["detail"].lower()

    # Valid one-hot masks {0, 1, 2, 4, 8} are accepted
    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)
    for valid_mask in (0, 1, 2, 4, 8):
        resp = client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 0.0, "arm_deg": 30.0, "led_mask": valid_mask, "settle_ms": 0},
        )
        assert resp.status_code == 200, f"Expected 200 for one-hot led_mask={valid_mask}: {resp.text}"
        assert resp.json()["optics"]["led_mask"] == valid_mask


def test_live_activity_broadcasts_ordering_status_and_jog_409_lock(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})
    _arm_session(client, sid)

    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)

    # 1. Single capture emits ordered active_vision_update phases + rig_updated BEFORE the 4 optics resets
    resp = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={
            "turntable_deg": 45.0,
            "arm_deg": 35.0,
            "zoom_factor": 1.5,
            "torch": True,
            "settle_ms": 0,
        },
    )
    assert resp.status_code == 200, resp.text
    av_phases = [
        e["activity"]["phase"]
        for e in ws_events
        if e.get("type") == "active_vision_update" and e.get("session_id") == sid
    ]
    assert av_phases == ["moving_rig", "configuring_optics", "capturing", "shot_saved", "completed"]
    assert any(e.get("type") == "rig_updated" and e.get("session_id") == sid for e in ws_events)
    assert ws_events[-5].get("type") == "active_vision_update"
    assert ws_events[-5]["activity"]["active"] is False
    _assert_reset_sent(ws_events, led_calls)
    assert av_routes.get_active_vision_activity() is None

    # 2. Multi-view NBV sweep emits step_index / total_steps across all views and clears activity at end
    ws_events.clear()
    led_calls.clear()
    nbv_resp = client.post(
        f"/api/sessions/{sid}/active-vision/execute-nbv",
        json={
            "views": [
                {"turntable_deg": 0.0, "arm_deg": 30.0, "zoom_factor": 1.5, "torch": False, "settle_ms": 0},
                {"turntable_deg": 180.0, "arm_deg": 45.0, "zoom_factor": 2.0, "torch": True, "settle_ms": 0},
            ]
        },
    )
    assert nbv_resp.status_code == 200, nbv_resp.text
    nbv_events = [
        e["activity"]
        for e in ws_events
        if e.get("type") == "active_vision_update" and e.get("session_id") == sid
    ]
    assert [(a["phase"], a["step_index"], a["total_steps"]) for a in nbv_events if a["active"]][:2] == [
        ("moving_rig", 1, 2),
        ("configuring_optics", 1, 2),
    ]
    assert nbv_events[-1]["active"] is False
    assert nbv_events[-1]["phase"] == "completed"
    _assert_reset_sent(ws_events, led_calls)
    assert av_routes.get_active_vision_activity() is None

    # 3. While Active Vision holds the hardware lock, status/session expose activity and jog returns 409,
    #    while {"stop": true} remains allowed!
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_BUSY_SESSION", sid)
    monkeypatch.setattr(
        av_routes,
        "_ACTIVE_VISION_ACTIVITY",
        {
            "active": True,
            "session_id": sid,
            "phase": "moving_rig",
            "purpose": "cad_inspect",
            "message": "Moving rig → Turntable 45.0°, Arm 35.0°",
        },
    )
    st = client.get(f"/api/sessions/{sid}/active-vision/status").json()
    assert st["busy_session"] == sid
    assert st["activity"]["phase"] == "moving_rig"
    sess = client.get(f"/api/sessions/{sid}").json()
    assert sess["active_vision_activity"]["phase"] == "moving_rig"

    jog_blocked = client.post("/api/rig/jog", json={"delta_deg": 15.0})
    assert jog_blocked.status_code == 409
    assert "active vision" in jog_blocked.json()["detail"].lower()

    jog_stop = client.post("/api/rig/jog", json={"stop": True})
    assert jog_stop.status_code == 200

    # Clean up module globals
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_BUSY_SESSION", None)
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_ACTIVITY", None)
    assert client.get(f"/api/sessions/{sid}/active-vision/status").json()["activity"] is None


def test_execute_nbv_clears_planning_activity_on_zero_views_and_pre_capture_exits(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})
    _arm_session(client, sid, max_shots=1, reset_counter=True)

    # Seed a tiny mesh so _resolve_session_scan_mesh succeeds
    import trimesh

    out_dir = sdir / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((20, 20, 20)).export(out_dir / "calibrated_part_mm.stl")

    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)

    # 1. 0-view NBV plan returns 200 and clears planning activity to None
    monkeypatch.setattr(av_routes, "_invoke_plan_nbv", lambda **kwargs: {"views": []})
    r0 = client.post(f"/api/sessions/{sid}/active-vision/execute-nbv", json={"max_views": 4})
    assert r0.status_code == 200, r0.text
    assert r0.json()["captured_count"] == 0
    assert av_routes.get_active_vision_activity() is None
    phases0 = [e["activity"] for e in ws_events if e.get("type") == "active_vision_update"]
    assert [(a["phase"], a["active"]) for a in phases0] == [("planning", True), ("completed", False)]

    # 2. Shot-budget exceeded (429) after planning clears planning activity to None
    ws_events.clear()
    monkeypatch.setattr(
        av_routes,
        "_invoke_plan_nbv",
        lambda **kwargs: {
            "views": [
                {"turntable_deg": 0.0, "arm_deg": 30.0},
                {"turntable_deg": 180.0, "arm_deg": 30.0},
            ]
        },
    )
    r429 = client.post(f"/api/sessions/{sid}/active-vision/execute-nbv", json={"max_views": 4})
    assert r429.status_code == 429, r429.text
    assert av_routes.get_active_vision_activity() is None
    phases429 = [e["activity"] for e in ws_events if e.get("type") == "active_vision_update"]
    assert [(a["phase"], a["active"]) for a in phases429] == [("planning", True), ("error", False)]

    # 3. Post-plan disarm (403) clears planning activity to None
    ws_events.clear()

    def _plan_and_disarm(**kwargs):
        meta_path = sdir / "session.json"
        doc = json.loads(meta_path.read_text(encoding="utf-8"))
        doc["active_vision_armed"] = False
        meta_path.write_text(json.dumps(doc), encoding="utf-8")
        return {"views": [{"turntable_deg": 0.0, "arm_deg": 30.0}]}

    monkeypatch.setattr(av_routes, "_invoke_plan_nbv", _plan_and_disarm)
    r403 = client.post(f"/api/sessions/{sid}/active-vision/execute-nbv", json={"max_views": 4})
    assert r403.status_code == 403, r403.text
    assert av_routes.get_active_vision_activity() is None
    phases403 = [e["activity"] for e in ws_events if e.get("type") == "active_vision_update"]
    assert [(a["phase"], a["active"]) for a in phases403] == [("planning", True), ("error", False)]

    # 4. Concurrent call while another session holds _ACTIVE_VISION_BUSY_SESSION does NOT clobber its banner
    _arm_session(client, sid, max_shots=4, reset_counter=True)
    ws_events.clear()
    other_act = {
        "active": True,
        "session_id": "other_scan",
        "phase": "moving_rig",
        "purpose": "cad_inspect",
        "message": "Moving rig for other_scan",
    }
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_BUSY_SESSION", "other_scan")
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_ACTIVITY", dict(other_act))
    monkeypatch.setattr(
        av_routes,
        "_invoke_plan_nbv",
        lambda **kwargs: {"views": [{"turntable_deg": 0.0, "arm_deg": 30.0}]},
    )
    r_busy = client.post(f"/api/sessions/{sid}/active-vision/execute-nbv", json={"max_views": 4})
    assert r_busy.status_code == 409, r_busy.text
    assert av_routes.get_active_vision_activity() == other_act
    assert [e for e in ws_events if e.get("type") == "active_vision_update"] == []

    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_BUSY_SESSION", None)
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_ACTIVITY", None)


def test_shortest_turntable_wrap_and_timeout_auto_stop(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert av_routes._shortest_turntable_target_deg(6120.0, 45.0) == 6165.0
    assert av_routes._shortest_turntable_target_deg(6120.0, 315.0) == 6075.0
    assert av_routes._shortest_turntable_target_deg(0.0, 180.0) == 180.0
    assert av_routes._shortest_turntable_target_deg(1080.0, 15.0) == 1095.0

    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})
    _arm_session(client, sid, max_shots=4, reset_counter=True)

    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)

    # Start at high cumulative angle -> capture at 45 deg rotates +45 deg (to 6165.0), NOT -6075 deg!
    server_mod.hub.rig.turntable_deg = 6120.0
    resp = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 45.0, "arm_deg": 30.0, "settle_ms": 0},
    )
    assert resp.status_code == 200, resp.text
    assert server_mod.hub.rig.turntable_deg == 6165.0

    # TimeoutError from hub.rig.move triggers emergency_stop_rig and clears activity
    stop_called = {"n": 0}

    async def _timeout_move(turntable_deg=None, arm_deg=None):
        raise TimeoutError("ESP32 rig still busy after 120s")

    async def _fake_estop(attempts: int = 3, session_id=None):
        stop_called["n"] += 1
        return server_mod.hub.rig.status_dict()

    monkeypatch.setattr(server_mod.hub.rig, "move", _timeout_move)
    monkeypatch.setattr(server_mod.hub, "emergency_stop_rig", _fake_estop)
    with pytest.raises(TimeoutError, match="still busy"):
        client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 90.0, "arm_deg": 30.0, "settle_ms": 0},
        )
    assert stop_called["n"] == 1
    assert av_routes.get_active_vision_activity() is None


def test_active_vision_budget_increase_anytime_and_validation(
    av_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})

    # 1. Works when disarmed without changing armed state
    r_disarmed = client.post(
        f"/api/sessions/{sid}/active-vision/budget",
        json={"add_shots": 6},
    )
    assert r_disarmed.status_code == 200, r_disarmed.text
    b_dis = r_disarmed.json()
    assert b_dis["armed"] is False
    assert b_dis["max_shots"] == 18
    assert b_dis["shots_used"] == 0
    assert b_dis["shots_remaining"] == 18
    assert b_dis["max_shots_user_cap"] == 100

    # 2. Arming WITHOUT max_shots preserves the existing custom allowance (18)
    r_arm = client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True},
    )
    assert r_arm.status_code == 200, r_arm.text
    assert r_arm.json()["max_shots"] == 18

    # 3. Exhaust cad_inspect at 12 (reset explicit to False -> default 12), hit 429, then raise while BUSY!
    meta_path = sdir / "session.json"
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    data["active_vision_shots_used"] = 12
    data["active_vision_max_shots"] = 12
    data["active_vision_max_shots_explicit"] = False
    meta_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    r_429 = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 10.0, "arm_deg": 35.0, "purpose": "cad_inspect"},
    )
    assert r_429.status_code == 429
    assert "allowance" in r_429.json()["detail"].lower()

    # Simulate active capture in progress — /budget MUST STILL succeed!
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_BUSY_SESSION", sid)
    r_busy = client.post(
        f"/api/sessions/{sid}/active-vision/budget",
        json={"add_shots": 6},
    )
    assert r_busy.status_code == 200, r_busy.text
    assert r_busy.json()["armed"] is True
    assert r_busy.json()["shots_used"] == 12
    assert r_busy.json()["max_shots"] == 18
    assert r_busy.json()["shots_remaining"] == 6
    monkeypatch.setattr(av_routes, "_ACTIVE_VISION_BUSY_SESSION", None)

    # Now shot #13 succeeds!
    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls)
    r_13 = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 10.0, "arm_deg": 35.0, "purpose": "cad_inspect", "settle_ms": 0},
    )
    assert r_13.status_code == 200, r_13.text
    assert r_13.json()["shots_used"] == 13

    # 4. max_shots > MAX_SHOTS_USER_CAP clamps cleanly to 100 while preserving shots_used
    r_cap = client.post(
        f"/api/sessions/{sid}/active-vision/budget",
        json={"max_shots": 250},
    )
    assert r_cap.status_code == 200, r_cap.text
    assert r_cap.json()["max_shots"] == 100
    assert r_cap.json()["shots_used"] == 13
    assert r_cap.json()["shots_remaining"] == 87

    # 5. GET status exposes shots_remaining and max_shots_user_cap
    st = client.get(f"/api/sessions/{sid}/active-vision/status").json()
    assert st["max_shots"] == 100
    assert st["shots_used"] == 13
    assert st["shots_remaining"] == 87
    assert st["max_shots_user_cap"] == 100

    # 6. Regression (Soren ordinal:106): add_shots on default session after mesh_nbv exceeds 12 must NEVER shrink cap!
    data = json.loads(meta_path.read_text(encoding="utf-8"))
    data["active_vision_shots_used"] = 24
    data["active_vision_max_shots"] = 12
    data["active_vision_max_shots_explicit"] = False
    meta_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    r_nbv_add = client.post(
        f"/api/sessions/{sid}/active-vision/budget",
        json={"add_shots": 6},
    )
    assert r_nbv_add.status_code == 200, r_nbv_add.text
    b_nbv = r_nbv_add.json()
    assert b_nbv["max_shots"] == 30
    assert b_nbv["shots_used"] == 24
    assert b_nbv["shots_remaining"] == 6

    # 7. Strict 400 validation on invalid / conflicting / boolean payloads
    for bad in (
        {},
        {"max_shots": 20, "add_shots": 6},
        {"max_shots": 20, "delta_shots": 4},
        {"add_shots": 6, "delta_shots": -2},
        {"max_shots": -5},
        {"max_shots": True},
        {"add_shots": 0},
        {"add_shots": -2},
        {"add_shots": False},
        {"add_shots": "6"},
        {"delta_shots": True},
        {"delta_shots": "4"},
        {"max_shots": 20, "reset_counter": "yes"},
    ):
        r_bad = client.post(f"/api/sessions/{sid}/active-vision/budget", json=bad)
        assert r_bad.status_code == 400, f"Expected 400 for {bad}, got {r_bad.status_code}: {r_bad.text}"


def test_capture_accepts_continuous_zoom_from_0_5_to_8_0(av_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, sid, _ = av_client
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})
    _arm_session(client, sid)
    ws_events: List[Dict[str, Any]] = []
    led_calls: List[int] = []
    _install_auto_upload_mock(monkeypatch, sid, recorded_ws=ws_events, recorded_leds=led_calls, trigger_upload=True)

    for z in (0.5, 3.25, 4.0, 6.5, 8.0):
        ws_events.clear()
        resp = client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 0.0, "arm_deg": 35.0, "zoom_factor": z, "settle_ms": 0},
        )
        assert resp.status_code == 200, f"Failed for zoom={z}: {resp.text}"
        body = resp.json()
        assert body["optics"]["zoom_factor"] == pytest.approx(z)
        assert any(e.get("type") == "set_zoom" and e.get("zoom") == pytest.approx(z) for e in ws_events)
