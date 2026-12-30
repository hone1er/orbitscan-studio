# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for fast pipelined Auto-Scan, bulk frame clear, sensor radar, rig LCD API, and button-trigger IP auth."""

from __future__ import annotations

import asyncio
import inspect
import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from backend import server
from backend.rig_controller import RigController
from backend.server import app, hub
from backend.vision_pipeline import compute_coverage_radar


def test_wait_until_idle_poll_interval_is_fast() -> None:
    src = inspect.getsource(RigController._wait_until_idle)
    assert "asyncio.sleep(0.05)" in src


def test_sensor_driven_coverage_radar_priorities_and_last_sector() -> None:
    # 1. Handheld CoreMotion camera_azimuth_deg + tilt_elevation_deg across all 4 rings (14° / 30° / 46° / 62°)
    frames_handheld = [
        {"motion_meta": {"camera_azimuth_deg": 100.0, "tilt_elevation_deg": 14.0}},
        {"motion_meta": {"camera_azimuth_deg": 70.0, "tilt_elevation_deg": 30.0}},
        {"motion_meta": {"camera_azimuth_deg": 40.0, "tilt_elevation_deg": 46.0}},
        {"motion_meta": {"yaw_deg": -20.0, "pitch_deg": -62.0}},
    ]
    cov_hh = compute_coverage_radar(frames_handheld, bins=12)
    assert cov_hh["ring_count"] == 4
    assert cov_hh["pose_source"] == "phone_sensor"
    assert cov_hh["rings"]["low_el"][0] == 1       # (100 - 100) % 360 = 0°
    assert cov_hh["rings"]["mid_low_el"][1] == 1   # (100 - 70) % 360 = 30°
    assert cov_hh["rings"]["mid_high_el"][2] == 1  # (100 - 40) % 360 = 60°
    assert cov_hh["rings"]["mid_el"][1] == 1       # backwards-compatible union
    assert cov_hh["rings"]["mid_el"][2] == 1
    assert cov_hh["rings"]["high_el"][4] == 1      # (100 - (-20)) % 360 = 120°
    assert cov_hh["last_sector"] == {
        "ring": "high_el",
        "bin": 4,
        "azimuth_deg": 120.0,
        "elevation_deg": 62.0,
        "source": "phone_sensor",
    }
    assert cov_hh["mean_markers_locked"] is None
    assert cov_hh["mean_distance_mm"] is None
    assert "ArUco" not in cov_hh["guidance"]
    assert "cyan" in cov_hh["guidance"]

    # 2. Idle rig parked at 0° does NOT override handheld walking yaw
    frames_idle_rig = [
        {"rig_pose": {"turntable_deg": 0.0, "arm_deg": 15.0, "from_autoscan": False}, "motion_meta": {"camera_azimuth_deg": 10.0, "tilt_elevation_deg": 14.0}},
        {"rig_pose": {"turntable_deg": 0.0, "arm_deg": 15.0, "from_autoscan": False}, "motion_meta": {"camera_azimuth_deg": 280.0, "tilt_elevation_deg": 14.0}},
    ]
    cov_idle = compute_coverage_radar(frames_idle_rig, bins=12)
    assert cov_idle["pose_source"] == "phone_sensor"
    assert cov_idle["rings"]["low_el"][0] == 1
    assert cov_idle["rings"]["low_el"][3] == 1  # (10 - 280) % 360 = 90°

    # 3. Motorized rig_pose uses turntable_deg + prefers REAL phone tilt over arm_deg
    frames_rig = [
        {
            "rig_pose": {"turntable_deg": 180.0, "arm_deg": 15.0, "from_autoscan": True},
            "motion_meta": {"tilt_elevation_deg": 62.0},
        },
        {
            "rig_pose": {"turntable_deg": 210.0, "arm_deg": 46.0, "from_autoscan": True},
        },
    ]
    cov_rig = compute_coverage_radar(frames_rig, bins=12)
    assert cov_rig["pose_source"] == "rig_sensor"
    assert cov_rig["rings"]["high_el"][6] == 1      # real phone tilt 62° beats arm_deg 15°
    assert cov_rig["rings"]["mid_high_el"][7] == 1  # falls back to arm_deg 46° when no phone tilt

    # 4. ArUco pose always takes highest priority over rig_pose & motion_meta
    frames_aruco = [
        {
            "analysis": {"pose": {"pose_valid": True, "azimuth_deg": 300.0, "elevation_deg": 18.0, "distance_mm": 320.0, "detected_markers": 12}},
            "rig_pose": {"turntable_deg": 0.0, "arm_deg": 62.0, "from_autoscan": True},
            "motion_meta": {"camera_azimuth_deg": 10.0, "tilt_elevation_deg": 62.0},
        }
    ]
    cov_aruco = compute_coverage_radar(frames_aruco, bins=12)
    assert cov_aruco["pose_source"] == "aruco"
    assert cov_aruco["rings"]["low_el"][10] == 1
    assert cov_aruco["mean_markers_locked"] == 12.0
    assert cov_aruco["mean_distance_mm"] == 320.0


def test_pipelined_shutter_captured_backpressure_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(hub.rig, "_stop_requested", False)
    hub.clients.clear()
    hub.upload_waiters.clear()
    hub.shutter_waiters.clear()
    hub.shot_rig_poses.clear()

    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "Fast Pipeline"}).json()["id"]
    monkeypatch.setattr(hub.rig, "_stop_requested", False)

    class _DummyWS:
        def __init__(self, handler: Any) -> None:
            self.handler = handler

        async def send_text(self, text: str) -> None:
            msg = json.loads(text)
            if msg.get("type") == "fire_shutter":
                self.handler(msg["pair_id"])

        async def close(self, code: int = 1000, reason: str = "") -> None:
            return None

    async def _run() -> None:
        async def _noop() -> None:
            return None

        # A) shutter_captured returns immediately BEFORE upload completes, then drains cleanly
        state: Dict[str, Any] = {"stop_requested": False, "captured_photos": 0, "message": ""}
        pending: List[tuple[str, asyncio.Event, List[Dict]]] = []
        fired: List[str] = []

        def _on_fire_pipeline(pair_id: str) -> None:
            fired.append(pair_id)
            ev = hub.shutter_waiters.get((sid, pair_id))
            assert ev is not None
            ev.set()

        hub.clients[sid] = {_DummyWS(_on_fire_pipeline): {"client_id": "p_pipe", "role": "single", "device_name": "iPhone", "send_lock": asyncio.Lock()}}

        t0 = time.monotonic()
        await server._trigger_and_capture_shot(
            session_id=sid, state=state, ring_num=1, target_angle=0.0,
            upload_timeout_s=2.0, push=_noop, pending_uploads=pending, max_in_flight=3,
        )
        assert (time.monotonic() - t0) < 0.25
        assert len(pending) == 1
        assert state["captured_photos"] == 0
        assert (sid, fired[0]) in hub.shot_rig_poses

        # B) Backpressure: fill up to 3 in-flight; 4th shot waits until oldest finishes
        await server._trigger_and_capture_shot(
            session_id=sid, state=state, ring_num=1, target_angle=20.0,
            upload_timeout_s=2.0, push=_noop, pending_uploads=pending, max_in_flight=3,
        )
        await server._trigger_and_capture_shot(
            session_id=sid, state=state, ring_num=1, target_angle=40.0,
            upload_timeout_s=2.0, push=_noop, pending_uploads=pending, max_in_flight=3,
        )
        assert len(pending) == 3

        target_pid = pending[0][0]

        async def _finish_oldest() -> None:
            await asyncio.sleep(0.08)
            w = hub.upload_waiters.get((sid, target_pid))
            assert w is not None
            w[1].append({"id": target_pid, "analysis": {"verdict": "pass"}})
            w[0].set()

        fin_task = asyncio.create_task(_finish_oldest())
        t1 = time.monotonic()
        await server._trigger_and_capture_shot(
            session_id=sid, state=state, ring_num=1, target_angle=60.0,
            upload_timeout_s=2.0, push=_noop, pending_uploads=pending, max_in_flight=3,
        )
        await fin_task
        assert (time.monotonic() - t1) >= 0.06
        assert state["captured_photos"] == 1
        assert len(pending) == 3

        for pid, _, _ in list(pending):
            w = hub.upload_waiters.get((sid, pid))
            if w:
                w[1].append({"id": pid, "analysis": {"verdict": "pass"}})
                w[0].set()
        await server._drain_pending_uploads(
            session_id=sid, state=state, pending_uploads=pending, upload_timeout_s=2.0, push=_noop,
        )
        assert state["captured_photos"] == 4
        assert len(pending) == 0

        # C) Backwards-compatible fallback when client never sends shutter_captured (including blur retry)
        attempts = {"n": 0}

        def _on_fire_legacy(pair_id: str) -> None:
            attempts["n"] += 1
            w = hub.upload_waiters.get((sid, pair_id))
            assert w is not None
            verdict = "reject" if attempts["n"] == 1 else "pass"
            w[1].append({"id": pair_id, "analysis": {"verdict": verdict}})
            w[0].set()

        hub.clients[sid] = {_DummyWS(_on_fire_legacy): {"client_id": "p_leg", "role": "single", "device_name": "Web", "send_lock": asyncio.Lock()}}
        state_leg: Dict[str, Any] = {"stop_requested": False, "captured_photos": 0, "message": ""}
        await server._trigger_and_capture_shot(
            session_id=sid, state=state_leg, ring_num=1, target_angle=80.0,
            upload_timeout_s=2.0, push=_noop, pending_uploads=pending,
        )
        assert attempts["n"] == 2
        assert state_leg["captured_photos"] == 2

    try:
        asyncio.run(_run())
    finally:
        hub.clients.clear()
        hub.upload_waiters.clear()
        hub.shutter_waiters.clear()
        hub.shot_rig_poses.clear()


def test_clear_session_frames_endpoint_and_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "Clear Test"}).json()["id"]
        sdir = tmp_path / sid
        # Seed 2 frames + depth sidecar + focus bracket dir
        (sdir / "frames" / "a.jpg").write_bytes(b"img")
        (sdir / "thumbs" / "a.jpg").write_bytes(b"th")
        (sdir / "frames" / "a_depth.bin").write_bytes(b"d")
        (sdir / "frames" / "a_depth.json").write_text("{}")
        bdir = sdir / "brackets" / "fs_1"
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "plane_00.jpg").write_bytes(b"p")
        data = server._load_session(sid)
        data["pair_counter"] = 5
        data["frames"] = [
            {"id": "f_1", "filename": "a.jpg", "analysis": {"verdict": "pass"}},
            {"id": "fs_1", "filename": "b.jpg", "is_focus_stacked": True, "analysis": {"verdict": "pass"}},
        ]
        server._save_session(sid, data)

        # Refuse 409 while auto-scan is running
        hub.auto_scans[sid] = {"status": "running"}
        assert client.delete(f"/api/sessions/{sid}/frames").status_code == 409
        hub.auto_scans.pop(sid, None)

        # Refuse 409 while 3D build is active
        hub.active_jobs[sid] = {"status": "running"}
        assert client.delete(f"/api/sessions/{sid}/frames").status_code == 409
        hub.active_jobs.pop(sid, None)

        # Atomic clear deletes files, brackets, resets coverage, preserves monotonic pair_counter
        res = client.delete(f"/api/sessions/{sid}/frames")
        assert res.status_code == 200
        assert res.json() == {"deleted": 2, "remaining": 0}
        assert not (sdir / "frames" / "a.jpg").exists()
        assert not (sdir / "thumbs" / "a.jpg").exists()
        assert not (sdir / "frames" / "a_depth.bin").exists()
        assert not bdir.exists()
        after = server._load_session(sid)
        assert after["frames"] == []
        assert after["pair_counter"] == 5
        assert after["coverage"]["overall_coverage_pct"] == 0.0

        # Idempotent when empty
        res2 = client.delete(f"/api/sessions/{sid}/frames")
        assert res2.status_code == 200
        assert res2.json() == {"deleted": 0, "remaining": 0}

        shutil.rmtree(sdir, ignore_errors=True)


def test_autoscan_default_settle_ms_and_lcd_noop_and_button_trigger_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-secret-token-xyz")
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)

    # _push_rig_lcd is a safe no-op when no display is detected
    monkeypatch.setattr(hub.rig, "connected", False)
    monkeypatch.setattr(hub.rig, "display_detected", False)
    server._push_rig_lcd("Should No-Op", "Safely")

    headers = {"Authorization": "Bearer master-secret-token-xyz"}
    prev_rig = (
        hub.rig.connected,
        hub.rig.is_simulated,
        hub.rig.ip,
        hub.rig.url,
        hub.rig.elev_mode,
        hub.rig.arm_homed,
        hub.rig.elevation_gear_ratio,
        hub.rig.rig_profile,
    )
    with TestClient(app) as client:
        # POST /api/rig/display works safely when undetected (ok: False, no crash)
        disp = client.post("/api/rig/display", json={"line1": "Hi", "line2": "Test"}, headers=headers)
        assert disp.status_code == 200
        assert disp.json()["ok"] is False

        # Default settle_ms is 200ms in dry-run auto-scan start (use simulator, never touch real LAN rig!)
        sid = client.post("/api/sessions", json={"name": "Settle Default"}, headers=headers).json()["id"]
        try:
            client.post("/api/rig/connect", json={"url": "mock://simulator"}, headers=headers)
            st = client.post(
                f"/api/sessions/{sid}/auto-scan/start",
                json={"manual_arm": True, "dry_run": True, "shots_per_ring": 6, "auto_connect_rig": False},
                headers=headers,
            )
            assert st.status_code == 200
            assert st.json()["settle_ms"] == 200
            client.post(f"/api/sessions/{sid}/auto-scan/stop", headers=headers)
        finally:
            task = hub.auto_scan_tasks.pop(sid, None)
            if task is not None and not task.done():
                task.cancel()
            hub.auto_scans.pop(sid, None)

        # Button trigger auth fix: connected rig's exact IP allowed when ORBITSCAN_RIG_TOKEN is unset
        monkeypatch.setattr(hub.rig, "connected", True)
        monkeypatch.setattr(hub.rig, "is_simulated", False)
        monkeypatch.setattr(hub.rig, "ip", "testclient")
        monkeypatch.setattr(hub.rig, "url", "http://testclient")
        r_ok = client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 101})
        assert r_ok.status_code == 200

        # Non-matching IP still blocked with 401
        monkeypatch.setattr(hub.rig, "ip", "192.0.2.55")
        monkeypatch.setattr(hub.rig, "url", "http://192.0.2.55")
        assert client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 102}).status_code == 401

        # When ORBITSCAN_RIG_TOKEN IS set, connected rig IP alone is NOT enough (strict token required)
        monkeypatch.setenv("ORBITSCAN_RIG_TOKEN", "rig-secret-token-abc")
        monkeypatch.setattr(hub.rig, "ip", "testclient")
        monkeypatch.setattr(hub.rig, "url", "http://testclient")
        assert client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 103}).status_code == 401
        assert client.post(
            "/api/rig/button-trigger",
            json={"action": "start_scan", "seq": 104},
            headers={"X-OrbitScan-Token": "rig-secret-token-abc"},
        ).status_code == 200
        shutil.rmtree(tmp_path / sid, ignore_errors=True)
    (
        hub.rig.connected,
        hub.rig.is_simulated,
        hub.rig.ip,
        hub.rig.url,
        hub.rig.elev_mode,
        hub.rig.arm_homed,
        hub.rig.elevation_gear_ratio,
        hub.rig.rig_profile,
    ) = prev_rig


def test_rig_rename_endpoint_sanitization_persistence_and_esp32_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    prev_rig = (hub.rig.connected, hub.rig.is_simulated, hub.rig.url, hub.rig.hostname, hub.rig.ip, hub.rig.name)
    try:
        with TestClient(app) as client:
            # Invalid non-string/bool payloads rejected with 400
            assert client.post("/api/rig/rename", json={}).status_code == 400
            assert client.post("/api/rig/rename", json={"name": True}).status_code == 400
            assert client.post("/api/rig/rename", json={"name": 123}).status_code == 400

            # Connect simulator, rename with control chars + >40 chars -> sanitized & clamped
            client.post("/api/rig/connect", json={"url": "mock://simulator"})
            raw = "  Bench\nXL\t" + ("A" * 50)
            r = client.post("/api/rig/rename", json={"name": raw})
            assert r.status_code == 200
            clean = r.json()["name"]
            assert "\n" not in clean and "\t" not in clean
            assert clean.startswith("Bench XL ")
            assert len(clean) == 40

            # Persists across reconnect via _rig_names.json
            hub.rig.name = None
            r2 = client.post("/api/rig/connect", json={"url": "mock://simulator"})
            assert r2.status_code == 200
            assert r2.json()["name"] == clean

            # Best-effort push to real ESP32 POST /config without confirm_hardware
            pushed: List[Dict[str, Any]] = []

            class _FakeResp:
                status_code = 200

            class _FakeClient:
                async def post(self, url: str, json: Dict[str, Any], headers: Dict[str, str], timeout: float) -> _FakeResp:
                    pushed.append({"url": url, "json": json})
                    return _FakeResp()

            monkeypatch.setattr(hub.rig, "connected", True)
            monkeypatch.setattr(hub.rig, "is_simulated", False)
            monkeypatch.setattr(hub.rig, "url", "http://192.0.2.99")
            monkeypatch.setattr(hub.rig, "hostname", "orbitscan-rig.local")
            monkeypatch.setattr(hub.rig, "ip", "192.0.2.99")
            monkeypatch.setattr(hub.rig, "_get_client", lambda: _FakeClient())

            r_real = client.post("/api/rig/rename", json={"name": "Garage XL"})
            assert r_real.status_code == 200
            assert r_real.json()["name"] == "Garage XL"
            assert pushed == [{"url": "http://192.0.2.99/config", "json": {"rig_name": "Garage XL"}}]

            # Blank resets name to None
            r_clear = client.post("/api/rig/rename", json={"name": "   "})
            assert r_clear.status_code == 200
            assert r_clear.json()["name"] is None
            assert pushed[-1]["json"] == {"rig_name": ""}

        frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
        html = "\n".join(
            [
                (frontend_dir / "index.html").read_text(encoding="utf-8"),
                *(p.read_text(encoding="utf-8") for p in sorted((frontend_dir / "assets" / "js").glob("*.js"))),
            ]
        )
        for token in ("connRigNameInput", "btnConnSaveRigName", "btnRigRenameInline", "/api/rig/rename"):
            assert token in html
    finally:
        (
            hub.rig.connected,
            hub.rig.is_simulated,
            hub.rig.url,
            hub.rig.hostname,
            hub.rig.ip,
            hub.rig.name,
        ) = prev_rig


def test_rig_saved_state_autoreconnect_push_ack_and_saved_ip_wake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify _rig_state.json persistence, push button ACK, active-verified saved-IP wake, and user disconnect."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "master-secret-token-xyz")
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)

    state_file = tmp_path / "_rig_state.json"
    rig = RigController(state_path_getter=lambda: state_file)
    requests_log: List[tuple[str, str, Any]] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: Dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> Dict[str, Any]:
            return self._payload

    class _FakeRigClient:
        is_closed = False

        def __init__(self, fail_status: bool = False) -> None:
            self.fail_status = fail_status

        async def get(self, url: str, headers: Any = None, timeout: float = 3.0) -> _FakeResp:
            requests_log.append(("GET", url, None))
            if self.fail_status:
                raise RuntimeError("unreachable")
            return _FakeResp(
                200,
                {
                    "online": True,
                    "ip": "192.0.2.44",
                    "hostname": "orbitscan-rig.local",
                    "button_trigger_seq": 7,
                    "pending_action": "start_scan",
                },
            )

        async def post(self, url: str, json: Any = None, headers: Any = None, timeout: float = 3.0) -> _FakeResp:
            requests_log.append(("POST", url, json))
            return _FakeResp(200, {"ok": True})

        async def aclose(self) -> None:
            return None

    async def _run_unit() -> None:
        fake = _FakeRigClient()
        rig._client = fake  # type: ignore[assignment]
        st = await rig.connect("http://192.0.2.44", studio_callback_url="https://studio.local:8443/api/rig/button-trigger")
        assert st["connected"] is True
        assert state_file.is_file()
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved == {"hostname": "orbitscan-rig.local", "ip": "192.0.2.44", "url": "http://192.0.2.44"}
        # Stale pending_action was ACKed on connect so it won't fire a phantom scan
        assert any(m == "POST" and u.endswith("/button/ack") and b == {"seq": 7} for m, u, b in requests_log)

        # esp32_push triggers fire-and-forget /button/ack
        requests_log.clear()
        deduped, ev = await rig.handle_button_trigger("start_scan", seq=8, source="esp32_push")
        assert not deduped and ev["seq"] == 8
        await asyncio.sleep(0.05)
        assert any(m == "POST" and u.endswith("/button/ack") and b == {"seq": 8} for m, u, b in requests_log)

        # Restarted controller loads _rig_state.json and auto-reconnects
        rig2 = RigController(state_path_getter=lambda: state_file)
        rig2._client = _FakeRigClient()  # type: ignore[assignment]
        rig2.load_saved_state()
        assert rig2.saved_ip == "192.0.2.44"
        st2 = await rig2.auto_reconnect_saved(studio_callback_url="https://studio.local:8443/api/rig/button-trigger")
        assert st2 is not None and st2["connected"] is True

        # User-initiated disconnect blocks auto-reconnect
        await rig2.disconnect(user_initiated=True)
        assert rig2._user_disconnected is True
        assert await rig2.auto_reconnect_saved() is None

    asyncio.run(_run_unit())

    # Middleware saved-IP wake check with active verification + strict ORBITSCAN_RIG_TOKEN override
    prev_hub = (
        hub.rig.connected,
        hub.rig.is_simulated,
        hub.rig.ip,
        hub.rig.url,
        hub.rig.saved_ip,
        hub.rig.saved_url,
        hub.rig._user_disconnected,
    )
    try:
        state_file.write_text(
            json.dumps({"url": "http://testclient", "ip": "testclient", "hostname": "orbitscan-rig.local"}),
            encoding="utf-8",
        )
        hub.rig.connected = False
        hub.rig.is_simulated = False
        hub.rig.ip = None
        hub.rig.url = None
        hub.rig.saved_ip = None
        hub.rig.saved_url = None
        hub.rig._user_disconnected = False

        called_connect: List[str] = []

        async def _fake_verify_ok(url: str, *, token: Any = None, studio_callback_url: Any = None, ack_stale_pending: bool = True) -> Dict[str, Any]:
            called_connect.append(url)
            assert ack_stale_pending is False
            hub.rig.connected = True
            hub.rig.is_simulated = False
            hub.rig.ip = "testclient"
            hub.rig.url = url
            return hub.rig.status_dict()

        async def _fake_verify_fail(url: str, **kwargs: Any) -> Dict[str, Any]:
            raise RuntimeError("not a rig")

        with TestClient(app) as client:
            # Failed active verification -> 403
            monkeypatch.setattr(hub.rig, "connect", _fake_verify_fail)
            r_fail = client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 201})
            assert r_fail.status_code == 403

            # Successful active verification -> 200 and rig reconnected
            monkeypatch.setattr(hub.rig, "connect", _fake_verify_ok)
            r_wake = client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 202})
            assert r_wake.status_code == 200
            assert called_connect == ["http://testclient"]
            assert hub.rig.connected is True

            # Explicit user disconnect blocks saved-IP wake -> 401
            hub.rig.connected = False
            hub.rig._user_disconnected = True
            assert client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 203}).status_code == 401

            # ORBITSCAN_RIG_TOKEN always overrides IP auth -> 401 without token
            hub.rig._user_disconnected = False
            monkeypatch.setenv("ORBITSCAN_RIG_TOKEN", "strict-rig-token")
            assert client.post("/api/rig/button-trigger", json={"action": "start_scan", "seq": 204}).status_code == 401
    finally:
        (
            hub.rig.connected,
            hub.rig.is_simulated,
            hub.rig.ip,
            hub.rig.url,
            hub.rig.saved_ip,
            hub.rig.saved_url,
            hub.rig._user_disconnected,
        ) = prev_hub


def test_finish_autoscan_returns_and_broadcasts_recon_job_and_jpeg_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Finish & Build immediately returns + broadcasts reconstruction_update, and JPEG draft keeps EXIF upright."""
    import numpy as np
    from PIL import Image
    from backend.vision_pipeline import preprocess_handheld_frame_file

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", tmp_path / "fake-engine")
    (tmp_path / "fake-engine").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    # 1. Verify JPEG im.draft() preserves EXIF orientation reset safely
    jpg_in = tmp_path / "dim_rot.jpg"
    jpg_out = tmp_path / "dim_rot_out.jpg"
    arr = np.full((600, 400, 3), 40, dtype=np.uint8)
    arr[:300, :, :] = 70
    im = Image.fromarray(arr)
    exif = im.getexif()
    exif[274] = 6  # Rotate 90 CW -> upright is 600 wide x 400 tall
    im.save(jpg_in, format="JPEG", quality=92, exif=exif.tobytes())
    info = preprocess_handheld_frame_file(jpg_in, jpg_out, auto_only=True, max_dim=320)
    assert info["enhanced"] is True
    with Image.open(jpg_out) as out_im:
        assert out_im.size[0] >= out_im.size[1]  # rotated upright landscape
        assert out_im.getexif().get(274, 1) == 1

    # 2. Verify finish_auto_scan immediately broadcasts reconstruction_update & returns reconstruction job
    seen_events: List[Dict[str, Any]] = []

    async def _fake_pipeline(**kwargs: Any) -> None:
        await asyncio.sleep(0.01)

    orig_broadcast = hub.broadcast

    async def _spy_broadcast(session_id: str, payload: Dict[str, Any]) -> None:
        seen_events.append(payload)
        await orig_broadcast(session_id, payload)

    monkeypatch.setattr(server, "_run_reconstruction_pipeline", _fake_pipeline)
    monkeypatch.setattr(hub, "broadcast", _spy_broadcast)

    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "Fast Finish"}).json()["id"]
        data = server._load_session(sid)
        data["frames"] = [
            {"id": f"f_{i}", "filename": f"f_{i}.jpg", "analysis": {"verdict": "pass"}}
            for i in range(6)
        ]
        server._save_session(sid, data)
        hub.auto_scans[sid] = {
            "status": "waiting_for_arm",
            "manual_arm": True,
            "auto_reconstruct": True,
            "ring_index": 4,
            "captured_photos": 6,
            "shots_per_ring": 6,
            "detail": "medium",
            "cpu_mode": "balanced",
        }
        try:
            r = client.post(f"/api/sessions/{sid}/auto-scan/finish", json={"auto_reconstruct": True})
            assert r.status_code == 200
            body = r.json()
            assert body["status"] == "completed"
            assert body["reconstruction"]["status"] == "running"
            assert body["reconstruction"]["stage"] == "staging"
            assert body["reconstruction"]["stage_detail"] == "Staging 0 / 6 frames…"
            ev_types = [e.get("type") for e in seen_events]
            assert "autoscan_update" in ev_types
            assert "reconstruction_update" in ev_types
            recon_ev = next(e for e in seen_events if e.get("type") == "reconstruction_update")
            assert recon_ev["job"]["stage_detail"] == "Staging 0 / 6 frames…"
        finally:
            hub.auto_scans.pop(sid, None)
            hub.active_jobs.pop(sid, None)
            task = hub.active_tasks.pop(sid, None)
            if task is not None and not task.done():
                task.cancel()
            shutil.rmtree(tmp_path / sid, ignore_errors=True)


def test_full_auto_multi_ring_continuous_rotation_without_unwinding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full Auto must step continuously from current turntable_deg across all rings without unwinding to 0°."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    rig = hub.rig
    monkeypatch.setattr(rig, "connected", True)
    monkeypatch.setattr(rig, "is_simulated", False)
    monkeypatch.setattr(rig, "elev_mode", "stepper")
    monkeypatch.setattr(rig, "rig_profile", "xl_450")
    monkeypatch.setattr(rig, "arm_homed", True)
    monkeypatch.setattr(rig, "turntable_deg", 1080.0)
    monkeypatch.setattr(rig, "arm_deg", 20.0)
    monkeypatch.setattr(rig, "_stop_requested", False)

    events: List[tuple[str, Any]] = []
    tt_moves: List[float] = []
    arm_moves: List[float] = []
    home_calls: List[int] = []
    fired_shots: List[str] = []

    async def _esp32_like_move(turntable_deg: float | None = None, arm_deg: float | None = None) -> Dict[str, Any]:
        if arm_deg is not None:
            rig.arm_deg = float(arm_deg)
            arm_moves.append(float(arm_deg))
            events.append(("arm", float(arm_deg)))
        if turntable_deg is not None:
            rig.turntable_deg = float(turntable_deg)
            tt_moves.append(float(turntable_deg))
            events.append(("tt", float(turntable_deg)))
        return rig.status_dict()

    async def _esp32_like_home() -> Dict[str, Any]:
        # Matches firmware/esp32_orbitscan_rig/src/http_api.cpp: snap turntable mod 360 instead of unwinding to 0°
        rem = rig.turntable_deg % 360.0
        if rem > 180.0:
            rem -= 360.0
        elif rem < -180.0:
            rem += 360.0
        rig.turntable_deg = round(rig.turntable_deg - rem, 2)
        rig.arm_deg = 20.0
        rig.arm_homed = True
        home_calls.append(len(tt_moves))
        events.append(("home", rig.turntable_deg))
        return rig.status_dict()

    monkeypatch.setattr(rig, "move", _esp32_like_move)
    monkeypatch.setattr(rig, "home", _esp32_like_home)
    monkeypatch.setattr(
        hub,
        "connected_devices",
        lambda _sid: [{"client_id": "phone-1", "role": "single", "ready": True}],
    )

    orig_broadcast = hub.broadcast

    async def _fake_phone_broadcast(session_id: str, payload: Dict[str, Any], roles: Any = None) -> None:
        if payload.get("type") == "fire_shutter":
            pid = str(payload["pair_id"])
            fired_shots.append(pid)
            waiter = hub.upload_waiters.get((session_id, pid))
            if waiter is not None:
                ev, rec = waiter
                rec.append({"id": f"f_{pid}", "pair_id": pid, "analysis": {"verdict": "pass"}})
                ev.set()
            return
        await orig_broadcast(session_id, payload, roles=roles)

    monkeypatch.setattr(hub, "broadcast", _fake_phone_broadcast)

    def _run_case(sid: str, angles: List[float], shots_per_ring: int) -> Dict[str, Any]:
        hub.auto_scans[sid] = {
            "status": "running",
            "stop_requested": False,
            "manual_arm": False,
            "auto_reconstruct": False,
            "dry_run": False,
            "settle_ms": 0,
            "upload_timeout_s": 2.0,
            "elevation_angles": angles,
            "shots_per_ring": shots_per_ring,
            "ring_index": 1,
            "total_rings": len(angles),
            "ring_completed_shots": 0,
            "completed_shots": 0,
            "captured_photos": 0,
            "total_shots": len(angles) * shots_per_ring,
            "next_suggested_deg": None,
            "arm_deg": rig.arm_deg,
            "turntable_deg": rig.turntable_deg,
            "message": "",
        }
        asyncio.run(
            server._run_auto_scan_loop(
                session_id=sid,
                elevation_angles=angles,
                shots_per_ring=shots_per_ring,
                settle_ms=0,
                upload_timeout_s=2.0,
                auto_reconstruct=False,
                recon_detail="preview",
                dry_run=False,
            )
        )
        return dict(hub.auto_scans[sid])

    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "Full Auto Continuous"}).json()["id"]
        try:
            # 1a. Homed XL rig at 1080° — 4-ring High-Detail ([15, 30, 46, 62] × 6 = 24 shots)
            st4 = _run_case(sid, [15.0, 30.0, 46.0, 62.0], 6)
            assert st4["status"] == "completed"
            assert st4["captured_photos"] == 24
            assert st4["completed_shots"] == 24
            assert len(fired_shots) == 24
            assert arm_moves == [15.0, 30.0, 46.0, 62.0]
            assert home_calls == [24]  # NOT called before Ring 1; only once at end to park
            assert tt_moves[0] == 1080.0
            deltas4 = [round(tt_moves[i] - tt_moves[i - 1], 2) for i in range(1, len(tt_moves))]
            assert all(d in (0.0, 60.0) for d in deltas4), f"Unexpected rewind/jump in 4-ring deltas: {deltas4}"
            assert all(a >= 1080.0 for a in tt_moves)

            # 1b. Homed XL rig at 1080° — 2-ring Fast ([18, 50] × 6 = 12 shots)
            events.clear()
            tt_moves.clear()
            arm_moves.clear()
            home_calls.clear()
            fired_shots.clear()
            rig.turntable_deg = 1080.0
            rig.arm_homed = True

            st2 = _run_case(sid, [18.0, 50.0], 6)
            assert st2["status"] == "completed"
            assert st2["captured_photos"] == 12
            assert st2["completed_shots"] == 12
            assert len(fired_shots) == 12
            assert arm_moves == [18.0, 50.0]
            assert home_calls == [12]
            assert tt_moves[0] == 1080.0
            deltas2 = [round(tt_moves[i] - tt_moves[i - 1], 2) for i in range(1, len(tt_moves))]
            assert all(d in (0.0, 60.0) for d in deltas2), f"Unexpected rewind/jump in 2-ring deltas: {deltas2}"

            # 2. Unhomed XL rig at 1100° — interlock MUST home first (snapping mod 360 to 1080°), then sweep forward
            events.clear()
            tt_moves.clear()
            arm_moves.clear()
            home_calls.clear()
            fired_shots.clear()
            rig.turntable_deg = 1100.0
            rig.arm_homed = False

            stu = _run_case(sid, [18.0, 50.0], 6)
            assert stu["status"] == "completed"
            assert stu["captured_photos"] == 12
            assert stu["completed_shots"] == 12
            assert events[0] == ("home", 1080.0)
            assert home_calls == [0, 12]
            assert arm_moves == [18.0, 50.0]
            assert tt_moves[0] == 1080.0
            assert 0.0 not in tt_moves
            deltas_u = [round(tt_moves[i] - tt_moves[i - 1], 2) for i in range(1, len(tt_moves))]
            assert all(d in (0.0, 60.0) for d in deltas_u), f"Unexpected rewind/jump in unhomed deltas: {deltas_u}"
        finally:
            hub.auto_scans.pop(sid, None)
            shutil.rmtree(tmp_path / sid, ignore_errors=True)

    # 3. Frontend syncs connected_devices in renderDevices and orbitscan_rig_arm_mode across tabs
    app_js = (Path(__file__).resolve().parents[1] / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
    assert "if (currentSession) currentSession.connected_devices = Array.isArray(devices) ? devices : [];" in app_js
    assert 'if (e.key === "orbitscan_rig_arm_mode")' in app_js
    assert 'window.addEventListener("storage"' in app_js


def test_clean_blurry_tracks_poses_and_cleanup_scan_recaptures_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cleaning blurry shots tracks deduped rig poses, and Clean-Up Scan re-shoots only those angles with retries."""
    from backend.auth_matrix import audit_app_route_coverage

    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)

    reg_count, missing, orphans = audit_app_route_coverage(app)
    assert reg_count > 130
    assert missing == [], f"Missing auth policies: {missing}"
    assert orphans == [], f"Orphan auth policies: {orphans}"

    rig = hub.rig
    monkeypatch.setattr(rig, "connected", True)
    monkeypatch.setattr(rig, "is_simulated", False)
    monkeypatch.setattr(rig, "elev_mode", "stepper")
    monkeypatch.setattr(rig, "rig_profile", "xl_450")
    monkeypatch.setattr(rig, "arm_homed", True)
    monkeypatch.setattr(rig, "turntable_deg", 720.0)
    monkeypatch.setattr(rig, "arm_deg", 20.0)
    monkeypatch.setattr(rig, "_stop_requested", False)

    tt_moves: List[float] = []
    arm_moves: List[float] = []
    home_calls: List[int] = []
    fired_poses: List[tuple[float, float, str]] = []
    retake_attempts_by_pose: Dict[tuple[float, float], int] = {}

    async def _esp32_like_move(turntable_deg: float | None = None, arm_deg: float | None = None) -> Dict[str, Any]:
        if arm_deg is not None:
            rig.arm_deg = float(arm_deg)
            arm_moves.append(float(arm_deg))
        if turntable_deg is not None:
            rig.turntable_deg = float(turntable_deg)
            tt_moves.append(float(turntable_deg))
        return rig.status_dict()

    async def _esp32_like_home() -> Dict[str, Any]:
        rem = rig.turntable_deg % 360.0
        if rem > 180.0:
            rem -= 360.0
        elif rem < -180.0:
            rem += 360.0
        rig.turntable_deg = round(rig.turntable_deg - rem, 2)
        rig.arm_deg = 20.0
        rig.arm_homed = True
        home_calls.append(len(tt_moves))
        return rig.status_dict()

    monkeypatch.setattr(rig, "move", _esp32_like_move)
    monkeypatch.setattr(rig, "home", _esp32_like_home)
    monkeypatch.setattr(
        hub,
        "connected_devices",
        lambda _sid: [{"client_id": "phone-1", "role": "single", "ready": True}],
    )

    orig_broadcast = hub.broadcast

    async def _fake_phone_broadcast(session_id: str, payload: Dict[str, Any], roles: Any = None) -> None:
        if payload.get("type") == "fire_shutter":
            pid = str(payload["pair_id"])
            pose = hub.shot_rig_poses.get((session_id, pid)) or {}
            key = (round(float(pose.get("arm_deg", rig.arm_deg)), 1), round(float(pose.get("turntable_deg", rig.turntable_deg % 360.0)), 1))
            fired_poses.append((key[0], key[1], pid))
            n = retake_attempts_by_pose.get(key, 0) + 1
            retake_attempts_by_pose[key] = n
            # Simulate attempt 1 at (15.0, 20.0) coming back blurry, attempt 2 coming back sharp!
            verdict = "reject" if (key == (15.0, 20.0) and n == 1) else "pass"
            frame_id = f"f_cu_{pid}_{n}"
            fname = f"{pid}.jpg"
            sdir = tmp_path / session_id
            (sdir / "frames" / fname).write_bytes(b"\xff\xd8\xff\xd9")
            (sdir / "thumbs" / fname).write_bytes(b"\xff\xd8\xff\xd9")
            rec_obj = {
                "id": frame_id,
                "filename": fname,
                "pair_id": pid,
                "analysis": {"verdict": verdict, "quality": {"sharpness": 12.0 if verdict == "reject" else 88.0}},
                "rig_pose": {"arm_deg": key[0], "turntable_deg": key[1], "from_autoscan": True, "from_cleanup": True},
            }
            async with hub.session_lock(session_id):
                d = server._load_session(session_id)
                d["frames"].append(rec_obj)
                d["coverage"] = server.compute_coverage_radar(d["frames"])
                server._save_session(session_id, d)
            waiter = hub.upload_waiters.get((session_id, pid))
            if waiter is not None:
                ev, rec = waiter
                rec.append(rec_obj)
                ev.set()
            return
        await orig_broadcast(session_id, payload, roles=roles)

    monkeypatch.setattr(hub, "broadcast", _fake_phone_broadcast)

    with TestClient(app) as client:
        sid = client.post("/api/sessions", json={"name": "Cleanup Scan Test"}).json()["id"]
        sdir = tmp_path / sid
        try:
            # Seed frames: 1 sharp, 3 distinct blurry rig poses, 1 dup-angle blurry pose, 1 handheld blurry (no rig_pose)
            seed_frames = [
                ("f_sharp", "auto_r1_001.jpg", "pass", {"arm_deg": 15.0, "turntable_deg": 0.0, "from_autoscan": True}, "auto_r1_001"),
                ("f_b1", "auto_r1_002.jpg", "reject", {"arm_deg": 15.0, "turntable_deg": 20.0, "from_autoscan": True}, "auto_r1_002"),
                ("f_b1_dup", "auto_r1_003.jpg", "reject", {"arm_deg": 15.4, "turntable_deg": 21.0, "from_autoscan": True}, "auto_r1_003"),
                ("f_b2", "auto_r1_010.jpg", "reject", {"arm_deg": 15.0, "turntable_deg": 180.0, "from_autoscan": True}, "auto_r1_010"),
                ("f_b3", "auto_r3_040.jpg", "reject", {"arm_deg": 46.0, "turntable_deg": 100.0, "from_autoscan": True}, "auto_r3_040"),
                ("f_hh", "handheld_01.jpg", "reject", None, None),
            ]
            d = server._load_session(sid)
            for fid, fname, verdict, rp, pid in seed_frames:
                (sdir / "frames" / fname).write_bytes(b"img")
                (sdir / "thumbs" / (Path(fname).stem + ".jpg")).write_bytes(b"th")
                rec: Dict[str, Any] = {
                    "id": fid,
                    "filename": fname,
                    "pair_id": pid,
                    "analysis": {"verdict": verdict, "quality": {"sharpness": 10.0 if verdict == "reject" else 80.0}, "warnings": ["Image is blurry"] if verdict == "reject" else []},
                }
                if rp is not None:
                    rec["rig_pose"] = rp
                d["frames"].append(rec)
            server._save_session(sid, d)

            # 1. Clean blurry atomically -> deletes 5 blurry frames, keeps 1 sharp, queues 3 deduped rig poses
            clean_res = client.post(f"/api/sessions/{sid}/frames/clean-blurry")
            assert clean_res.status_code == 200
            clean_body = clean_res.json()
            assert clean_body["deleted"] == 5
            assert clean_body["remaining"] == 1
            assert clean_body["untracked_no_pose"] == 1
            assert len(clean_body["cleanup_targets"]) == 3
            assert not (sdir / "frames" / "auto_r1_002.jpg").exists()
            assert (sdir / "frames" / "auto_r1_001.jpg").exists()

            sess_body = client.get(f"/api/sessions/{sid}").json()
            assert len(sess_body["cleanup_targets"]) == 3

            # 2. Single blurry frame delete also records its rig_pose into cleanup_targets
            d = server._load_session(sid)
            (sdir / "frames" / "single_bad.jpg").write_bytes(b"img")
            (sdir / "thumbs" / "single_bad.jpg").write_bytes(b"th")
            d["frames"].append({
                "id": "f_single_bad",
                "filename": "single_bad.jpg",
                "pair_id": "auto_r4_099",
                "analysis": {"verdict": "reject", "quality": {"sharpness": 9.0}},
                "rig_pose": {"arm_deg": 62.0, "turntable_deg": 240.0, "from_autoscan": True},
            })
            server._save_session(sid, d)
            assert client.delete(f"/api/sessions/{sid}/frames/f_single_bad").status_code == 200
            assert len(client.get(f"/api/sessions/{sid}").json()["cleanup_targets"]) == 4

            # Remove the extra 62° target so we test exact 3-spot run below
            d = server._load_session(sid)
            d["cleanup_targets"] = [t for t in d["cleanup_targets"] if float(t["arm_deg"]) < 60.0]
            server._save_session(sid, d)

            # 3. Full Auto Clean-Up Scan from turntable_deg=720° (no unwind, no pre-home, automatic retry on blurry retake)
            r_cu = client.post(
                f"/api/sessions/{sid}/auto-scan/cleanup",
                json={"manual_arm": False, "settle_ms": 0, "max_retries": 2, "upload_timeout_s": 2.0, "auto_reconstruct": False},
            )
            assert r_cu.status_code == 200
            final_cu = None
            for _ in range(80):
                st = client.get(f"/api/sessions/{sid}").json()
                final_cu = st.get("auto_scan")
                if final_cu and final_cu["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)

            assert final_cu is not None and final_cu["status"] == "completed"
            assert final_cu["cleanup_resolved"] == 3
            assert final_cu["cleanup_remaining"] == 0
            assert final_cu["captured_photos"] == 3
            assert home_calls == [3]  # NOT called before Ring 1; only once at end
            assert arm_moves == [15.0, 46.0]
            assert all(a >= 720.0 for a in tt_moves), f"Unexpected backward unwind: {tt_moves}"
            assert retake_attempts_by_pose[(15.0, 20.0)] == 2  # retried once after blurry retake
            after_frames = server._load_session(sid)["frames"]
            # Original 1 sharp + 3 recaptured sharp (failed blurry retake at 15°/20° auto-removed!)
            assert len(after_frames) == 4
            assert all((f.get("analysis") or {}).get("verdict") != "reject" for f in after_frames)
            assert client.get(f"/api/sessions/{sid}").json()["cleanup_targets"] == []

            # 4. Manual Arm Clean-Up Scan on unhomed XL stepper: NEVER calls home() or moves arm_deg, only shoots 1st ring
            d = server._load_session(sid)
            d["cleanup_targets"] = [
                {"id": "cu_m1", "arm_deg": 18.0, "turntable_deg": 45.0, "ring_index": 1},
                {"id": "cu_m2", "arm_deg": 50.0, "turntable_deg": 90.0, "ring_index": 2},
            ]
            server._save_session(sid, d)
            rig.arm_homed = False
            rig.turntable_deg = 1080.0
            tt_moves.clear()
            arm_moves.clear()
            home_calls.clear()

            r_m = client.post(
                f"/api/sessions/{sid}/auto-scan/cleanup",
                json={"manual_arm": True, "settle_ms": 0, "max_retries": 0, "upload_timeout_s": 2.0, "auto_reconstruct": False},
            )
            assert r_m.status_code == 200
            for _ in range(60):
                st = client.get(f"/api/sessions/{sid}").json()
                final_cu = st.get("auto_scan")
                if final_cu and final_cu["status"] in ("completed", "failed"):
                    break
                time.sleep(0.05)
            assert final_cu["status"] == "completed"
            assert home_calls == []
            assert arm_moves == []
            assert len(tt_moves) == 1
            rem = client.get(f"/api/sessions/{sid}").json()["cleanup_targets"]
            assert [t["id"] for t in rem] == ["cu_m2"]

            # 5. Dismiss endpoint clears remaining targets cleanly
            clr = client.delete(f"/api/sessions/{sid}/cleanup-targets")
            assert clr.status_code == 200
            assert clr.json() == {"cleared": 1, "cleanup_targets": []}
            assert client.get(f"/api/sessions/{sid}").json()["cleanup_targets"] == []
        finally:
            hub.auto_scans.pop(sid, None)
            shutil.rmtree(sdir, ignore_errors=True)


def test_rig_http_hardening_retries_and_busy_suppression(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify no-keepalive client, _wait_until_idle transient retries, move retry vs 409, and busy polling suppression."""
    import httpx
    from backend.rig_controller import RigNotHomedError

    async def _run() -> None:
        # 1. _get_client disables keep-alive pooling for ESP32 single-shot WebServer
        rig = RigController()
        client = rig._get_client()
        try:
            pool_limits = client._transport._pool._max_keepalive_connections  # type: ignore[attr-defined]
            assert pool_limits == 0
        finally:
            await rig._close_client()

        # 2. _wait_until_idle survives transient ReadTimeout("") and RemoteProtocolError("")
        rig = RigController()
        rig.connected = True
        rig.is_simulated = False
        rig.url = "http://orbitscan-rig.local"
        rig.saved_url = rig.url
        rig.busy = True

        idle_calls = 0

        class _FlakyIdleClient:
            async def get(self, url: str, headers: Any = None, timeout: float = 5.0) -> httpx.Response:
                nonlocal idle_calls
                idle_calls += 1
                if idle_calls == 1:
                    raise httpx.ReadTimeout("")
                if idle_calls == 2:
                    raise httpx.RemoteProtocolError("")
                return httpx.Response(
                    200,
                    json={"online": True, "busy": False, "turntable_deg": 15.0, "arm_deg": 20.0},
                    request=httpx.Request("GET", url),
                )

        await rig._wait_until_idle(_FlakyIdleClient(), timeout_s=5.0)  # type: ignore[arg-type]
        assert idle_calls == 3
        assert rig.busy is False
        assert rig.turntable_deg == 15.0

        # 3. _wait_until_idle raises descriptive non-empty RuntimeError after consecutive timeouts
        rig.busy = True
        fail_calls = 0

        class _DeadIdleClient:
            async def get(self, url: str, headers: Any = None, timeout: float = 5.0) -> httpx.Response:
                nonlocal fail_calls
                fail_calls += 1
                raise httpx.ReadTimeout("")

        with pytest.raises(RuntimeError) as exc_info:
            await rig._wait_until_idle(_DeadIdleClient(), timeout_s=5.0, max_consecutive_errors=3)  # type: ignore[arg-type]
        assert fail_calls == 3
        err_msg = str(exc_info.value)
        assert "ReadTimeout" in err_msg and err_msg.strip() != ""

        # 4. move() retries transient ReadTimeout("") on POST /move and succeeds,
        #    while HTTP 409 immediately raises RigNotHomedError on attempt 1 (zero retries).
        rig.busy = False
        rig.elev_mode = "stepper"
        rig.arm_homed = True
        post_calls = 0

        class _FlakyMoveClient:
            is_closed = False

            async def post(self, url: str, json: Any = None, headers: Any = None, timeout: float = 10.0) -> httpx.Response:
                nonlocal post_calls
                post_calls += 1
                if post_calls == 1:
                    raise httpx.ReadTimeout("")
                return httpx.Response(
                    200,
                    json={"online": True, "busy": False, "turntable_deg": 30.0, "arm_deg": 20.0, "arm_homed": True},
                    request=httpx.Request("POST", url),
                )

            async def get(self, url: str, headers: Any = None, timeout: float = 5.0) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={"online": True, "busy": False, "turntable_deg": 30.0, "arm_deg": 20.0},
                    request=httpx.Request("GET", url),
                )

        rig._client = _FlakyMoveClient()  # type: ignore[assignment]
        st = await rig.move(turntable_deg=30.0)
        assert post_calls == 2
        assert st["turntable_deg"] == 30.0

        conflict_calls = 0

        class _ConflictMoveClient:
            is_closed = False

            async def post(self, url: str, json: Any = None, headers: Any = None, timeout: float = 10.0) -> httpx.Response:
                nonlocal conflict_calls
                conflict_calls += 1
                return httpx.Response(409, json={"error": "Not homed"}, request=httpx.Request("POST", url))

        rig._client = _ConflictMoveClient()  # type: ignore[assignment]
        with pytest.raises(RigNotHomedError):
            await rig.move(arm_deg=30.0)
        assert conflict_calls == 1
        assert rig.arm_homed is False

        # 5. poll_once() and set_display() skip HTTP calls while rig.busy is True
        rig.busy = True
        rig.display_detected = True
        busy_http_calls = 0

        class _NoTouchClient:
            is_closed = False

            async def get(self, *args: Any, **kwargs: Any) -> httpx.Response:
                nonlocal busy_http_calls
                busy_http_calls += 1
                raise AssertionError("poll_once must not call ESP32 while busy")

            async def post(self, *args: Any, **kwargs: Any) -> httpx.Response:
                nonlocal busy_http_calls
                busy_http_calls += 1
                raise AssertionError("set_display must not call ESP32 while busy")

        rig._client = _NoTouchClient()  # type: ignore[assignment]
        assert await rig.poll_once() is None
        assert await rig.set_display("Ring 1/4", "Moving") is False
        assert busy_http_calls == 0

    asyncio.run(_run())


def test_autoscan_loop_formats_empty_timeout_exception_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Empty-string httpx.ReadTimeout('') must never produce `Auto-Scan error: ""` and must log traceback."""
    import logging
    import httpx

    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(hub, "connected_devices", lambda sid=None: [{"id": "iphone-1"}])

    prev_rig = (
        hub.rig.connected,
        hub.rig.is_simulated,
        hub.rig.elev_mode,
        hub.rig.arm_homed,
        hub.rig._stop_requested,
        hub.rig.turntable_deg,
        hub.rig.arm_deg,
    )
    try:
        hub.rig.connected = True
        hub.rig.is_simulated = False
        hub.rig.elev_mode = "servo"
        hub.rig.arm_homed = True
        hub.rig._stop_requested = False
        hub.rig.turntable_deg = 0.0
        hub.rig.arm_deg = 20.0

        async def _timeout_move(**kwargs: Any) -> Dict[str, Any]:
            raise httpx.ReadTimeout("")

        async def _noop_stop(attempts: int = 3, session_id: Any = None) -> Dict[str, Any]:
            return hub.rig.status_dict()

        async def _noop_broadcast(sid: str, msg: Dict[str, Any], roles: Any = None) -> None:
            return None

        monkeypatch.setattr(hub.rig, "move", _timeout_move)
        monkeypatch.setattr(hub, "emergency_stop_rig", _noop_stop)
        monkeypatch.setattr(hub, "broadcast", _noop_broadcast)

        with TestClient(app) as client:
            sid = client.post("/api/sessions", json={"name": "Empty Err Format Test"}).json()["id"]
            sdir = tmp_path / sid
            try:
                hub.auto_scans[sid] = {
                    "status": "running",
                    "stop_requested": False,
                    "completed_shots": 0,
                    "captured_photos": 0,
                }
                with caplog.at_level(logging.ERROR, logger=server.logger.name):
                    asyncio.run(
                        server._run_auto_scan_loop(
                            session_id=sid,
                            elevation_angles=[20.0],
                            shots_per_ring=4,
                            settle_ms=0,
                            upload_timeout_s=1.0,
                            auto_reconstruct=False,
                            recon_detail="full",
                            dry_run=True,
                        )
                    )
                st = hub.auto_scans[sid]
                assert st["status"] == "failed"
                assert "ReadTimeout" in (st.get("error") or "")
                assert "ReadTimeout" in (st.get("message") or "")
                assert not (st.get("message") or "").rstrip().endswith(":")
                assert any(
                    rec.levelname == "ERROR" and "ReadTimeout" in rec.getMessage() and rec.exc_info is not None
                    for rec in caplog.records
                )
            finally:
                hub.auto_scans.pop(sid, None)
                shutil.rmtree(sdir, ignore_errors=True)
    finally:
        (
            hub.rig.connected,
            hub.rig.is_simulated,
            hub.rig.elev_mode,
            hub.rig.arm_homed,
            hub.rig._stop_requested,
            hub.rig.turntable_deg,
            hub.rig.arm_deg,
        ) = prev_rig


def test_rig_motion_streams_live_intermediate_poses_during_move() -> None:
    """Verify real ESP32 _wait_until_idle and simulated move() emit live intermediate poses before stopping."""
    import httpx

    async def _run() -> None:
        # 1. Real hardware path: _wait_until_idle forwards intermediate GET /status poses while busy=True
        rig = RigController()
        rig.connected = True
        rig.is_simulated = False
        rig.url = "http://orbitscan-rig.local"
        rig.saved_url = rig.url
        rig.turntable_deg = 0.0
        rig.arm_deg = 20.0
        rig.busy = True

        emitted: list[tuple[float, float, bool]] = []

        async def _capture(st: dict) -> None:
            emitted.append((float(st["turntable_deg"]), float(st["arm_deg"]), bool(st["busy"])))

        rig.add_status_listener(_capture)

        steps = [
            {"online": True, "busy": True, "turntable_deg": 18.0, "arm_deg": 28.0},
            {"online": True, "busy": True, "turntable_deg": 45.0, "arm_deg": 38.0},
            {"online": True, "busy": True, "turntable_deg": 72.0, "arm_deg": 46.0},
            {"online": True, "busy": False, "turntable_deg": 90.0, "arm_deg": 50.0},
        ]
        idx = 0

        class _StreamingRigClient:
            async def get(self, url: str, headers: Any = None, timeout: float = 5.0) -> httpx.Response:
                nonlocal idx
                payload = steps[min(idx, len(steps) - 1)]
                idx += 1
                return httpx.Response(200, json=payload, request=httpx.Request("GET", url))

        await rig._wait_until_idle(_StreamingRigClient(), timeout_s=5.0)  # type: ignore[arg-type]
        assert rig.busy is False
        assert rig.turntable_deg == 90.0
        assert rig.arm_deg == 50.0
        busy_mid_poses = [p for p in emitted if p[2] is True and 0.0 < p[0] < 90.0]
        assert len(busy_mid_poses) >= 2, f"expected live mid-motion emissions, got {emitted}"
        assert emitted[-1] == (90.0, 50.0, False)

        # 2. Simulated path: move() emits intermediate busy poses and final idle pose
        sim = RigController()
        await sim.connect("mock://simulator")
        sim_emitted: list[tuple[float, float, bool]] = []

        async def _capture_sim(st: dict) -> None:
            sim_emitted.append((float(st["turntable_deg"]), float(st["arm_deg"]), bool(st["busy"])))

        sim.add_status_listener(_capture_sim)
        await sim.move(turntable_deg=90.0, arm_deg=45.0)
        sim_mid = [p for p in sim_emitted if p[2] is True and 0.0 < p[0] < 90.0]
        assert len(sim_mid) >= 2, f"expected simulated mid-motion emissions, got {sim_emitted}"
        assert sim_emitted[-1] == (90.0, 45.0, False)

    asyncio.run(_run())


def test_rig_status_dict_monotonic_seq() -> None:
    """status_dict() emits a stable epoch + strictly increasing seq; one _emit_status_update shares one seq."""

    async def _run() -> None:
        rig = RigController()
        s1 = rig.status_dict()
        s2 = rig.status_dict()
        assert isinstance(s1["status_epoch"], str) and s1["status_epoch"]
        assert s1["status_epoch"] == s2["status_epoch"]
        assert s2["status_seq"] == s1["status_seq"] + 1

        seen_a: list[tuple[str, int]] = []
        seen_b: list[tuple[str, int]] = []

        async def _listener_a(st: dict) -> None:
            seen_a.append((st["status_epoch"], st["status_seq"]))

        async def _listener_b(st: dict) -> None:
            seen_b.append((st["status_epoch"], st["status_seq"]))

        rig.add_status_listener(_listener_a)
        rig.add_status_listener(_listener_b)
        await rig._emit_status_update()
        await rig._emit_status_update()

        assert len(seen_a) == 2
        assert seen_a == seen_b
        assert seen_a[0][0] == s1["status_epoch"]
        assert seen_a[0][1] == s2["status_seq"] + 1
        assert seen_a[1][1] == seen_a[0][1] + 1

    asyncio.run(_run())
