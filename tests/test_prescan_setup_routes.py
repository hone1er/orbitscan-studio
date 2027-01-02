# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive tests for AI-Assisted Pre-Scan Mesh Setup routes, continuous zoom, and Auto-Scan handoff."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient
from PIL import Image
import pytest

import backend.auth_matrix as auth_matrix
import backend.notifier as notifier
import backend.prescan_setup_routes as prescan_routes
import backend.server as server


def _make_jpeg_bytes(
    *,
    width: int = 160,
    height: int = 120,
    bg_rgb: tuple[int, int, int] = (230, 230, 230),
    fg_rgb: tuple[int, int, int] = (40, 60, 90),
    fg_box: Optional[tuple[int, int, int, int]] = None,
) -> bytes:
    img = Image.new("RGB", (width, height), bg_rgb)
    if fg_box is not None:
        x0, y0, x1, y1 = fg_box
        for x in range(max(0, x0), min(width, x1)):
            for y in range(max(0, y0), min(height, y1)):
                img.putpixel((x, y), fg_rgb)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class _FakeUploadFile:
    def __init__(self, filename: str, data: bytes) -> None:
        self.filename = filename
        self._buf = io.BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)


class _FakeRig:
    def __init__(self) -> None:
        self.connected = True
        self.arm_homed = True
        self.arm_deg = 20.0
        self.turntable_deg = 0.0
        self.led_mask = 0
        self.busy = False
        self._stop_requested = False
        self.elev_mode = "stepper"
        self.is_simulated = True
        self.sweep_supported = False
        self.led_sequence_supported = False
        self.moves: List[Dict[str, Any]] = []

    async def move(
        self,
        *,
        turntable_deg: Optional[float] = None,
        arm_deg: Optional[float] = None,
        **_: Any,
    ) -> Dict[str, Any]:
        if self._stop_requested:
            raise RuntimeError("estop")
        if turntable_deg is not None:
            self.turntable_deg = float(turntable_deg)
        if arm_deg is not None:
            self.arm_deg = float(arm_deg)
        self.moves.append({"turntable_deg": turntable_deg, "arm_deg": arm_deg})
        return self.status_dict()

    async def home(self) -> Dict[str, Any]:
        self.arm_homed = True
        self.arm_deg = 15.0
        return self.status_dict()

    async def set_leds(self, mask: int = 0) -> Dict[str, Any]:
        self.led_mask = int(mask)
        return self.status_dict()

    async def stop(self) -> Dict[str, Any]:
        self._stop_requested = True
        return self.status_dict()

    async def stop_monitor(self) -> None:
        return None

    async def disconnect(self) -> None:
        self.connected = False

    def status_dict(self) -> Dict[str, Any]:
        return {
            "connected": self.connected,
            "arm_homed": self.arm_homed,
            "arm_deg": self.arm_deg,
            "turntable_deg": self.turntable_deg,
            "led_mask": self.led_mask,
            "busy": self.busy,
            "is_simulated": self.is_simulated,
        }


def _wait_until(pred: Any, *, timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for background task condition")


def _setup_isolated_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, _FakeRig, List[Dict[str, Any]]]:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.setattr(notifier, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    fake_rig = _FakeRig()
    monkeypatch.setattr(server.hub, "rig", fake_rig)
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()
    server.hub.prescan_probe_waiters.clear()
    server.hub.prescan_setup_tasks.clear()
    server.hub.upload_waiters.clear()
    server.hub.shutter_waiters.clear()
    server.hub.clients.clear()
    server.hub.calibration_state = {"active": False, "phase": "idle"}

    ws_events: List[Dict[str, Any]] = []
    return scans_dir, fake_rig, ws_events


def _install_auto_probe_upload_broadcast(
    monkeypatch: pytest.MonkeyPatch,
    ws_events: List[Dict[str, Any]],
    *,
    jpeg_factory: Any = None,
    also_handle_scan_shots: bool = False,
) -> None:
    """Intercept `hub.broadcast` to record WS commands and auto-deliver simulated phone uploads."""
    default_jpg = _make_jpeg_bytes(fg_box=(40, 30, 120, 90))

    async def _fake_broadcast(session_id: str, msg: Dict[str, Any], roles: Any = None) -> None:
        ws_events.append({"session_id": session_id, "roles": set(roles) if roles else None, "msg": dict(msg)})
        if msg.get("type") in ("fire_shutter", "capture_photo") and msg.get("pair_id"):
            pair_id = str(msg["pair_id"])
            if (session_id, pair_id) in server.hub.prescan_probe_waiters:
                img_bytes = jpeg_factory(msg) if callable(jpeg_factory) else default_jpg
                fake_file = _FakeUploadFile("probe.jpg", img_bytes)
                asyncio.create_task(
                    prescan_routes.handle_prescan_probe_upload(
                        session_id=session_id,
                        pair_id=pair_id,
                        file=fake_file,
                    )
                )
            elif also_handle_scan_shots and (session_id, pair_id) in server.hub.upload_waiters:
                ev, rec = server.hub.upload_waiters[(session_id, pair_id)]
                rec.append({"id": f"f_{pair_id}", "filename": f"{pair_id}.jpg", "is_focus_stacked": True})
                ev.set()

    monkeypatch.setattr(server.hub, "broadcast", _fake_broadcast)
    monkeypatch.setattr(
        server.hub,
        "connected_devices",
        lambda sid: [{"device_name": "Sim iPhone", "role": "single", "focus_supported": True}],
    )


def test_prescan_routes_auth_matrix_100_percent_coverage() -> None:
    reg_count, missing, orphans = auth_matrix.audit_app_route_coverage(server.app)
    assert reg_count > 50
    assert missing == [], f"Missing from ROUTE_AUTH_MATRIX: {missing}"
    assert orphans == [], f"Orphan ROUTE_AUTH_MATRIX entries: {orphans}"

    expected = [
        ("GET", "/api/sessions/{session_id}/prescan-setup/status"),
        ("POST", "/api/sessions/{session_id}/prescan-setup/probe"),
        ("POST", "/api/sessions/{session_id}/prescan-setup/analyze"),
        ("POST", "/api/sessions/{session_id}/prescan-setup/request-calibration"),
        ("POST", "/api/sessions/{session_id}/prescan-setup/calibration-ack"),
        ("POST", "/api/sessions/{session_id}/prescan-setup/apply"),
        ("POST", "/api/sessions/{session_id}/prescan-setup/cancel"),
        ("POST", "/api/sessions/{session_id}/prescan-setup/reply"),
    ]
    for method, template in expected:
        concrete = template.replace("{session_id}", "scan_demo_123")
        assert auth_matrix.policy_tier_for_request(concrete, method) == auth_matrix.TIER_PAIRED_DEVICE


def test_probe_upload_interception_isolation_and_hardware_interlocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, fake_rig, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Probe Isolation Part"}).json()["id"]

        # 1. Hardware interlocks: disconnected -> 400, unhomed -> 409, estop -> 409
        fake_rig.connected = False
        assert client.post(f"/api/sessions/{sid}/prescan-setup/probe", json={"zoom_factor": 1.25}).status_code == 400
        fake_rig.connected = True

        fake_rig.arm_homed = False
        assert client.post(f"/api/sessions/{sid}/prescan-setup/probe", json={"zoom_factor": 1.25}).status_code == 409
        fake_rig.arm_homed = True

        fake_rig._stop_requested = True
        assert client.post(f"/api/sessions/{sid}/prescan-setup/probe", json={"zoom_factor": 1.25}).status_code == 409
        fake_rig._stop_requested = False

        # 2. Successful probe with keep_optics=False resets optics in finally and NEVER pollutes session["frames"]
        ws_events.clear()
        r_probe = client.post(
            f"/api/sessions/{sid}/prescan-setup/probe",
            json={
                "turntable_deg": 45.0,
                "arm_deg": 25.0,
                "zoom_factor": 1.73,
                "focus_mode": "manual",
                "focus_position": 0.42,
                "torch": True,
                "ev_bias": 0.3,
                "keep_optics": False,
                "settle_ms": 0,
            },
        )
        assert r_probe.status_code == 200, r_probe.text
        body = r_probe.json()
        assert body["ok"] is True
        assert body["probe"]["optics"]["zoom_factor"] == 1.73
        assert body["probe"]["saved_path"].startswith("prescan_probes/")
        assert (scans_dir / sid / body["probe"]["saved_path"]).is_file()

        # Verify session["frames"] is completely untouched
        sess = client.get(f"/api/sessions/{sid}").json()
        assert sess["frames"] == []
        assert len(sess["prescan_setup"]["probes"]) == 1

        # Verify exact 1.73 set_zoom was sent and optics were reset to 1.0/auto/off/0.0 in finally
        zoom_cmds = [e["msg"]["zoom"] for e in ws_events if e["msg"].get("type") == "set_zoom"]
        assert zoom_cmds == [1.73, 1.0]
        torch_cmds = [e["msg"]["enabled"] for e in ws_events if e["msg"].get("type") == "set_torch"]
        assert torch_cmds == [True, False]
        focus_cmds = [e["msg"]["focus_position"] for e in ws_events if e["msg"].get("type") == "set_focus"]
        assert focus_cmds == [0.42, "auto"]

        # 3. Direct upload endpoint interception via HTTP /upload also routes to prescan_probes/ without touching frames
        ev = asyncio.Event()
        received: List[Dict[str, Any]] = []
        server.hub.prescan_probe_waiters[(sid, "prescan_http_01")] = {
            "event": ev,
            "received": received,
            "pose": {"turntable_deg": 0.0, "arm_deg": 20.0},
            "optics": {"zoom_factor": 1.35},
            "purpose": "test",
        }
        try:
            r_up = client.post(
                f"/api/sessions/{sid}/upload",
                data={"pair_id": "prescan_http_01"},
                files={"file": ("probe_http.jpg", _make_jpeg_bytes(), "image/jpeg")},
            )
            assert r_up.status_code == 200, r_up.text
            assert r_up.json()["saved_path"].startswith("prescan_probes/")
            assert len(received) == 1
        finally:
            server.hub.prescan_probe_waiters.pop((sid, "prescan_http_01"), None)

        assert client.get(f"/api/sessions/{sid}").json()["frames"] == []


def test_continuous_zoom_preserved_verbatim_probe_to_apply_to_autoscan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alex's requirement: non-stop continuous zoom like 1.73 is preserved verbatim through /probe -> /apply -> set_zoom -> Auto-Scan."""
    _, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events, also_handle_scan_shots=True)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Continuous Zoom Part"}).json()["id"]

        # 1. /probe at 1.73
        r_p = client.post(
            f"/api/sessions/{sid}/prescan-setup/probe",
            json={"zoom_factor": 1.73, "settle_ms": 0},
        )
        assert r_p.status_code == 200
        assert r_p.json()["probe"]["optics"]["zoom_factor"] == 1.73

        # 2. /apply locks 1.73 + manual focus 0.44 + ev_bias 0.25 + torch True
        r_apply = client.post(
            f"/api/sessions/{sid}/prescan-setup/apply",
            json={
                "zoom_factor": 1.73,
                "focus_mode": "manual",
                "focus_position": 0.44,
                "focus_bracket_count": 3,
                "focus_bracket_positions": [0.34, 0.44, 0.54],
                "torch": True,
                "auto_torch": False,
                "ev_bias": 0.25,
                "capture_profile": "close_2x_telephoto",
                "notes": "Fine framing for small connector",
            },
        )
        assert r_apply.status_code == 200, r_apply.text
        plan = r_apply.json()["applied_plan"]
        assert plan["zoom_factor"] == 1.73
        assert plan["focus_mode"] == "manual"
        assert plan["focus_position"] == 0.44
        assert plan["focus_bracket_count"] == 3
        assert plan["focus_bracket_positions"] == [0.34, 0.44, 0.54]
        assert plan["torch"] is True
        assert plan["ev_bias"] == 0.25

        # 3. Launch Auto-Scan and wait for completion — verify exact 1.73 set_zoom, manual focus (NO 'platter'), and finally reset!
        ws_events.clear()
        r_start = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "elevation_angles": [25.0],
                "shots_per_ring": 6,
                "settle_ms": 0,
                "auto_reconstruct": False,
                "dry_run": False,
            },
        )
        assert r_start.status_code == 200, r_start.text
        assert r_start.json()["zoom_factor"] == 1.73
        assert r_start.json()["auto_focus_platter"] is False

        # Wait for the 6-shot Auto-Scan task to complete on TestClient's loop
        _wait_until(
            lambda: (
                server.hub.auto_scan_tasks.get(sid) is None
                or server.hub.auto_scan_tasks[sid].done()
            ),
            timeout_s=8.0,
        )

        zoom_msgs = [e["msg"]["zoom"] for e in ws_events if e["msg"].get("type") == "set_zoom"]
        assert 1.73 in zoom_msgs, f"Expected exact 1.73 in set_zoom WS commands, got {zoom_msgs}"
        assert zoom_msgs[-1] == 1.0, f"Expected zoom reset to 1.0 in finally, got {zoom_msgs}"

        profile_msgs = [e["msg"] for e in ws_events if e["msg"].get("type") == "set_capture_profile"]
        assert profile_msgs and profile_msgs[0]["zoom_factor"] == 1.73

        shot_msgs = [e["msg"] for e in ws_events if e["msg"].get("type") == "capture_photo"]
        assert len(shot_msgs) == 6
        assert all(m.get("zoom_factor") == 1.73 for m in shot_msgs)

        focus_msgs = [e["msg"]["focus_position"] for e in ws_events if e["msg"].get("type") == "set_focus"]
        assert 0.44 in focus_msgs
        assert "platter" not in focus_msgs, f"Manual focus must NOT be overwritten by 'platter': {focus_msgs}"
        assert focus_msgs[-1] == "auto"

        ev_msgs = [e["msg"]["ev_bias"] for e in ws_events if e["msg"].get("type") == "set_exposure_bias"]
        assert 0.25 in ev_msgs and ev_msgs[-1] == 0.0

        torch_msgs = [e["msg"]["enabled"] for e in ws_events if e["msg"].get("type") == "set_torch"]
        assert True in torch_msgs and torch_msgs[-1] is False


def test_prescan_strict_400_validation_and_analyze_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Validation Part"}).json()["id"]

        # Status endpoint works on fresh session
        r_st = client.get(f"/api/sessions/{sid}/prescan-setup/status")
        assert r_st.status_code == 200
        assert r_st.json()["status"] == "idle"

        # Invalid /apply payloads -> 400
        bad_apply = [
            {"zoom_factor": 0.2},
            {"zoom_factor": 9.5},
            {"zoom_factor": "2.0"},
            {"zoom_factor": True},
            {"focus_mode": "manual"},  # missing numeric focus_position
            {"focus_mode": "manual", "focus_position": "auto"},
            {"focus_mode": "invalid"},
            {"focus_bracket_count": 0},
            {"focus_bracket_count": 6},
            {"focus_bracket_count": True},
            {"focus_bracket_count": 3, "focus_bracket_positions": [0.5]},
            {"torch": "yes"},
            {"auto_torch": 1},
            {"ev_bias": 3.5},
            {"capture_profile": "bogus_profile"},
            {"calibration_overridden": "true"},
            {"start_queued_scan": 1},
            {"notes": 123},
        ]
        for bad in bad_apply:
            r = client.post(f"/api/sessions/{sid}/prescan-setup/apply", json=bad)
            assert r.status_code == 400, f"Expected 400 for {bad}, got {r.status_code}: {r.text}"

        # Invalid /calibration-ack actions -> 400
        assert client.post(f"/api/sessions/{sid}/prescan-setup/calibration-ack", json={"action": "bogus"}).status_code == 400
        assert client.post(f"/api/sessions/{sid}/prescan-setup/calibration-ack", json={"action": "override_skip", "user_note": 42}).status_code == 400

        # Invalid /request-calibration -> 400
        assert client.post(f"/api/sessions/{sid}/prescan-setup/request-calibration", json={"reason": "   "}).status_code == 400
        assert client.post(f"/api/sessions/{sid}/prescan-setup/request-calibration", json={"allow_override": "yes"}).status_code == 400

        # /analyze stores recommended_plan
        r_an = client.post(f"/api/sessions/{sid}/prescan-setup/analyze", json={})
        assert r_an.status_code == 200
        assert 0.5 <= r_an.json()["recommended_plan"]["zoom_factor"] <= 8.0

        # /cancel resets optics and transitions status to cancelled
        ws_events.clear()
        r_can = client.post(f"/api/sessions/{sid}/prescan-setup/cancel")
        assert r_can.status_code == 200
        assert r_can.json()["status"] == "cancelled"
        assert any(e["msg"] == {"type": "set_zoom", "zoom": 1.0} for e in ws_events)
        assert any(e["msg"] == {"type": "set_torch", "enabled": False} for e in ws_events)
        assert any(e["msg"] == {"type": "set_focus", "focus_position": "auto"} for e in ws_events)
        assert any(e["msg"] == {"type": "set_exposure_bias", "ev_bias": 0.0} for e in ws_events)


def test_request_calibration_planned_optics_and_include_cv_metrics_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify agent-provided `planned_optics` persists through calibration/override and `include_cv_metrics=False` skips CV."""
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _install_auto_probe_upload_broadcast(
        monkeypatch,
        ws_events,
        jpeg_factory=lambda _msg: _make_jpeg_bytes(width=160, height=120, fg_box=(56, 42, 104, 78)),
    )
    monkeypatch.setattr(notifier, "notify_event", lambda *a, **kw: asyncio.sleep(0, result={"ok": True}))

    launched_scans: List[Dict[str, Any]] = []

    async def _fake_start_auto_scan(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        launched_scans.append({"session_id": session_id, "payload": dict(payload)})
        return {"status": "running", "session_id": session_id}

    monkeypatch.setitem(prescan_routes._CTX, "start_auto_scan", _fake_start_auto_scan)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Small Bracket", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]

        # 1. Probe with include_cv_metrics=False skips analyze_prescan_probe and exposes repo-relative image_path
        r_probe = client.post(
            f"/api/sessions/{sid}/prescan-setup/probe",
            json={"zoom_factor": 1.88, "include_cv_metrics": False, "settle_ms": 0},
        )
        assert r_probe.status_code == 200, r_probe.text
        probe = r_probe.json()["probe"]
        assert probe["image_path"].startswith(f"scans/{sid}/prescan_probes/")
        assert probe["analysis"]["cv_metrics_skipped"] is True

        # 2. request-calibration persists agent-chosen planned_optics strictly (and rejects invalid planned_optics)
        assert client.post(
            f"/api/sessions/{sid}/prescan-setup/request-calibration",
            json={"reason": "Bad plan", "planned_optics": {"zoom_factor": 99.0}},
        ).status_code == 400
        r_req = client.post(
            f"/api/sessions/{sid}/prescan-setup/request-calibration",
            json={
                "reason": "1.88× hides ArUco markers.",
                "allow_override": True,
                "planned_optics": {
                    "zoom_factor": 1.88,
                    "focus_mode": "manual",
                    "focus_position": 0.49,
                    "torch": False,
                    "auto_torch": True,
                    "ev_bias": 0.1,
                },
            },
        )
        assert r_req.status_code == 200, r_req.text
        st = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        assert st["status"] == "awaiting_part_removal"
        assert st["prescan_setup"]["recommended_plan"]["zoom_factor"] == 1.88

        # 3. part_removed -> part_replaced preserves agent planned_optics
        r_rem = client.post(
            f"/api/sessions/{sid}/prescan-setup/calibration-ack",
            json={"action": "part_removed", "settle_ms": 0},
        )
        assert r_rem.status_code == 200
        assert r_rem.json()["prescan_setup"]["status"] == "awaiting_part_replace"
        r_rep = client.post(f"/api/sessions/{sid}/prescan-setup/calibration-ack", json={"action": "part_replaced"})
        assert r_rep.status_code == 200
        assert r_rep.json()["applied_plan"]["zoom_factor"] == 1.88
        assert r_rep.json()["applied_plan"]["focus_position"] == 0.49
        assert (scans_dir / sid / probe["saved_path"]).is_file()


def test_real_prescan_optics_helper_endpoint_via_agent_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Confirm real `backend.prescan_optics` still works strictly as an optional helper tool via `/analyze`."""
    optics_mod = prescan_routes._load_prescan_optics()
    assert optics_mod.__name__ == "backend.prescan_optics"

    _setup_isolated_server(tmp_path, monkeypatch)
    ws_events: List[Dict[str, Any]] = []
    small_part_jpg = _make_jpeg_bytes(width=320, height=240, bg_rgb=(220, 220, 220), fg_box=(126, 94, 194, 146), fg_rgb=(45, 50, 58))
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events, jpeg_factory=lambda _m: small_part_jpg)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Real CV Helper Part"}).json()["id"]
        r_probe = client.post(
            f"/api/sessions/{sid}/prescan-setup/probe",
            json={"turntable_deg": 0.0, "arm_deg": 20.0, "zoom_factor": 1.0, "settle_ms": 0},
        )
        assert r_probe.status_code == 200, r_probe.text
        an = r_probe.json()["probe"]["analysis"]
        assert an["object_found"] is True
        assert "roi_sharpness" in an and "edge_margins" in an

        pid = r_probe.json()["probe"]["id"]
        r_an = client.post(
            f"/api/sessions/{sid}/prescan-setup/analyze",
            json={"probe_ids": [pid], "camera_capabilities": {"min_zoom": 0.5, "max_zoom": 5.0}},
        )
        assert r_an.status_code == 200, r_an.text
        plan_an = r_an.json()["recommended_plan"]
        assert plan_an["zoom_factor"] > 1.25
        assert plan_an["needs_part_removal_calibration"] is True


def test_probe_records_camera_meta_and_flags_zoom_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When camera_meta reports 1.0x wide after requesting 0.86x, probe emits zoom_mismatch_warning."""
    _setup_isolated_server(tmp_path, monkeypatch)
    ws_events: List[Dict[str, Any]] = []
    default_jpg = _make_jpeg_bytes(fg_box=(40, 30, 120, 90))

    async def _fake_broadcast(session_id: str, msg: Dict[str, Any], roles: Any = None) -> None:
        ws_events.append({"session_id": session_id, "msg": dict(msg)})
        if msg.get("type") == "fire_shutter" and msg.get("pair_id"):
            pair_id = str(msg["pair_id"])
            if (session_id, pair_id) in server.hub.prescan_probe_waiters:
                asyncio.create_task(
                    prescan_routes.handle_prescan_probe_upload(
                        session_id=session_id,
                        pair_id=pair_id,
                        file=_FakeUploadFile("probe.jpg", default_jpg),
                        camera_meta='{"zoom_factor": 1.0, "lens": "wide", "focus_lens_position": 0.55}',
                    )
                )

    monkeypatch.setattr(server.hub, "broadcast", _fake_broadcast)
    monkeypatch.setattr(
        server.hub,
        "connected_devices",
        lambda _sid: [{"device_name": "Sim iPhone", "role": "single", "zoom_factor": 1.0}],
    )

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Zoom Mismatch Part"}).json()["id"]
        r = client.post(
            f"/api/sessions/{sid}/prescan-setup/probe",
            json={"zoom_factor": 0.86, "settle_ms": 0},
        )
        assert r.status_code == 200, r.text
        probe = r.json()["probe"]
        assert probe["optics"]["actual_camera_zoom"] == 1.0
        assert probe["optics"]["actual_lens"] == "wide"
        assert probe["optics"]["zoom_mismatch"] is True
        assert "0.50 ultra-wide stop" in probe["zoom_mismatch_warning"]


def test_prescan_chat_events_thumbnails_camera_optics_ws_locked_apply_and_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end route checks: preview file allowlist, camera_optics_updated WS, locked optics push, chat_events, and /reply."""
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events, also_handle_scan_shots=True)
    monkeypatch.setattr(notifier, "notify_event", lambda *a, **kw: asyncio.sleep(0, result={"ok": True}))

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Derbi Cowl Live Test"}).json()["id"]

        # 1. Probe emits running -> ok mcp_call with thumbnail_url + camera_optics_updated to studio
        ws_events.clear()
        r_p = client.post(
            f"/api/sessions/{sid}/prescan-setup/probe",
            json={"zoom_factor": 0.65, "settle_ms": 0},
        )
        assert r_p.status_code == 200, r_p.text
        probe = r_p.json()["probe"]
        assert probe["preview_path"].startswith("prescan_probes/")
        assert probe["thumbnail_url"] == f"/api/sessions/{sid}/files/{probe['preview_path']}"

        # Studio WS receives camera_optics_updated for probe (0.65) and reset (1.0)
        optics_evts = [e["msg"] for e in ws_events if e["msg"].get("type") == "camera_optics_updated"]
        assert any(m.get("zoom_factor") == 0.65 and m.get("source") == "ai_prescan_probe" for m in optics_evts)
        assert optics_evts[-1]["zoom_factor"] == 1.0 and optics_evts[-1]["source"] == "ai_prescan_reset"

        # Preview image endpoint serves JPEG bytes and blocks .json / traversal
        r_img = client.get(probe["thumbnail_url"])
        assert r_img.status_code == 200
        assert r_img.headers["content-type"].startswith("image/jpeg")
        meta_rel = probe["meta_path"]
        assert client.get(f"/api/sessions/{sid}/files/{meta_rel}").status_code == 404
        assert client.get(f"/api/sessions/{sid}/files/prescan_probes/../../session.json").status_code in (400, 404)

        # /reply rejects inactive session with 409 and invalid body with 400
        assert client.post(f"/api/sessions/{sid}/prescan-setup/reply", json={"message": "hi"}).status_code == 409
        assert client.post(f"/api/sessions/{sid}/prescan-setup/reply", json={"message": "   "}).status_code == 400

        # 2. analyze + request-calibration populate chat_events with inline actions
        assert client.post(f"/api/sessions/{sid}/prescan-setup/analyze", json={}).status_code == 200
        r_cal = client.post(
            f"/api/sessions/{sid}/prescan-setup/request-calibration",
            json={"reason": "Test cal request", "allow_override": True},
        )
        assert r_cal.status_code == 200
        evs = r_cal.json()["prescan_setup"]["chat_events"]
        assert any(e["type"] == "mcp_call" and e["tool"] == "probe_prescan_view" and e["thumbnail_url"] == probe["thumbnail_url"] for e in evs)
        assert any(e["type"] == "mcp_call" and e["tool"] == "run_prescan_optics_analysis" for e in evs)
        cal_msg = next(e for e in evs if e["type"] == "assistant" and e.get("actions"))
        assert {a["id"] for a in cal_msg["actions"]} == {"prescan_part_removed", "prescan_override_skip", "prescan_cancel"}

        # 3. /reply queued mode persists user_messages.md & pending_user_messages + client_message_id dedup
        r_rep = client.post(
            f"/api/sessions/{sid}/prescan-setup/reply",
            json={"message": "Watch the upper nose edge", "client_message_id": "cid_test_1"},
        )
        assert r_rep.status_code == 200, r_rep.text
        assert r_rep.json()["delivery_mode"] == "queued_next_round"
        um_path = scans_dir / sid / "prescan_probes" / "user_messages.md"
        assert um_path.is_file() and "Watch the upper nose edge" in um_path.read_text(encoding="utf-8")
        st_rep = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        assert len(st_rep["pending_user_messages"]) == 1
        assert sum(1 for e in st_rep["prescan_setup"]["chat_events"] if e.get("id") == "cid_test_1") == 1

        # 4. /reply T3 live thread mode invokes `t3 thread send`
        sess_file = scans_dir / sid / "session.json"
        sd = json.loads(sess_file.read_text(encoding="utf-8"))
        sd["prescan_setup"]["agent_thread_id"] = "thr_live_99"
        sess_file.write_text(json.dumps(sd), encoding="utf-8")
        sent_cmds: List[List[str]] = []

        class _FakeProc:
            returncode = 0
            stdout = "{}"
            stderr = ""

        monkeypatch.setattr("backend.cad_agent.providers._find_t3_bin", lambda: "/usr/local/bin/t3")
        monkeypatch.setattr(prescan_routes, "_run_cmd", lambda cmd, **_kw: (sent_cmds.append(list(cmd)) or _FakeProc()))
        r_t3 = client.post(
            f"/api/sessions/{sid}/prescan-setup/reply",
            json={"message": "Try 0.50x ultra-wide", "client_message_id": "cid_t3_1"},
        )
        assert r_t3.status_code == 200, r_t3.text
        assert r_t3.json()["delivery_mode"] == "live_thread"
        assert sent_cmds and sent_cmds[0][1:5] == ["thread", "send", "--", "thr_live_99"]

        # 5. /apply with NO queued scan STILL pushes locked optics immediately to phone & studio UI!
        ws_events.clear()
        r_apply = client.post(
            f"/api/sessions/{sid}/prescan-setup/apply",
            json={
                "zoom_factor": 0.5,
                "focus_mode": "auto",
                "torch": False,
                "auto_torch": False,
                "start_queued_scan": False,
                "notes": "Native ultra-wide",
            },
        )
        assert r_apply.status_code == 200, r_apply.text
        assert any(e["msg"] == {"type": "set_zoom", "zoom": 0.5} for e in ws_events)
        assert any(
            e["msg"].get("type") == "camera_optics_updated"
            and e["msg"].get("zoom_factor") == 0.5
            and e["msg"].get("source") == "ai_prescan_locked"
            for e in ws_events
        )
        apply_evs = r_apply.json()["prescan_setup"]["chat_events"]
        assert any(e["type"] == "mcp_call" and e["tool"] == "apply_prescan_optics" for e in apply_evs)

        # 6. Auto-Scan honors AI focus_mode='auto' (auto_focus_platter=False) & auto_torch=False
        ws_events.clear()
        r_scan = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "elevation_angles": [25.0],
                "shots_per_ring": 4,
                "settle_ms": 0,
                "auto_reconstruct": False,
                "auto_focus_platter": True,
                "auto_torch": True,
                "dry_run": False,
            },
        )
        assert r_scan.status_code == 200, r_scan.text
        _wait_until(
            lambda: (
                server.hub.auto_scan_tasks.get(sid) is None
                or server.hub.auto_scan_tasks[sid].done()
            ),
            timeout_s=8.0,
        )
        focus_msgs = [e["msg"]["focus_position"] for e in ws_events if e["msg"].get("type") == "set_focus"]
        assert "platter" not in focus_msgs, f"AI focus_mode=auto must NOT trigger platter focus lock: {focus_msgs}"
        assert "auto" in focus_msgs
        torch_msgs = [e["msg"]["enabled"] for e in ws_events if e["msg"].get("type") == "set_torch"]
        assert True not in torch_msgs, f"AI auto_torch=False must NOT turn torch ON on low ring: {torch_msgs}"

        # 7. /cancel emits warning assistant message in chat_events
        r_can = client.post(f"/api/sessions/{sid}/prescan-setup/cancel")
        assert r_can.status_code == 200
        assert any(
            e["type"] == "assistant" and "cancelled" in str(e.get("text") or "").lower()
            for e in r_can.json()["prescan_setup"]["chat_events"]
        )
