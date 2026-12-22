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
    # 1. Handheld CoreMotion camera_azimuth_deg + tilt_elevation_deg (first shot anchors 0°)
    frames_handheld = [
        {"motion_meta": {"camera_azimuth_deg": 100.0, "tilt_elevation_deg": 22.0}},
        {"motion_meta": {"camera_azimuth_deg": 40.0, "tilt_elevation_deg": 39.0}},
        {"motion_meta": {"yaw_deg": -20.0, "pitch_deg": -56.0}},
    ]
    cov_hh = compute_coverage_radar(frames_handheld, bins=12)
    assert cov_hh["pose_source"] == "phone_sensor"
    assert cov_hh["rings"]["low_el"][0] == 1  # (100 - 100) % 360 = 0°
    assert cov_hh["rings"]["mid_el"][2] == 1  # (100 - 40) % 360 = 60°
    assert cov_hh["rings"]["high_el"][4] == 1  # (100 - (-20)) % 360 = 120°
    assert cov_hh["last_sector"] == {
        "ring": "high_el",
        "bin": 4,
        "azimuth_deg": 120.0,
        "elevation_deg": 56.0,
        "source": "phone_sensor",
    }
    assert cov_hh["mean_markers_locked"] is None
    assert cov_hh["mean_distance_mm"] is None
    assert "ArUco" not in cov_hh["guidance"]
    assert "cyan" in cov_hh["guidance"]

    # 2. Idle rig parked at 0° does NOT override handheld walking yaw
    frames_idle_rig = [
        {"rig_pose": {"turntable_deg": 0.0, "arm_deg": 20.0, "from_autoscan": False}, "motion_meta": {"camera_azimuth_deg": 10.0, "tilt_elevation_deg": 20.0}},
        {"rig_pose": {"turntable_deg": 0.0, "arm_deg": 20.0, "from_autoscan": False}, "motion_meta": {"camera_azimuth_deg": 280.0, "tilt_elevation_deg": 20.0}},
    ]
    cov_idle = compute_coverage_radar(frames_idle_rig, bins=12)
    assert cov_idle["pose_source"] == "phone_sensor"
    assert cov_idle["rings"]["low_el"][0] == 1
    assert cov_idle["rings"]["low_el"][3] == 1  # (10 - 280) % 360 = 90°

    # 3. Motorized rig_pose uses turntable_deg + prefers REAL phone tilt over arm_deg
    frames_rig = [
        {
            "rig_pose": {"turntable_deg": 180.0, "arm_deg": 20.0, "from_autoscan": True},
            "motion_meta": {"tilt_elevation_deg": 55.0},
        },
        {
            "rig_pose": {"turntable_deg": 210.0, "arm_deg": 38.0, "from_autoscan": True},
        },
    ]
    cov_rig = compute_coverage_radar(frames_rig, bins=12)
    assert cov_rig["pose_source"] == "rig_sensor"
    assert cov_rig["rings"]["high_el"][6] == 1  # real phone tilt 55° beats arm_deg 20°
    assert cov_rig["rings"]["mid_el"][7] == 1   # falls back to arm_deg 38° when no phone tilt

    # 4. ArUco pose always takes highest priority over rig_pose & motion_meta
    frames_aruco = [
        {
            "analysis": {"pose": {"pose_valid": True, "azimuth_deg": 300.0, "elevation_deg": 18.0, "distance_mm": 320.0, "detected_markers": 12}},
            "rig_pose": {"turntable_deg": 0.0, "arm_deg": 60.0, "from_autoscan": True},
            "motion_meta": {"camera_azimuth_deg": 10.0, "tilt_elevation_deg": 60.0},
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

        html = (Path(__file__).resolve().parent.parent / "frontend" / "index.html").read_text(encoding="utf-8")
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
