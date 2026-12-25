# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 3 (Track 3C-Backend-UI) verification tests:
- Contract W3-A: RigController.start_led_sequence(one_hot=True) enforcement + led_quadrants status.
- Contract W3-B: WS phone_status ingestion, set_capture_profile/capture_photo commands, frame metadata persistence.
- Photometric 4-LED Auto-Scan gates (led_sequence_supported, arm_homed, >=3.0 GB RAM), (1,2,4,8) sequencing,
  and finally: LEDs OFF (0) + emergency_stop_rig() on mid-scan failure/cancellation.
- Contract W3-E: 16 GB RackMac pixel-budget gate refusing unguarded detail="raw" >= 48 frames under RealityKit.
- Contract W3-F: Smooth-part UX & 4-LED UI IDs + zero innerHTML/CSP drift + 100% auth_matrix coverage.
"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
from typing import Any, Dict, List

import cv2
from fastapi import HTTPException
from fastapi.testclient import TestClient
import httpx
import numpy as np
import pytest

from backend import auth_matrix, server
from backend.recon_engine.contracts import EngineCapabilities
from backend.rig_controller import RigController


def _make_jpeg_bytes(width: int = 320, height: int = 240) -> bytes:
    img = np.full((height, width, 3), 180, dtype=np.uint8)
    cv2.rectangle(img, (40, 40), (280, 200), (60, 90, 140), 3)
    cv2.putText(img, "W3", (110, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (20, 20, 20), 2)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


# ---------------------------------------------------------------------------
# Contract W3-A: RigController one_hot LED sequence & led_quadrants status
# ---------------------------------------------------------------------------


def test_w3a_start_led_sequence_one_hot_default_and_payload():
    captured_bodies: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/status":
            return httpx.Response(
                200,
                json={
                    "turntable_deg": 0.0,
                    "arm_deg": 20.0,
                    "busy": False,
                    "arm_homed": True,
                    "led_sequence_supported": True,
                    "led_quadrants": 4,
                    "led_mask": 0,
                },
            )
        if request.url.path == "/leds/sequence":
            body = json.loads(request.content.decode("utf-8"))
            captured_bodies.append(body)
            return httpx.Response(
                200,
                json={
                    "turntable_deg": 0.0,
                    "arm_deg": 20.0,
                    "busy": False,
                    "led_sequence_supported": True,
                    "led_quadrants": 4,
                    "led_mask": body["masks"][-1],
                },
            )
        return httpx.Response(404)

    async def _run() -> None:
        rig = RigController()
        rig._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            st = await rig.connect("http://192.0.2.55")
            assert st["led_sequence_supported"] is True
            assert st["led_quadrants"] == 4
            assert st["capabilities"]["led_quadrants"] is True

            # Valid one-hot masks (0, 1, 2, 4, 8) succeed with default one_hot=True
            st2 = await rig.start_led_sequence(masks=[1, 2, 4, 8, 0], dwell_ms=120, settle_ms=20, repeat=1)
            assert st2["led_mask"] == 0
            assert captured_bodies[-1]["one_hot"] is True
            assert captured_bodies[-1]["masks"] == [1, 2, 4, 8, 0]

            # Multi-bit masks MUST raise ValueError under default one_hot=True
            for bad_mask in (3, 5, 6, 7, 12, 15):
                with pytest.raises(ValueError, match="one_hot"):
                    await rig.start_led_sequence(masks=[bad_mask])

            # Explicit one_hot=False allows multi-bit masks and sends one_hot=False
            st3 = await rig.start_led_sequence(masks=[3, 15], dwell_ms=100, settle_ms=10, one_hot=False)
            assert st3["led_mask"] == 15
            assert captured_bodies[-1]["one_hot"] is False
            assert captured_bodies[-1]["masks"] == [3, 15]
        finally:
            await rig.disconnect()

    asyncio.run(_run())


def test_w3a_status_dict_exposes_led_quadrants_0_when_unsupported():
    rig = RigController()
    st = rig.status_dict()
    assert st["led_sequence_supported"] is False
    assert st["led_quadrants"] == 0
    assert st["capabilities"]["led_quadrants"] is False

    rig._apply_remote_status({"led_sequence_supported": True})
    st2 = rig.status_dict()
    assert st2["led_sequence_supported"] is True
    assert st2["led_quadrants"] == 4
    assert st2["capabilities"]["led_quadrants"] is True


# ---------------------------------------------------------------------------
# Contract W3-B: WS phone_status, set_capture_profile, and frame metadata
# ---------------------------------------------------------------------------


def test_w3b_ws_phone_status_and_set_capture_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    with TestClient(server.app) as client:
        sess = client.post("/api/sessions", json={"name": "W3B WS Test"}).json()
        sid = sess["id"]

        with (
            client.websocket_connect(f"/ws/{sid}?role=studio") as ws_studio,
            client.websocket_connect(f"/ws/{sid}?role=single&device_name=iPhone16Pro") as ws_phone,
        ):
            # Drain initial devices_updated
            _ = ws_studio.receive_json()
            _ = ws_phone.receive_json()

            # Phone reports TrueDepth + sensor_mode + ae_wb_locked via phone_status
            ws_phone.send_json(
                {
                    "type": "phone_status",
                    "truedepth_available": True,
                    "sensor_mode": "front_truedepth_ir",
                    "ae_wb_locked": True,
                    "ready": True,
                }
            )
            seen_devices = None
            for _ in range(5):
                msg = ws_studio.receive_json()
                if msg.get("type") == "devices_updated":
                    devs = msg.get("devices") or []
                    if devs and devs[0].get("truedepth_available") is True:
                        seen_devices = devs
                        break
            assert seen_devices is not None
            assert seen_devices[0]["truedepth_available"] is True
            assert seen_devices[0]["sensor_mode"] == "front_truedepth_ir"
            assert seen_devices[0]["ae_wb_locked"] is True

            # Studio switches capture profile -> forwarded to phone only
            ws_studio.send_json(
                {
                    "type": "set_capture_profile",
                    "profile": "photometric_4led",
                    "lock_ae_wb": True,
                }
            )
            forwarded = None
            for _ in range(5):
                m = ws_phone.receive_json()
                if m.get("type") == "set_capture_profile":
                    forwarded = m
                    break
            assert forwarded == {
                "type": "set_capture_profile",
                "profile": "photometric_4led",
                "lock_ae_wb": True,
            }


def test_w3b_upload_preserves_optional_capture_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    jpg = _make_jpeg_bytes()
    with TestClient(server.app) as client:
        sess = client.post("/api/sessions", json={"name": "W3B Meta Test"}).json()
        sid = sess["id"]

        # 1) Via camera_meta JSON (canonical "lidar")
        res1 = client.post(
            f"/api/sessions/{sid}/upload",
            files={"file": ("shot1.jpg", io.BytesIO(jpg), "image/jpeg")},
            data={
                "pair_id": "ps_001",
                "camera_meta": json.dumps(
                    {
                        "sensor_mode": "photometric_4led",
                        "depth_source": "lidar",
                        "led_mask": 4,
                        "ps_group_id": "ps_r1_s1_abc123",
                        "exposure_s": 0.0125,
                        "iso": 100,
                    }
                ),
            },
        )
        assert res1.status_code == 200
        f1 = res1.json()
        assert f1["sensor_mode"] == "photometric_4led"
        assert f1["depth_source"] == "lidar"
        assert f1["led_mask"] == 4
        assert f1["ps_group_id"] == "ps_r1_s1_abc123"
        assert f1["exposure_s"] == pytest.approx(0.0125, abs=1e-6)
        assert f1["iso"] == 100

        # 2) Via explicit form fields (canonical "truedepth")
        res2 = client.post(
            f"/api/sessions/{sid}/upload",
            files={"file": ("shot2.jpg", io.BytesIO(jpg), "image/jpeg")},
            data={
                "pair_id": "td_001",
                "sensor_mode": "front_truedepth_ir",
                "depth_source": "truedepth",
                "led_mask": "8",
                "ps_group_id": "ps_r1_s2_def456",
                "exposure_s": "0.008",
                "iso": "64",
            },
        )
        assert res2.status_code == 200
        f2 = res2.json()
        assert f2["sensor_mode"] == "front_truedepth_ir"
        assert f2["depth_source"] == "truedepth"
        assert f2["led_mask"] == 8
        assert f2["ps_group_id"] == "ps_r1_s2_def456"
        assert f2["exposure_s"] == pytest.approx(0.008, abs=1e-6)
        assert f2["iso"] == 64

        # 3) Non-canonical depth_source strings normalize cleanly to None (omitted)
        res3 = client.post(
            f"/api/sessions/{sid}/upload",
            files={"file": ("shot3.jpg", io.BytesIO(jpg), "image/jpeg")},
            data={
                "pair_id": "bad_ds_001",
                "depth_source": "photometric_4led",
                "camera_meta": json.dumps({"depth_source": "truedepth_ir", "sensor_mode": "rear_1x"}),
            },
        )
        assert res3.status_code == 200
        f3 = res3.json()
        assert "depth_source" not in f3
        assert "depth_source" not in (f3.get("camera_meta") or {})

        # 4) Canonical "mvs" (case-insensitive) preserved cleanly
        res4 = client.post(
            f"/api/sessions/{sid}/upload",
            files={"file": ("shot4.jpg", io.BytesIO(jpg), "image/jpeg")},
            data={"pair_id": "mvs_001", "depth_source": "MVS"},
        )
        assert res4.status_code == 200
        assert res4.json()["depth_source"] == "mvs"

        # Verify persisted in session.json
        reloaded = client.get(f"/api/sessions/{sid}").json()
        assert len(reloaded["frames"]) == 4
        assert reloaded["frames"][0]["ps_group_id"] == "ps_r1_s1_abc123"
        assert reloaded["frames"][1]["sensor_mode"] == "front_truedepth_ir"
        assert reloaded["frames"][1]["depth_source"] == "truedepth"
        assert "depth_source" not in reloaded["frames"][2]


# ---------------------------------------------------------------------------
# Photometric 4-LED Auto-Scan Gates, One-Hot (1,2,4,8) Sequence, & Safety Finally
# ---------------------------------------------------------------------------


def test_w3_photometric_4led_gates_led_support_arm_homed_and_ram(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "is_simulated", True)
    monkeypatch.setattr(server.hub.rig, "url", "mock://simulator")

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "PS Gate Test"}).json()["id"]

        # Gate 1: led_sequence_supported=False -> HTTP 400
        monkeypatch.setattr(server.hub.rig, "led_sequence_supported", False)
        monkeypatch.setattr(server.hub.rig, "arm_homed", True)
        monkeypatch.setattr(
            server,
            "get_host_resources",
            lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 8192.0},
        )
        r1 = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"capture_profile": "photometric_4led", "dry_run": True},
        )
        assert r1.status_code == 400
        assert "led_sequence_supported" in r1.json()["detail"]

        # Gate 2: arm_homed=False -> HTTP 409
        monkeypatch.setattr(server.hub.rig, "led_sequence_supported", True)
        monkeypatch.setattr(server.hub.rig, "arm_homed", False)
        r2 = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"capture_profile": "photometric_4led", "dry_run": True},
        )
        assert r2.status_code == 409
        assert "arm_homed" in r2.json()["detail"]

        # Gate 3: free RAM < 3.0 GB -> HTTP 503
        monkeypatch.setattr(server.hub.rig, "arm_homed", True)
        monkeypatch.setattr(
            server,
            "get_host_resources",
            lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 2048.0},
        )
        r3 = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"capture_profile": "photometric_4led", "dry_run": True},
        )
        assert r3.status_code == 503
        assert "3.00 GB" in r3.json()["detail"]


def test_w3_photometric_4led_sequences_one_hot_and_finally_turns_leds_off_and_estops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "PS Sequence Test"}).json()["id"]

    async def _run() -> None:

        monkeypatch.setattr(server.hub.rig, "connected", True)
        monkeypatch.setattr(server.hub.rig, "is_simulated", True)
        monkeypatch.setattr(server.hub.rig, "url", "mock://simulator")
        monkeypatch.setattr(server.hub.rig, "led_sequence_supported", True)
        monkeypatch.setattr(server.hub.rig, "arm_homed", True)
        monkeypatch.setattr(server.hub.rig, "_stop_requested", False)
        monkeypatch.setattr(server.hub, "connected_devices", lambda _sid: [{"client_id": "p1", "role": "single"}])

        led_calls: List[int] = []
        ws_messages: List[Dict[str, Any]] = []
        estop_calls: List[str] = []

        async def fake_set_leds(mask=None, **_kw):
            m = int(mask or 0)
            led_calls.append(m)
            server.hub.rig.led_mask = m
            return server.hub.rig.status_dict()

        async def fake_move(**kw):
            if "arm_deg" in kw and kw["arm_deg"] is not None:
                server.hub.rig.arm_deg = float(kw["arm_deg"])
            if "turntable_deg" in kw and kw["turntable_deg"] is not None:
                server.hub.rig.turntable_deg = float(kw["turntable_deg"])
            return server.hub.rig.status_dict()

        async def fake_home():
            return server.hub.rig.status_dict()

        async def fake_broadcast(_sid: str, payload: Dict[str, Any], roles=None):
            ws_messages.append(dict(payload))
            if payload.get("type") == "capture_photo":
                pid = payload["pair_id"]
                waiter = server.hub.upload_waiters.get((sid, pid))
                if waiter is not None:
                    ev, rec_list = waiter
                    rec_list.append({"id": f"f_{pid}", "analysis": {"verdict": "pass"}})
                    ev.set()

        async def fake_estop(attempts: int = 3, session_id=None):
            estop_calls.append(str(session_id or ""))
            return server.hub.rig.status_dict()

        monkeypatch.setattr(server.hub.rig, "set_leds", fake_set_leds)
        monkeypatch.setattr(server.hub.rig, "move", fake_move)
        monkeypatch.setattr(server.hub.rig, "home", fake_home)
        monkeypatch.setattr(server.hub, "broadcast", fake_broadcast)
        monkeypatch.setattr(server.hub, "emergency_stop_rig", fake_estop)

        # 1) Happy path: 1 ring x 1 stop -> 4 one-hot shots (1, 2, 4, 8), locked AE/WB, same ps_group_id, LEDs OFF at end
        server.hub.auto_scans[sid] = {
            "status": "running",
            "stop_requested": False,
            "captured_photos": 0,
            "completed_shots": 0,
            "ring_completed_shots": 0,
            "total_shots": 4,
            "capture_profile": "photometric_4led",
        }
        await server._run_auto_scan_loop(
            session_id=sid,
            elevation_angles=[25.0],
            shots_per_ring=1,
            settle_ms=0,
            upload_timeout_s=2.0,
            auto_reconstruct=False,
            recon_detail="full",
            dry_run=False,
            capture_profile="photometric_4led",
        )
        assert server.hub.auto_scans[sid]["status"] == "completed"
        assert server.hub.auto_scans[sid]["completed_shots"] == 4
        assert led_calls[:4] == [1, 2, 4, 8]
        assert led_calls[-1] == 0  # LEDs driven OFF
        assert estop_calls == []

        profile_msgs = [m for m in ws_messages if m.get("type") == "set_capture_profile"]
        assert profile_msgs == [{"type": "set_capture_profile", "profile": "photometric_4led", "lock_ae_wb": True}]

        cap_msgs = [m for m in ws_messages if m.get("type") == "capture_photo"]
        assert len(cap_msgs) == 4
        assert [m["led_mask"] for m in cap_msgs] == [1, 2, 4, 8]
        assert all(m["lock_ae_wb"] is True for m in cap_msgs)
        assert all(m["depth_source"] is None for m in cap_msgs)
        assert len({m["ps_group_id"] for m in cap_msgs}) == 1
        assert cap_msgs[0]["ps_group_id"].startswith("ps_r1_s1_")

        # 1b) front_truedepth_ir & two_pass_lidar_macro emit canonical depth_source ("truedepth" / "lidar")
        for prof, expected_ds in (("front_truedepth_ir", "truedepth"), ("two_pass_lidar_macro", "lidar")):
            ws_messages.clear()
            server.hub.auto_scans[sid] = {
                "status": "running",
                "stop_requested": False,
                "captured_photos": 0,
                "completed_shots": 0,
                "ring_completed_shots": 0,
                "total_shots": 1,
                "capture_profile": prof,
            }
            await server._run_auto_scan_loop(
                session_id=sid,
                elevation_angles=[25.0],
                shots_per_ring=1,
                settle_ms=0,
                upload_timeout_s=2.0,
                auto_reconstruct=False,
                recon_detail="full",
                dry_run=False,
                capture_profile=prof,
            )
            prof_caps = [m for m in ws_messages if m.get("type") == "capture_photo"]
            assert len(prof_caps) == 1
            assert prof_caps[0]["depth_source"] == expected_ds

        # 2) Mid-scan failure: crash on LED Q2 (mask=2) -> finally MUST drive LEDs OFF (0) AND call emergency_stop_rig!
        led_calls.clear()
        estop_calls.clear()

        async def failing_set_leds(mask=None, **_kw):
            m = int(mask or 0)
            led_calls.append(m)
            if m == 2:
                raise RuntimeError("Simulated ESP32 LED rail glitch")
            server.hub.rig.led_mask = m
            return server.hub.rig.status_dict()

        monkeypatch.setattr(server.hub.rig, "set_leds", failing_set_leds)
        server.hub.auto_scans[sid] = {
            "status": "running",
            "stop_requested": False,
            "captured_photos": 0,
            "completed_shots": 0,
            "ring_completed_shots": 0,
            "total_shots": 4,
            "capture_profile": "photometric_4led",
        }
        await server._run_auto_scan_loop(
            session_id=sid,
            elevation_angles=[25.0],
            shots_per_ring=1,
            settle_ms=0,
            upload_timeout_s=2.0,
            auto_reconstruct=False,
            recon_detail="full",
            dry_run=False,
            capture_profile="photometric_4led",
        )
        assert server.hub.auto_scans[sid]["status"] == "failed"
        assert led_calls[-1] == 0
        assert len(estop_calls) == 1

        # 3) Mid-scan asyncio.CancelledError -> finally MUST drive LEDs OFF (0) AND call emergency_stop_rig!
        led_calls.clear()
        estop_calls.clear()

        async def cancelling_set_leds(mask=None, **_kw):
            m = int(mask or 0)
            led_calls.append(m)
            if m == 4:
                raise asyncio.CancelledError()
            server.hub.rig.led_mask = m
            return server.hub.rig.status_dict()

        monkeypatch.setattr(server.hub.rig, "set_leds", cancelling_set_leds)
        server.hub.auto_scans[sid] = {
            "status": "running",
            "stop_requested": False,
            "captured_photos": 0,
            "completed_shots": 0,
            "ring_completed_shots": 0,
            "total_shots": 4,
            "capture_profile": "photometric_4led",
        }
        with pytest.raises(asyncio.CancelledError):
            await server._run_auto_scan_loop(
                session_id=sid,
                elevation_angles=[25.0],
                shots_per_ring=1,
                settle_ms=0,
                upload_timeout_s=2.0,
                auto_reconstruct=False,
                recon_detail="full",
                dry_run=False,
                capture_profile="photometric_4led",
            )
        assert led_calls[-1] == 0
        assert len(estop_calls) == 1

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Contract W3-E: 16 GB RackMac Pixel-Budget Gate
# ---------------------------------------------------------------------------


def test_w3e_16gb_rackmac_pixel_budget_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.active_jobs.clear()

    def _make_session_with_n_frames(n: int, *, rig_calibrated: bool = False) -> Dict[str, Any]:
        frames = [
            {
                "id": f"f_{i:03d}",
                "filename": f"f_{i:03d}.jpg",
                "rig_pose": {"turntable_deg": float(i * 5 % 360), "arm_deg": 25.0} if rig_calibrated else None,
                "analysis": {"verdict": "pass", "pose": {"detected_markers": 4, "pose_valid": True}},
            }
            for i in range(n)
        ]
        data = {
            "id": "scan_w3e",
            "name": "W3E Gate",
            "frames": frames,
        }
        if rig_calibrated:
            data["rig_calibration"] = {"valid": True, "reprojection_rms_mm": 0.42}
        return data

    async def _fake_probe_rk() -> EngineCapabilities:
        return EngineCapabilities(ready=True, hypermesh_metal_supported=False)

    async def _fake_probe_hm() -> EngineCapabilities:
        return EngineCapabilities(ready=True, hypermesh_metal_supported=True)

    submitted_jobs: List[str] = []

    class _DummyTask:
        def add_done_callback(self, _cb):
            return None

    def _fake_submit(**kw):
        submitted_jobs.append(str(kw.get("job_id") or ""))
        coro = kw["coro_factory"]()
        coro.close()
        return _DummyTask()

    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *_a, **_kw: None)
    monkeypatch.setattr(server.hub, "broadcast", lambda *_a, **_kw: asyncio.sleep(0))
    monkeypatch.setattr(server.heavy_job_runner, "submit", _fake_submit)

    async def _run() -> None:
        # 1) 16 GB host + detail="raw" + realitykit + 48 frames -> HTTP 400 guiding to detail="full" or engine="hypermesh"
        monkeypatch.setattr(server.hub, "probe_swift_engine_capabilities", _fake_probe_rk)
        monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 8192.0})
        data48 = _make_session_with_n_frames(48)
        with pytest.raises(HTTPException) as exc_info:
            await server._launch_reconstruction_job("scan_w3e", {"engine": "realitykit", "detail": "raw"}, preloaded_data=data48)
        assert exc_info.value.status_code == 400
        detail_msg = str(exc_info.value.detail)
        assert "detail='full'" in detail_msg
        assert "engine='hypermesh'" in detail_msg

        # 2) Same 16 GB host with explicit allow_unsafe_raw=True -> ALLOWED
        server.hub.active_jobs.clear()
        job_override = await server._launch_reconstruction_job(
            "scan_w3e",
            {"engine": "realitykit", "detail": "raw", "allow_unsafe_raw": True},
            preloaded_data=data48,
        )
        assert job_override["detail"] == "raw"
        assert job_override["max_image_dim"] == 0

        # 3) 24 GB host + detail="raw" + 48 frames -> ALLOWED
        server.hub.active_jobs.clear()
        monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 24576.0, "ram_available_mb": 12000.0})
        job_24g = await server._launch_reconstruction_job(
            "scan_w3e",
            {"engine": "realitykit", "detail": "raw"},
            preloaded_data=data48,
        )
        assert job_24g["detail"] == "raw"

        # 4) 16 GB host + detail="raw" + 47 frames (< 48) -> ALLOWED
        server.hub.active_jobs.clear()
        monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 8192.0})
        job_47 = await server._launch_reconstruction_job(
            "scan_w3e",
            {"engine": "realitykit", "detail": "raw"},
            preloaded_data=_make_session_with_n_frames(47),
        )
        assert job_47["detail"] == "raw"

        # 5) 16 GB host + detail="raw" + 48 frames + eff_engine="hypermesh" -> ALLOWED
        server.hub.active_jobs.clear()
        monkeypatch.setattr(server.hub, "probe_swift_engine_capabilities", _fake_probe_hm)
        job_hm = await server._launch_reconstruction_job(
            "scan_w3e",
            {"engine": "hypermesh", "detail": "raw"},
            preloaded_data=_make_session_with_n_frames(48, rig_calibrated=True),
        )
        assert job_hm["detail"] == "raw"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Contract W3-F (UI IDs, zero innerHTML drift) & Auth Matrix 100% Coverage
# ---------------------------------------------------------------------------


def test_w3f_ui_contract_ids_and_auth_matrix_coverage():
    root = Path(__file__).resolve().parent.parent
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    rig_panel_js = (root / "frontend" / "assets" / "js" / "rig_panel.js").read_text(encoding="utf-8")
    viewport_js = (root / "frontend" / "assets" / "js" / "viewport3d.js").read_text(encoding="utf-8")

    # All required Contract W3-F DOM IDs and values
    for token in (
        'id="surfaceModeSelect"',
        'value="standard"',
        'value="smooth_plastic"',
        'id="smoothPartGuidanceBanner"',
        'id="captureProfileSelect"',
        'value="standard_rear_1x"',
        'value="front_truedepth_ir"',
        'value="two_pass_lidar_macro"',
        'value="photometric_4led"',
        'id="chkPhotometric4Led"',
        'id="viewerLiveLedQuad"',
        "Dim ambient room light for best 4-LED shading",
    ):
        assert token in html, f"Missing Contract W3-F token in frontend/index.html: {token}"

    # Verify viewerLiveLedQuad lives inside viewerLivePill
    pill_start = html.index('id="viewerLivePill"')
    pill_end = html.index("</div>", pill_start)
    assert 'id="viewerLiveLedQuad"' in html[pill_start:pill_end]

    # Zero innerHTML introduced in rig_panel.js or viewport3d.js
    assert ".innerHTML" not in rig_panel_js
    assert ".innerHTML" not in viewport_js

    # Auth matrix stays 100% covered (0 missing, 0 orphans)
    total, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert total >= 120
    assert missing == []
    assert orphans == []
