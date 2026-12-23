# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive tests for Auto Turntable · Manual Arm multi-ring scan workflow."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

import backend.server as server


def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    if hasattr(server, "_session_cache"):
        server._session_cache.clear()
    server.hub.auto_scans.clear()
    server.hub.auto_scan_tasks.clear()
    server.hub.active_jobs.clear()
    server.hub.clients.clear()
    server.hub.upload_waiters.clear()


def _seed_usable_frames(session_id: str, count: int) -> None:
    data = server._load_session(session_id)
    frames = list(data.get("frames") or [])
    for idx in range(count):
        frames.append(
            {
                "filename": f"manual_r1_{idx:03d}.jpg",
                "camera_role": "single",
                "pair_id": f"auto_r1_{idx:03d}",
                "analysis": {"verdict": "pass", "sharpness": 250.0},
            }
        )
    data["frames"] = frames
    server._save_session(session_id, data)


def _setup_unhomed_xl_rig(
    monkeypatch: pytest.MonkeyPatch, start_turntable_deg: float = 0.0
) -> Tuple[List[Tuple[Optional[float], Optional[float]]], List[str]]:
    """Configure hub.rig as a connected simulated planetary stepper rig with arm_homed=False."""
    rig = server.hub.rig
    monkeypatch.setattr(rig, "connected", True)
    monkeypatch.setattr(rig, "url", "mock://simulator")
    monkeypatch.setattr(rig, "is_simulated", True)
    monkeypatch.setattr(rig, "elev_mode", "stepper")
    monkeypatch.setattr(rig, "rig_profile", "xl_450")
    monkeypatch.setattr(rig, "elevation_gear_ratio", 20.0)
    monkeypatch.setattr(rig, "arm_homed", False)
    monkeypatch.setattr(rig, "arm_deg", 25.0)
    monkeypatch.setattr(rig, "turntable_deg", float(start_turntable_deg))
    monkeypatch.setattr(rig, "busy", False)
    monkeypatch.setattr(rig, "_stop_requested", False)

    moves: List[Tuple[Optional[float], Optional[float]]] = []
    home_calls: List[str] = []

    async def _spy_move(turntable_deg: Optional[float] = None, arm_deg: Optional[float] = None) -> Dict[str, Any]:
        if arm_deg is not None and rig.elev_mode == "stepper" and not rig.arm_homed:
            raise server.RigNotHomedError("Elevation stepper is not homed!")
        moves.append((turntable_deg, arm_deg))
        if turntable_deg is not None:
            rig.turntable_deg = float(turntable_deg)
        if arm_deg is not None:
            rig.arm_deg = float(arm_deg)
        return rig.status_dict()

    async def _spy_home() -> Dict[str, Any]:
        home_calls.append("home")
        rig.turntable_deg = 0.0
        rig.arm_deg = 20.0
        rig.arm_homed = True
        return rig.status_dict()

    monkeypatch.setattr(rig, "move", _spy_move)
    monkeypatch.setattr(rig, "home", _spy_home)
    return moves, home_calls


def _wait_for_status(client: TestClient, sid: str, target_statuses: Tuple[str, ...], timeout_s: float = 5.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        st = server.hub.auto_scans.get(sid) or {}
        last = dict(st)
        if st.get("status") in target_statuses:
            task = server.hub.auto_scan_tasks.get(sid)
            if task is None or task.done():
                return last
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for status in {target_statuses}; last={last}")


def test_manual_arm_start_on_unhomed_stepper_and_multi_ring_stepping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    moves, home_calls = _setup_unhomed_xl_rig(monkeypatch, start_turntable_deg=45.0)

    recon_calls: List[Tuple[str, Dict[str, Any]]] = []

    async def _spy_recon(sid: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        recon_calls.append((sid, dict(payload or {})))
        return {"status": "running"}

    monkeypatch.setattr(server, "start_reconstruction", _spy_recon)

    broadcasts: List[Dict[str, Any]] = []
    orig_broadcast = server.hub.broadcast

    async def _capture_broadcast(sid: str, msg: Dict[str, Any], roles: Any = None) -> None:
        if msg.get("type") == "autoscan_update":
            broadcasts.append(dict(msg["auto_scan"]))
        await orig_broadcast(sid, msg, roles=roles)

    monkeypatch.setattr(server.hub, "broadcast", _capture_broadcast)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Manual Arm Bracket"}).json()["id"]

        # Ring 1: start on unhomed planetary stepper from arbitrary turntable angle (45°)
        r1 = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "manual_arm": True,
                "shots_per_ring": 6,
                "settle_ms": 0,
                "dry_run": True,
                "auto_reconstruct": True,
            },
        )
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["manual_arm"] is True
        assert body1["auto_reconstruct"] is True
        assert body1["ring_index"] == 1
        assert body1["total_rings"] is None
        assert body1["shots_per_ring"] == 6
        assert body1["total_shots"] == 6

        paused1 = _wait_for_status(client, sid, ("waiting_for_arm",))
        assert paused1["status"] == "waiting_for_arm"
        assert paused1["manual_arm"] is True
        assert paused1["ring_index"] == 1
        assert paused1["total_rings"] is None
        assert paused1["ring_completed_shots"] == 6
        assert paused1["completed_shots"] == 6
        assert paused1["total_shots"] == 6
        assert paused1["next_suggested_deg"] == 30.0
        assert "Ring 1 Complete — Move Arm" in paused1["message"]
        # Reconstruction MUST NOT trigger early while paused!
        assert recon_calls == []
        # CRITICAL HARDWARE SAFETY: never called home() and never passed arm_deg!
        assert home_calls == []
        assert all(arm is None for _tt, arm in moves)
        assert [tt for tt, _arm in moves] == [45.0, 105.0, 165.0, 225.0, 285.0, 345.0, 405.0]
        assert server.hub.rig.arm_homed is False
        assert server.hub.rig.turntable_deg == 405.0

        # Every autoscan_update broadcast includes the full contract
        assert len(broadcasts) > 0
        for b in broadcasts:
            for key in (
                "manual_arm",
                "auto_reconstruct",
                "ring_index",
                "total_rings",
                "ring_completed_shots",
                "shots_per_ring",
                "completed_shots",
                "captured_photos",
                "total_shots",
                "next_suggested_deg",
                "message",
            ):
                assert key in b, f"Missing {key} in autoscan_update broadcast: {b}"

        # Simulate captured photos from Ring 1 to verify cumulative accounting across Ring 2
        server.hub.auto_scans[sid]["captured_photos"] = 6
        moves.clear()

        # Ring 2 via /next-ring continues forward from 405° without rewinding
        r2 = client.post(f"/api/sessions/{sid}/auto-scan/next-ring", json={})
        assert r2.status_code == 200
        body2 = r2.json()
        assert body2["ring_index"] == 2
        assert body2["ring_completed_shots"] == 0
        assert body2["total_shots"] == 12
        assert body2["captured_photos"] == 6

        paused2 = _wait_for_status(client, sid, ("waiting_for_arm",))
        assert paused2["ring_index"] == 2
        assert paused2["ring_completed_shots"] == 6
        assert paused2["completed_shots"] == 12
        assert paused2["captured_photos"] == 6
        assert paused2["next_suggested_deg"] == 46.0
        assert [tt for tt, _arm in moves] == [405.0, 465.0, 525.0, 585.0, 645.0, 705.0, 765.0]
        assert home_calls == []
        assert all(arm is None for _tt, arm in moves)

        # Ring 3 near 35500° limit steps cleanly in reverse (-step_deg) without exceeding 35500°
        moves.clear()
        server.hub.rig.turntable_deg = 35300.0
        r3 = client.post(f"/api/sessions/{sid}/auto-scan/next-ring", json={})
        assert r3.status_code == 200
        paused3 = _wait_for_status(client, sid, ("waiting_for_arm",))
        assert paused3["ring_index"] == 3
        assert paused3["next_suggested_deg"] == 62.0
        assert server._manual_arm_next_suggested_deg(4, None) is None
        assert [tt for tt, _arm in moves] == [35300.0, 35240.0, 35180.0, 35120.0, 35060.0, 35000.0, 34940.0]
        assert home_calls == []


def test_manual_arm_next_ring_and_finish_state_guards_and_reconstruction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    _moves, home_calls = _setup_unhomed_xl_rig(monkeypatch, start_turntable_deg=0.0)

    recon_calls: List[Tuple[str, Dict[str, Any]]] = []

    async def _spy_recon(sid: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        recon_calls.append((sid, dict(payload or {})))
        return {"status": "running"}

    monkeypatch.setattr(server, "start_reconstruction", _spy_recon)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Finish Guard Test"}).json()["id"]

        # Reject /next-ring and /finish when idle (409)
        assert client.post(f"/api/sessions/{sid}/auto-scan/next-ring", json={}).status_code == 409
        assert client.post(f"/api/sessions/{sid}/auto-scan/finish", json={}).status_code == 409

        # Reject /next-ring and /finish for non-manual-arm session (409)
        server.hub.auto_scans[sid] = {"status": "waiting_for_arm", "manual_arm": False}
        assert client.post(f"/api/sessions/{sid}/auto-scan/next-ring", json={}).status_code == 409
        assert client.post(f"/api/sessions/{sid}/auto-scan/finish", json={}).status_code == 409
        server.hub.auto_scans.pop(sid, None)

        # Start manual-arm ring 1 (dry run, 0 frames -> < 6 usable frames)
        assert client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"manual_arm": True, "shots_per_ring": 6, "settle_ms": 0, "dry_run": True, "auto_reconstruct": True},
        ).status_code == 200
        _wait_for_status(client, sid, ("waiting_for_arm",))

        # Cannot call /start again while paused in waiting_for_arm (409)
        assert client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"manual_arm": True, "shots_per_ring": 6, "settle_ms": 0, "dry_run": True},
        ).status_code == 409

        # Finish with auto_reconstruct=True and < 6 frames: completes cleanly, does NOT launch reconstruction, never homes
        r_fin_few = client.post(f"/api/sessions/{sid}/auto-scan/finish", json={"auto_reconstruct": True})
        assert r_fin_few.status_code == 200
        fin_few = r_fin_few.json()
        assert fin_few["status"] == "completed"
        assert "at least 6" in fin_few["message"].lower()
        assert recon_calls == []
        assert home_calls == []

        # Seed 6 usable frames, run a fresh manual-arm ring, finish with auto_reconstruct=False -> no reconstruct
        _seed_usable_frames(sid, 6)
        assert client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"manual_arm": True, "shots_per_ring": 6, "settle_ms": 0, "dry_run": True, "auto_reconstruct": True},
        ).status_code == 200
        _wait_for_status(client, sid, ("waiting_for_arm",))
        r_fin_no = client.post(f"/api/sessions/{sid}/auto-scan/finish", json={"auto_reconstruct": False})
        assert r_fin_no.status_code == 200
        assert r_fin_no.json()["status"] == "completed"
        assert recon_calls == []
        assert home_calls == []

        # Run again and finish with auto_reconstruct=True (>= 6 usable frames) -> triggers reconstruction, never homes
        assert client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "manual_arm": True,
                "shots_per_ring": 6,
                "settle_ms": 0,
                "dry_run": True,
                "auto_reconstruct": True,
                "detail": "medium",
                "cpu_mode": "eco",
            },
        ).status_code == 200
        _wait_for_status(client, sid, ("waiting_for_arm",))
        r_fin_yes = client.post(f"/api/sessions/{sid}/auto-scan/finish", json={})
        assert r_fin_yes.status_code == 200
        assert r_fin_yes.json()["status"] == "completed"
        assert len(recon_calls) == 1
        assert recon_calls[0][0] == sid
        assert recon_calls[0][1]["detail"] == "medium"
        assert recon_calls[0][1]["cpu_mode"] == "eco"
        assert home_calls == []


def test_manual_arm_stop_and_project_switch_lock_while_waiting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    _setup_unhomed_xl_rig(monkeypatch, start_turntable_deg=0.0)

    with TestClient(server.app) as client:
        sid_a = client.post("/api/projects/new", json={"name": "Part A"}).json()["id"]
        _seed_usable_frames(sid_a, 1)
        sid_b = client.post("/api/sessions", json={"name": "Part B"}).json()["id"]

        assert client.post(
            f"/api/sessions/{sid_a}/auto-scan/start",
            json={"manual_arm": True, "shots_per_ring": 6, "settle_ms": 0, "dry_run": True},
        ).status_code == 200
        _wait_for_status(client, sid_a, ("waiting_for_arm",))

        # active_autoscan_session() treats waiting_for_arm as active
        assert server.hub.active_autoscan_session() == sid_a

        # Project switch & new project blocked with HTTP 409 and exact Maya message
        r_switch = client.post(f"/api/projects/{sid_b}/open")
        assert r_switch.status_code == 409
        assert r_switch.json()["detail"] == (
            "A turntable scan is waiting for the next ring. Finish or stop it before switching projects."
        )
        r_new = client.post("/api/projects/new", json={"name": "Part C"})
        assert r_new.status_code == 409
        assert r_new.json()["detail"] == (
            "A turntable scan is waiting for the next ring. Finish or stop it before switching projects."
        )

        # Another session cannot start auto-scan while waiting_for_arm
        assert client.post(
            f"/api/sessions/{sid_b}/auto-scan/start",
            json={"manual_arm": True, "shots_per_ring": 6, "settle_ms": 0, "dry_run": True},
        ).status_code == 409

        # /stop cleanly halts waiting_for_arm -> stopped and unlocks project switching
        r_stop = client.post(f"/api/sessions/{sid_a}/auto-scan/stop")
        assert r_stop.status_code == 200
        assert r_stop.json()["status"] == "stopped"
        assert server.hub.active_autoscan_session() is None
        assert client.post(f"/api/projects/{sid_b}/open").status_code == 200


def test_physical_button_advances_next_ring_and_aborts_waiting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    _moves, home_calls = _setup_unhomed_xl_rig(monkeypatch, start_turntable_deg=0.0)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "GPIO 27 Manual Arm"}).json()["id"]

        assert client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"manual_arm": True, "shots_per_ring": 6, "settle_ms": 0, "dry_run": True},
        ).status_code == 200
        _wait_for_status(client, sid, ("waiting_for_arm",))

        # Short press GPIO 27 (`start_scan`) advances waiting_for_arm -> Ring 2 server-side & sets handled_by_server=True
        r_btn = client.post("/api/rig/simulate-button", json={"action": "start_scan", "press_ms": 180})
        assert r_btn.status_code == 200
        ev = r_btn.json()["event"]
        assert ev["action"] == "start_scan"
        assert ev.get("handled_by_server") is True

        paused2 = _wait_for_status(client, sid, ("waiting_for_arm",))
        assert paused2["ring_index"] == 2
        assert paused2["completed_shots"] == 12
        assert home_calls == []

        # Long press GPIO 27 (`abort_scan`) stops a waiting_for_arm session cleanly
        r_abort = client.post("/api/rig/simulate-button", json={"action": "abort_scan", "press_ms": 1800})
        assert r_abort.status_code == 200
        assert server.hub.auto_scans[sid]["status"] == "stopped"
        assert server.hub.active_autoscan_session() is None


def test_strict_boolean_validation_and_optional_guidance_angles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    _setup_unhomed_xl_rig(monkeypatch, start_turntable_deg=0.0)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Strict Bool Test"}).json()["id"]

        # Reject non-boolean manual_arm on /start
        for bad in ("false", "true", 1, 0, []):
            r = client.post(f"/api/sessions/{sid}/auto-scan/start", json={"manual_arm": bad})
            assert r.status_code == 400, f"Expected 400 for manual_arm={bad!r}, got {r.status_code}"

        # Reject non-boolean auto_reconstruct on /start
        for bad in ("false", "true", 1, 0):
            r = client.post(
                f"/api/sessions/{sid}/auto-scan/start",
                json={"manual_arm": True, "auto_reconstruct": bad},
            )
            assert r.status_code == 400, f"Expected 400 for auto_reconstruct={bad!r}, got {r.status_code}"

        # Optional custom elevation_angles guidance works and clamps to 12..68
        r_ok = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={
                "manual_arm": True,
                "elevation_angles": [10, 42, 80],
                "shots_per_ring": 6,
                "settle_ms": 0,
                "dry_run": True,
            },
        )
        assert r_ok.status_code == 200
        paused1 = _wait_for_status(client, sid, ("waiting_for_arm",))
        assert paused1["next_suggested_deg"] == 42.0

        # Reject non-boolean auto_reconstruct on /next-ring and /finish
        assert client.post(f"/api/sessions/{sid}/auto-scan/next-ring", json={"auto_reconstruct": "yes"}).status_code == 400
        assert client.post(f"/api/sessions/{sid}/auto-scan/next-ring", json={"auto_reconstruct": 1}).status_code == 400
        assert client.post(f"/api/sessions/{sid}/auto-scan/finish", json={"auto_reconstruct": "no"}).status_code == 400
        assert client.post(f"/api/sessions/{sid}/auto-scan/finish", json={"auto_reconstruct": 0}).status_code == 400

        # Next ring advances to Ring 2 and suggests clamped 68.0 (from 80)
        assert client.post(f"/api/sessions/{sid}/auto-scan/next-ring", json={"auto_reconstruct": False}).status_code == 200
        paused2 = _wait_for_status(client, sid, ("waiting_for_arm",))
        assert paused2["next_suggested_deg"] == 68.0
        assert paused2["auto_reconstruct"] is False

        # Clean finish
        assert client.post(f"/api/sessions/{sid}/auto-scan/finish", json={}).status_code == 200


def test_manual_arm_zero_photos_non_dry_run_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_env(monkeypatch, tmp_path)
    _setup_unhomed_xl_rig(monkeypatch, start_turntable_deg=0.0)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Zero Photos Fail"}).json()["id"]
        r = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"manual_arm": True, "shots_per_ring": 6, "settle_ms": 0, "dry_run": False},
        )
        assert r.status_code == 200
        failed = _wait_for_status(client, sid, ("failed",))
        assert failed["status"] == "failed"
        assert failed["error"] == "No photos were captured — connect an iPhone before starting Auto-Scan."


def test_manual_arm_frontend_contract_parity() -> None:
    root = Path(__file__).resolve().parent.parent
    index_html = "\n".join(
        [
            (root / "frontend" / "index.html").read_text(encoding="utf-8"),
            *(p.read_text(encoding="utf-8") for p in sorted((root / "frontend" / "assets" / "js").glob("*.js"))),
        ]
    )
    phone_html = (root / "frontend" / "phone.html").read_text(encoding="utf-8")

    # Studio Web checks
    for token in (
        'id="rigArmModeGroup"',
        'data-mode="auto"',
        'data-mode="manual"',
        "Full Auto (2-Axis)",
        "Manual Arm",
        "orbitscan_rig_arm_mode",
        "No motorized arm? Switch to Manual Arm",
        'id="manualArmShotsSelect"',
        'id="btnAutoBurst"',
        "Auto Turntable: Off",
        "Turntable spins 360° automatically. Move the arm to a new angle between rings.",
        "/auto-scan/next-ring",
        "/auto-scan/finish",
        "handled_by_server",
        "Short press starts scan or next ring, Long press (>=1.5s) aborts",
    ):
        assert token in index_html, f"Missing {token!r} in frontend/index.html"

    # Phone Bench Web checks
    for token in (
        'id="phoneRigArmModeGroup"',
        'id="phoneManualArmShotsSelect"',
        "orbitscan_rig_arm_mode",
        "orbitscan_manual_arm_shots",
        "· Manual Arm",
        "● Start Ring 1",
        "Step back — turntable will spin 360° for Ring 1 automatically.",
        'id="btnPhoneManualNextRing"',
        'id="btnPhoneManualFinish"',
        "/auto-scan/next-ring",
        "/auto-scan/finish",
        "handled_by_server",
    ):
        assert token in phone_html, f"Missing {token!r} in frontend/phone.html"
