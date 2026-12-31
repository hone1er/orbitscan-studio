# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backend unit & API tests for Flexible AI Shot Budget and Stopped Mesh Scan Recovery (Resume / Discard)."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi.testclient import TestClient
from PIL import Image
import pytest

import backend.active_vision_routes as av_routes
import backend.auth_matrix as auth_matrix
import backend.server as server_mod


def _make_jpeg_bytes(color: Tuple[int, int, int] = (110, 140, 170)) -> bytes:
    """Create a crisp high-contrast checkerboard JPEG so sharpness analysis returns verdict='pass'."""
    img = Image.new("RGB", (96, 72), color=color)
    px = img.load()
    assert px is not None
    for y in range(72):
        for x in range(96):
            if ((x // 4) + (y // 4)) % 2 == 0:
                px[x, y] = (240, 240, 240)
            else:
                px[x, y] = (20, 25, 30)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _reset_backend_state(
    *,
    connected: bool = True,
    arm_homed: bool = True,
    elev_mode: str = "servo",
    turntable_deg: float = 0.0,
    arm_deg: float = 20.0,
) -> None:
    rig = server_mod.hub.rig
    rig.connected = connected
    rig.is_simulated = True
    rig.url = "mock://simulator" if connected else None
    rig.elev_mode = elev_mode
    rig.arm_homed = arm_homed
    rig.arm_deg = arm_deg
    rig.turntable_deg = turntable_deg
    rig.led_mask = 0
    rig.busy = False
    rig._stop_requested = False
    server_mod.hub.auto_scans.clear()
    server_mod.hub.auto_scan_tasks.clear()
    server_mod.hub.active_jobs.clear()
    server_mod.hub.clients.clear()
    server_mod.hub.upload_waiters.clear()
    server_mod.hub.shutter_waiters.clear()
    server_mod.hub.shot_rig_poses.clear()
    server_mod.hub.active_vision_inspect_waiters.clear()
    server_mod.hub.calibration_state = {"active": False, "phase": "idle"}
    av_routes._ACTIVE_VISION_BUSY_SESSION = None
    av_routes._ACTIVE_VISION_ACTIVITY = None


def _wait_autoscan_settled(
    sid: str,
    target_statuses: Tuple[str, ...],
    timeout_s: float = 5.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: Dict[str, Any] = {}
    while time.monotonic() < deadline:
        st = server_mod.hub.auto_scans.get(sid) or {}
        last = dict(st)
        if st.get("status") in target_statuses:
            task = server_mod.hub.auto_scan_tasks.get(sid)
            if task is None or task.done():
                return last
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for status in {target_statuses}; last={last}")


@pytest.fixture
def api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_RIG_TOKEN", raising=False)
    monkeypatch.delenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", raising=False)
    monkeypatch.setattr(server_mod, "SCANS_DIR", tmp_path)
    _reset_backend_state(connected=True, arm_homed=True, elev_mode="servo")
    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        sid = client.post("/api/sessions", json={"name": "AgenticUXTest"}).json()["id"]
        yield client, sid, tmp_path / sid
    for task in list(server_mod.hub.auto_scan_tasks.values()):
        if task and not task.done():
            task.cancel()
    _reset_backend_state(connected=False, arm_homed=True, elev_mode="servo")


# ---------------------------------------------------------------------------
# 1. Flexible AI Shot Budget (exact max_shots 0..cap, signed delta_shots, add_shots)
# ---------------------------------------------------------------------------


def test_active_vision_budget_exact_increase_decrease_zero_and_enforcement(
    api_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = api_env
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")
    monkeypatch.setattr(server_mod.hub, "clients", {sid: {}})

    ws_events: List[Dict[str, Any]] = []

    async def _capture_ws(session_id: str, payload: Dict[str, Any], roles: Any = None) -> None:
        ws_events.append({"session_id": session_id, **payload})

    monkeypatch.setattr(server_mod.hub, "broadcast", _capture_ws)

    # Arm session first
    r_arm = client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True},
    )
    assert r_arm.status_code == 200, r_arm.text
    assert r_arm.json()["max_shots"] == 12

    # 1. Increase via exact max_shots
    r_inc = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"max_shots": 25})
    assert r_inc.status_code == 200, r_inc.text
    assert r_inc.json()["max_shots"] == 25
    assert r_inc.json()["shots_remaining"] == 25
    assert any(
        e.get("type") == "active_vision_status_changed"
        and e.get("max_shots") == 25
        and e.get("shots_remaining") == 25
        for e in ws_events
    )

    # 2. Decrease below shots_used -> shots_remaining clamps cleanly to 0 and blocks capture with 429
    meta_path = sdir / "session.json"
    doc = json.loads(meta_path.read_text(encoding="utf-8"))
    doc["active_vision_shots_used"] = 8
    meta_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    r_dec = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"max_shots": 5})
    assert r_dec.status_code == 200, r_dec.text
    assert r_dec.json()["max_shots"] == 5
    assert r_dec.json()["shots_used"] == 8
    assert r_dec.json()["shots_remaining"] == 0

    r_cap_blocked = client.post(
        f"/api/sessions/{sid}/active-vision/capture",
        json={"turntable_deg": 0.0, "arm_deg": 30.0, "purpose": "cad_inspect"},
    )
    assert r_cap_blocked.status_code == 429

    # 3. Set max_shots = 0 with shots_used = 0 -> status reports 0 (NOT default 12!) and blocks BOTH cad_inspect and mesh_nbv
    ws_events.clear()
    r_zero = client.post(
        f"/api/sessions/{sid}/active-vision/budget",
        json={"max_shots": 0, "reset_counter": True},
    )
    assert r_zero.status_code == 200, r_zero.text
    body_zero = r_zero.json()
    assert body_zero["max_shots"] == 0
    assert body_zero["shots_used"] == 0
    assert body_zero["shots_remaining"] == 0
    assert any(
        e.get("type") == "active_vision_status_changed"
        and e.get("max_shots") == 0
        and e.get("shots_remaining") == 0
        for e in ws_events
    )

    # GET /status must NOT treat 0 as falsy and fall back to DEFAULT_MAX_SHOTS (12)!
    st_zero = client.get(f"/api/sessions/{sid}/active-vision/status").json()
    assert st_zero["max_shots"] == 0
    assert st_zero["shots_used"] == 0
    assert st_zero["shots_remaining"] == 0

    # Re-arming without max_shots must preserve 0 (never silently revert to 12)
    r_rearm = client.post(
        f"/api/sessions/{sid}/active-vision/arm",
        json={"armed": True, "confirm_hardware": True},
    )
    assert r_rearm.status_code == 200
    assert r_rearm.json()["max_shots"] == 0
    assert r_rearm.json()["shots_remaining"] == 0

    # Both cad_inspect and mesh_nbv are strictly blocked with 429 at 0/0
    assert (
        client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 0.0, "arm_deg": 30.0, "purpose": "cad_inspect"},
        ).status_code
        == 429
    )
    assert (
        client.post(
            f"/api/sessions/{sid}/active-vision/capture",
            json={"turntable_deg": 0.0, "arm_deg": 30.0, "purpose": "mesh_nbv"},
        ).status_code
        == 429
    )
    assert (
        client.post(
            f"/api/sessions/{sid}/active-vision/execute-nbv",
            json={"views": [{"turntable_deg": 0.0, "arm_deg": 30.0}]},
        ).status_code
        == 429
    )

    # Clamp upper bound at MAX_SHOTS_USER_CAP
    r_high = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"max_shots": 999})
    assert r_high.status_code == 200
    assert r_high.json()["max_shots"] == av_routes.MAX_SHOTS_USER_CAP


def test_active_vision_budget_signed_delta_shots_clamping_and_exclusivity(
    api_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, _ = api_env
    monkeypatch.setenv("ORBITSCAN_ALLOW_AI_RIG_CONTROL", "1")

    # Default is 12 -> +4 = 16
    r_plus = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"delta_shots": 4})
    assert r_plus.status_code == 200, r_plus.text
    assert r_plus.json()["max_shots"] == 16
    assert r_plus.json()["shots_remaining"] == 16

    # 16 + (-5) = 11
    r_minus = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"delta_shots": -5})
    assert r_minus.status_code == 200, r_minus.text
    assert r_minus.json()["max_shots"] == 11
    assert r_minus.json()["shots_remaining"] == 11

    # Negative clamp to 0: 11 + (-50) = 0
    r_floor = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"delta_shots": -50})
    assert r_floor.status_code == 200, r_floor.text
    assert r_floor.json()["max_shots"] == 0
    assert r_floor.json()["shots_remaining"] == 0

    # Stepping up from 0 uses 0 (NOT default 12!): 0 + 3 = 3
    r_from_zero = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"delta_shots": 3})
    assert r_from_zero.status_code == 200, r_from_zero.text
    assert r_from_zero.json()["max_shots"] == 3

    # Upper clamp to MAX_SHOTS_USER_CAP (100): 3 + 500 = 100
    r_ceil = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"delta_shots": 500})
    assert r_ceil.status_code == 200, r_ceil.text
    assert r_ceil.json()["max_shots"] == av_routes.MAX_SHOTS_USER_CAP

    # Backward-compatible add_shots still works from 0
    assert client.post(f"/api/sessions/{sid}/active-vision/budget", json={"max_shots": 0}).status_code == 200
    r_add = client.post(f"/api/sessions/{sid}/active-vision/budget", json={"add_shots": 6})
    assert r_add.status_code == 200
    assert r_add.json()["max_shots"] == 6

    # Mutually exclusive and strict type validation -> 400
    for bad in (
        {},
        {"max_shots": 10, "delta_shots": 2},
        {"add_shots": 6, "delta_shots": -2},
        {"max_shots": 10, "add_shots": 6, "delta_shots": 1},
        {"delta_shots": True},
        {"delta_shots": False},
        {"delta_shots": 1.5},
        {"delta_shots": "4"},
        {"max_shots": -1},
        {"add_shots": 0},
        {"add_shots": -3},
    ):
        resp = client.post(f"/api/sessions/{sid}/active-vision/budget", json=bad)
        assert resp.status_code == 400, f"Expected 400 for {bad!r}, got {resp.status_code}: {resp.text}"


# ---------------------------------------------------------------------------
# 2. Stopped Mesh Scan Recovery — Full Auto Stop -> Resume
# ---------------------------------------------------------------------------


def test_full_auto_stop_preserves_resume_context_and_resumes_remaining_positions(
    api_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = api_env
    rig = server_mod.hub.rig
    rig.elev_mode = "stepper"
    rig.arm_homed = True
    rig.turntable_deg = 0.0
    rig.arm_deg = 20.0

    # Fake connected iPhone + auto-upload through real _ingest_frame
    monkeypatch.setattr(
        server_mod.hub,
        "connected_devices",
        lambda _sid: [{"client_id": "phone-resume", "role": "single", "ready": True}],
    )

    visited_poses: List[Tuple[float, float]] = []
    home_calls: List[int] = []
    orig_broadcast = server_mod.hub.broadcast

    stop_after = {"shots": 2}

    async def _spy_move(turntable_deg: Optional[float] = None, arm_deg: Optional[float] = None) -> Dict[str, Any]:
        if arm_deg is not None and rig.elev_mode == "stepper" and not rig.arm_homed:
            raise server_mod.RigNotHomedError("Elevation stepper is not homed!")
        if arm_deg is not None:
            rig.arm_deg = float(arm_deg)
        if turntable_deg is not None:
            rig.turntable_deg = float(turntable_deg)
            st_cur = server_mod.hub.auto_scans.get(sid)
            if (
                stop_after["shots"] is not None
                and isinstance(st_cur, dict)
                and int(st_cur.get("completed_shots") or 0) >= stop_after["shots"]
            ):
                # Simulate operator pressing Stop as rig moves to the next shot after `shots` completed
                st_cur["stop_requested"] = True
                rig._stop_requested = True
        return rig.status_dict()

    async def _spy_home() -> Dict[str, Any]:
        home_calls.append(len(visited_poses))
        rig.arm_deg = 20.0
        rig.arm_homed = True
        return rig.status_dict()

    monkeypatch.setattr(rig, "move", _spy_move)
    monkeypatch.setattr(rig, "home", _spy_home)

    async def _fake_broadcast(session_id: str, payload: Dict[str, Any], roles: Any = None) -> None:
        if payload.get("type") == "fire_shutter":
            pair_id = str(payload["pair_id"])
            pose = server_mod.hub.shot_rig_poses.get((session_id, pair_id)) or {}
            visited_poses.append((float(pose.get("arm_deg", rig.arm_deg)), float(pose.get("turntable_deg", rig.turntable_deg))))
            jpg = _make_jpeg_bytes()

            class _FakeUpload:
                filename = f"{pair_id}.jpg"

                def __init__(self, data: bytes) -> None:
                    self._buf = io.BytesIO(data)

                async def read(self, size: int = -1) -> bytes:
                    return self._buf.read(size)

            async def _deliver() -> None:
                await server_mod._ingest_frame(
                    session_id=session_id,
                    file=_FakeUpload(jpg),  # type: ignore[arg-type]
                    pair_id=pair_id,
                    device_name="iPhone Sim",
                    capture_skew_ms=1.0,
                    depth_file=None,
                    depth_meta=None,
                )

            asyncio.create_task(_deliver())
            return
        await orig_broadcast(session_id, payload, roles=roles)

    monkeypatch.setattr(server_mod.hub, "broadcast", _fake_broadcast)

    # Start a 2-ring × 6-shot = 12-position Full Auto scan
    r_start = client.post(
        f"/api/sessions/{sid}/auto-scan/start",
        json={
            "elevation_angles": [20.0, 50.0],
            "shots_per_ring": 6,
            "settle_ms": 0,
            "auto_reconstruct": False,
            "dry_run": False,
            "detail": "medium",
            "cpu_mode": "eco",
            "auto_focus_platter": False,
            "auto_connect_rig": False,
        },
    )
    assert r_start.status_code == 200, r_start.text

    stopped = _wait_autoscan_settled(sid, ("stopped",))
    assert stopped["status"] == "stopped"
    assert stopped["can_resume"] is True
    assert stopped["completed_shots"] == 2
    assert stopped["captured_photos"] == 2
    ctx = stopped["resume_context"]
    assert ctx["elevation_angles"] == [20.0, 50.0]
    assert ctx["shots_per_ring"] == 6
    assert ctx["settle_ms"] == 0
    assert ctx["auto_reconstruct"] is False
    assert ctx["dry_run"] is False
    assert ctx["detail"] == "medium"
    assert ctx["cpu_mode"] == "eco"
    assert ctx["manual_arm"] is False
    assert ctx["completed_shots"] == 2
    assert ctx["captured_photos"] == 2
    assert ctx["ring_index"] == 1
    assert ctx["last_ring_idx"] == 0
    assert ctx["last_shot_idx"] == 1
    assert ctx["next_ring_idx"] == 0
    assert ctx["next_shot_idx"] == 2
    assert ctx["can_resume"] is True

    # Confirm 2 real frames were saved before stop
    frames_before = server_mod._load_session(sid)["frames"]
    assert len(frames_before) == 2
    saved_ids_before = [f["id"] for f in frames_before]

    # Safety interlock: unhomed stepper in Full Auto MUST reject /resume with 409!
    rig.arm_homed = False
    r_unhomed = client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False})
    assert r_unhomed.status_code == 409
    assert "homed" in r_unhomed.json()["detail"].lower()
    rig.arm_homed = True

    # Now resume without stopping again -> captures remaining 10 positions without wiping existing 2 frames!
    stop_after["shots"] = None
    r_resume = client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False})
    assert r_resume.status_code == 200, r_resume.text
    assert r_resume.json()["status"] == "running"

    done = _wait_autoscan_settled(sid, ("completed",))
    assert done["status"] == "completed"
    assert done["can_resume"] is False
    assert "resume_context" not in done
    assert done["completed_shots"] == 12
    assert done["captured_photos"] == 12
    assert len(visited_poses) == 12

    # Verify exact pose coverage: 6 unique angles at 20° and 6 unique angles at 50°, zero duplicates!
    ring0_tts = [tt for arm, tt in visited_poses if arm == 20.0]
    ring1_tts = [tt for arm, tt in visited_poses if arm == 50.0]
    assert len(ring0_tts) == 6
    assert len(ring1_tts) == 6
    assert len(set(ring0_tts)) == 6
    assert len(set(ring1_tts)) == 6
    assert ring0_tts == [15.0, 75.0, 135.0, 195.0, 255.0, 315.0]
    assert ring1_tts == [375.0, 435.0, 495.0, 555.0, 615.0, 675.0]
    assert len(home_calls) == 1

    # Verify original 2 frames are preserved + 10 new frames added = 12 total frames on disk
    frames_after = server_mod._load_session(sid)["frames"]
    assert len(frames_after) == 12
    assert [f["id"] for f in frames_after[:2]] == saved_ids_before
    for f in frames_after:
        assert (sdir / "frames" / f["filename"]).is_file()


# ---------------------------------------------------------------------------
# 3. Stopped Manual-Arm Recovery (Stop while waiting_for_arm -> Resume next ring)
# ---------------------------------------------------------------------------


def test_manual_arm_stop_and_resume_preserves_unhomed_safety(
    api_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, _ = api_env
    rig = server_mod.hub.rig
    rig.elev_mode = "stepper"
    rig.arm_homed = False
    rig.turntable_deg = 0.0

    home_calls: List[str] = []
    arm_moves: List[float] = []

    async def _spy_move(turntable_deg: Optional[float] = None, arm_deg: Optional[float] = None) -> Dict[str, Any]:
        if arm_deg is not None:
            arm_moves.append(float(arm_deg))
            raise server_mod.RigNotHomedError("Manual arm must never move arm_deg!")
        if turntable_deg is not None:
            rig.turntable_deg = float(turntable_deg)
        return rig.status_dict()

    async def _spy_home() -> Dict[str, Any]:
        home_calls.append("home")
        return rig.status_dict()

    monkeypatch.setattr(rig, "move", _spy_move)
    monkeypatch.setattr(rig, "home", _spy_home)

    # Ring 1 completes -> waiting_for_arm
    r_start = client.post(
        f"/api/sessions/{sid}/auto-scan/start",
        json={
            "manual_arm": True,
            "shots_per_ring": 6,
            "settle_ms": 0,
            "dry_run": True,
            "auto_reconstruct": False,
            "auto_connect_rig": False,
        },
    )
    assert r_start.status_code == 200
    _wait_autoscan_settled(sid, ("waiting_for_arm",))

    # Cannot call /resume while waiting_for_arm -> 409
    assert client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False}).status_code == 409

    # Stop while waiting_for_arm -> status=stopped with can_resume=True and advance_ring_on_resume=True
    r_stop = client.post(f"/api/sessions/{sid}/auto-scan/stop")
    assert r_stop.status_code == 200
    stopped = r_stop.json()
    assert stopped["status"] == "stopped"
    assert stopped["can_resume"] is True
    assert stopped["resume_context"]["manual_arm"] is True
    assert stopped["resume_context"]["advance_ring_on_resume"] is True
    assert stopped["resume_context"]["ring_index"] == 1

    # Resume starts Ring 2 cleanly even with arm_homed=False (never homes or moves arm!)
    r_res = client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False})
    assert r_res.status_code == 200, r_res.text
    assert r_res.json()["ring_index"] == 2

    paused2 = _wait_autoscan_settled(sid, ("waiting_for_arm",))
    assert paused2["ring_index"] == 2
    assert paused2["completed_shots"] == 12
    assert home_calls == []
    assert arm_moves == []


def test_manual_arm_mid_ring_stop_and_resume_finishes_remaining_ring_shots(
    api_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, _ = api_env
    rig = server_mod.hub.rig
    rig.elev_mode = "stepper"
    rig.arm_homed = False
    rig.turntable_deg = 30.0

    tt_moves: List[float] = []
    home_calls: List[str] = []
    stop_after = {"shots": 2}

    async def _spy_move(turntable_deg: Optional[float] = None, arm_deg: Optional[float] = None) -> Dict[str, Any]:
        assert arm_deg is None, "Manual arm must never pass arm_deg!"
        if turntable_deg is not None:
            st_cur = server_mod.hub.auto_scans.get(sid)
            if (
                stop_after["shots"] is not None
                and isinstance(st_cur, dict)
                and int(st_cur.get("completed_shots") or 0) >= stop_after["shots"]
            ):
                st_cur["stop_requested"] = True
                rig._stop_requested = True
                return rig.status_dict()
            rig.turntable_deg = float(turntable_deg)
            tt_moves.append(float(turntable_deg))
        return rig.status_dict()

    async def _spy_home() -> Dict[str, Any]:
        home_calls.append("home")
        return rig.status_dict()

    monkeypatch.setattr(rig, "move", _spy_move)
    monkeypatch.setattr(rig, "home", _spy_home)

    r_start = client.post(
        f"/api/sessions/{sid}/auto-scan/start",
        json={
            "manual_arm": True,
            "shots_per_ring": 6,
            "settle_ms": 0,
            "dry_run": True,
            "auto_reconstruct": False,
            "auto_connect_rig": False,
        },
    )
    assert r_start.status_code == 200
    stopped = _wait_autoscan_settled(sid, ("stopped",))
    assert stopped["status"] == "stopped"
    assert stopped["can_resume"] is True
    ctx = stopped["resume_context"]
    assert ctx["manual_arm"] is True
    assert ctx["advance_ring_on_resume"] is False
    assert ctx["ring_index"] == 1
    assert ctx["ring_completed_shots"] == 2
    assert ctx["last_shot_idx"] == 1
    assert ctx["next_shot_idx"] == 2
    assert tt_moves == [30.0, 90.0]

    # Resume finishes remaining 4 shots of Ring 1 + 360° final angle without repeating shots 0..1 or homing!
    stop_after["shots"] = None
    r_res = client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False})
    assert r_res.status_code == 200, r_res.text
    assert r_res.json()["ring_index"] == 1

    paused = _wait_autoscan_settled(sid, ("waiting_for_arm",))
    assert paused["ring_index"] == 1
    assert paused["ring_completed_shots"] == 6
    assert paused["completed_shots"] == 6
    assert tt_moves == [30.0, 90.0, 150.0, 210.0, 270.0, 330.0, 390.0]
    assert home_calls == []


# ---------------------------------------------------------------------------
# 4. Stopped Scan Discard + 409 / 400 Guards + Broadcasts + Auth Matrix
# ---------------------------------------------------------------------------


def test_auto_scan_discard_clears_frames_resets_state_and_enforces_409_while_running(
    api_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, sid, sdir = api_env

    # Seed frames + thumbnail + depth sidecar
    (sdir / "frames" / "f1.jpg").write_bytes(_make_jpeg_bytes())
    (sdir / "thumbs" / "f1.jpg").write_bytes(_make_jpeg_bytes())
    (sdir / "frames" / "f1_depth.bin").write_bytes(b"depth")
    data = server_mod._load_session(sid)
    data["frames"] = [{"id": "f_1", "filename": "f1.jpg", "analysis": {"verdict": "pass"}}]
    server_mod._save_session(sid, data)

    # 1. /resume returns 400 when no stopped scan exists
    assert client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False}).status_code == 400

    # 2. Both /resume and /discard return 409 while scan is running!
    server_mod.hub.auto_scans[sid] = {"status": "running", "manual_arm": False}
    assert client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False}).status_code == 409
    assert client.post(f"/api/sessions/{sid}/auto-scan/discard").status_code == 409

    # Frames untouched while 409 blocked discard
    assert (sdir / "frames" / "f1.jpg").is_file()
    assert len(server_mod._load_session(sid)["frames"]) == 1

    # 3. Stop scan -> discard succeeds, removes frames, resets auto_scan to idle + can_resume=False, broadcasts both WS events
    server_mod.hub.auto_scans[sid] = {
        "status": "stopped",
        "can_resume": True,
        "resume_context": {"elevation_angles": [20.0], "shots_per_ring": 6, "can_resume": True},
    }
    broadcasts: List[Dict[str, Any]] = []
    orig_broadcast = server_mod.hub.broadcast

    async def _capture_ws(session_id: str, payload: Dict[str, Any], roles: Any = None) -> None:
        broadcasts.append({"session_id": session_id, **payload})
        await orig_broadcast(session_id, payload, roles=roles)

    monkeypatch.setattr(server_mod.hub, "broadcast", _capture_ws)

    r_disc = client.post(f"/api/sessions/{sid}/auto-scan/discard")
    assert r_disc.status_code == 200, r_disc.text
    body = r_disc.json()
    assert body["ok"] is True
    assert body["status"] == "idle"
    assert body["can_resume"] is False
    assert body["deleted"] == 1
    assert body["remaining"] == 0
    assert server_mod.hub.auto_scans[sid] == {"status": "idle", "can_resume": False}

    # Verify files removed & session metadata reset
    assert not (sdir / "frames" / "f1.jpg").exists()
    assert not (sdir / "thumbs" / "f1.jpg").exists()
    assert not (sdir / "frames" / "f1_depth.bin").exists()
    after = server_mod._load_session(sid)
    assert after["frames"] == []
    assert after["coverage"]["overall_coverage_pct"] == 0.0

    # Verify BOTH autoscan_update and session_updated were broadcast
    ws_types = [e.get("type") for e in broadcasts]
    assert "autoscan_update" in ws_types
    assert "session_updated" in ws_types
    auto_ev = next(e for e in broadcasts if e.get("type") == "autoscan_update")
    assert auto_ev["auto_scan"] == {"status": "idle", "can_resume": False}

    # After discard, /resume returns 400 (no stopped scan / resume_context)
    assert client.post(f"/api/sessions/{sid}/auto-scan/resume", json={"auto_connect_rig": False}).status_code == 400


def test_auto_scan_discard_clears_live_mesh_hull_and_pass1_scan_outputs_preserving_pass1_on_flip(
    api_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np
    from backend.recon_engine.stream_transport import (
        LIVE_MESH_GZ_NAME,
        LIVE_MESH_META_NAME,
        write_live_mesh_osmb,
    )

    client, sid, sdir = api_env
    evicted: List[str] = []
    orig_evict = server_mod.hub.live_hull_manager.evict

    def _track_evict(session_id: str) -> bool:
        evicted.append(session_id)
        return orig_evict(session_id)

    monkeypatch.setattr(server_mod.hub.live_hull_manager, "evict", _track_evict)
    server_mod.hub.live_hull_manager._sessions[sid] = {"hull": None, "seq": 1, "count": 2, "last_used": 0.0}

    # Seed Pass 1 frames, live mesh OSMB, cancelled build, and reconstruction/metrology outputs
    (sdir / "frames" / "f1.jpg").write_bytes(_make_jpeg_bytes())
    (sdir / "output").mkdir(parents=True, exist_ok=True)
    (sdir / "output" / "calibrated_part_mm.stl").write_bytes(b"solid test\nendsolid test\n")
    (sdir / "recon_raw").mkdir(parents=True, exist_ok=True)
    (sdir / "recon_raw" / "mesh.obj").write_text("v 0 0 0\n", encoding="utf-8")
    (sdir / "recon_input").mkdir(parents=True, exist_ok=True)
    (sdir / "recon_input" / "f1.jpg").write_bytes(_make_jpeg_bytes())
    verts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32)
    faces = np.array([[0, 1, 2]], dtype=np.uint32)
    write_live_mesh_osmb(sdir, verts, faces, session_id=sid, seq=1, stage="hull")
    assert client.get(f"/api/sessions/{sid}/live-mesh").status_code == 200

    data = server_mod._load_session(sid)
    data["frames"] = [{"id": "f_1", "filename": "f1.jpg", "scan_pass": 1, "analysis": {"verdict": "pass"}}]
    data["active_scan_pass"] = 1
    data["has_model"] = True
    data["metrology"] = {"calibrated": True, "dimensions_mm": {"x": 10.0, "y": 10.0, "z": 5.0}}
    data["reconstruction"] = {"status": "cancelled", "progress": 0.35}
    server_mod._save_session(sid, data)
    server_mod.hub.active_jobs[sid] = {"status": "cancelled"}
    server_mod.hub.auto_scans[sid] = {"status": "stopped", "can_resume": True}

    r_disc = client.post(f"/api/sessions/{sid}/auto-scan/discard")
    assert r_disc.status_code == 200, r_disc.text
    assert sid in evicted
    assert sid not in server_mod.hub.live_hull_manager.active_session_ids()
    assert not (sdir / "output" / LIVE_MESH_GZ_NAME).exists()
    assert not (sdir / "output" / LIVE_MESH_META_NAME).exists()
    assert client.get(f"/api/sessions/{sid}/live-mesh").status_code == 404
    assert not (sdir / "output" / "calibrated_part_mm.stl").exists()
    assert not (sdir / "recon_raw").exists()
    assert not (sdir / "recon_input").exists()
    assert sid not in server_mod.hub.active_jobs

    after = server_mod._load_session(sid)
    assert after["frames"] == []
    assert after["has_model"] is False
    assert after.get("metrology") is None
    assert after.get("reconstruction") is None

    # Pass 2 discard must preserve Pass 1 metrology & calibrated STL while still removing Pass 2 frames + live mesh
    (sdir / "output" / "calibrated_part_mm.stl").write_bytes(b"solid pass1\nendsolid pass1\n")
    write_live_mesh_osmb(sdir, verts, faces, session_id=sid, seq=2, stage="hull")
    (sdir / "frames" / "p1.jpg").write_bytes(_make_jpeg_bytes())
    (sdir / "frames" / "p2.jpg").write_bytes(_make_jpeg_bytes())
    data2 = server_mod._load_session(sid)
    data2["frames"] = [
        {"id": "p_1", "filename": "p1.jpg", "scan_pass": 1, "analysis": {"verdict": "pass"}},
        {"id": "p_2", "filename": "p2.jpg", "scan_pass": 2, "analysis": {"verdict": "pass"}},
    ]
    data2["active_scan_pass"] = 2
    data2["has_model"] = True
    data2["metrology"] = {"calibrated": True, "dimensions_mm": {"x": 20.0, "y": 20.0, "z": 10.0}}
    data2["flip_pass"] = {"status": "capturing", "pass2_stl": "pass2.stl", "pass2_metrology": {"x": 1}, "error": "err"}
    server_mod._save_session(sid, data2)
    server_mod.hub.auto_scans[sid] = {"status": "stopped", "can_resume": True}

    r_disc2 = client.post(f"/api/sessions/{sid}/auto-scan/discard")
    assert r_disc2.status_code == 200, r_disc2.text
    assert r_disc2.json()["deleted"] == 1
    assert r_disc2.json()["remaining"] == 1
    assert (sdir / "output" / "calibrated_part_mm.stl").exists()
    assert not (sdir / "output" / LIVE_MESH_GZ_NAME).exists()
    assert not (sdir / "output" / LIVE_MESH_META_NAME).exists()
    after2 = server_mod._load_session(sid)
    assert after2["has_model"] is True
    assert after2["metrology"]["dimensions_mm"]["x"] == 20.0
    assert after2["flip_pass"]["status"] == "ready_to_capture"
    assert after2["flip_pass"]["pass2_stl"] is None


def test_new_auto_scan_routes_registered_in_auth_matrix_matching_start_and_stop() -> None:
    start_tier = auth_matrix.policy_tier_for_request("/api/sessions/scan_demo/auto-scan/start", "POST")
    stop_tier = auth_matrix.policy_tier_for_request("/api/sessions/scan_demo/auto-scan/stop", "POST")
    resume_tier = auth_matrix.policy_tier_for_request("/api/sessions/scan_demo/auto-scan/resume", "POST")
    discard_tier = auth_matrix.policy_tier_for_request("/api/sessions/scan_demo/auto-scan/discard", "POST")
    assert start_tier == stop_tier == auth_matrix.TIER_PAIRED_DEVICE
    assert resume_tier == start_tier
    assert discard_tier == stop_tier

    total, missing, orphans = auth_matrix.audit_app_route_coverage(server_mod.app)
    assert total >= 122
    assert missing == []
    assert orphans == []


def test_new_project_keeps_the_setup_notes_scan_quality_and_cad_brief() -> None:
    """Stage 1 sends the notes and brief with the new project; the autopilot and CAD run read them from there."""
    with TestClient(server_mod.app) as client:
        brief = {"rebuild_goal": "functional_replacement", "part_function": "Holds a pump"}
        made = client.post(
            "/api/projects/new",
            json={
                "name": "Pump Clamp",
                "notes": "Bore must be 11.0 mm.",
                "cad_context": brief,
                "auto_pipeline": {"scan_recipe": "ultra", "manual_shots_per_ring": 24},
            },
        )
        assert made.status_code == 200
        saved = client.get(f"/api/sessions/{made.json()['id']}").json()["auto_pipeline"]
        assert saved["notes"] == "Bore must be 11.0 mm."
        assert saved["cad_context"]["part_function"] == "Holds a pump"
        assert (saved["scan_recipe"], saved["manual_shots_per_ring"]) == ("ultra", 24)

        # Notes inside auto_pipeline win, unknown shot counts fall back, and very long notes are cut
        odd = server_mod._blank_session("s1", {"notes": "outer", "auto_pipeline": {"notes": "inner", "manual_shots_per_ring": 13}})
        assert (odd["auto_pipeline"]["notes"], odd["auto_pipeline"]["manual_shots_per_ring"]) == ("inner", 18)
        assert len(server_mod._blank_session("s2", {"notes": "x" * 9000})["auto_pipeline"]["notes"]) <= 4000

        # Max Detail 5-ring (180-photo) recipe and 36 manual shots/ring persist cleanly and pass start_auto_scan bounds
        max_made = client.post(
            "/api/projects/new",
            json={
                "name": "Max Detail Bracket",
                "auto_pipeline": {"scan_recipe": "maximum", "manual_shots_per_ring": 36},
            },
        )
        assert max_made.status_code == 200
        max_sid = max_made.json()["id"]
        max_ap = client.get(f"/api/sessions/{max_sid}").json()["auto_pipeline"]
        assert (max_ap["scan_recipe"], max_ap["manual_shots_per_ring"]) == ("maximum", 36)

        rig = server_mod.hub.rig
        prev_rig = (rig.connected, rig.is_simulated, rig.url, rig.arm_homed, rig.elev_mode)
        rig.connected = True
        rig.is_simulated = True
        rig.url = "mock://simulator"
        rig.arm_homed = True
        rig.elev_mode = "servo"
        try:
            max_scan = client.post(
                f"/api/sessions/{max_sid}/auto-scan/start",
                json={
                    "elevation_angles": [15.0, 27.0, 39.0, 51.0, 64.0],
                    "shots_per_ring": 36,
                    "settle_ms": 0,
                    "dry_run": True,
                    "auto_reconstruct": False,
                    "auto_connect_rig": False,
                },
            )
            assert max_scan.status_code == 200, max_scan.text
            body = max_scan.json()
            assert body["total_shots"] == 180
            assert body["shots_per_ring"] == 36
            assert len(body["elevation_angles"]) == 5
            client.post(f"/api/sessions/{max_sid}/auto-scan/stop")
        finally:
            rig.connected, rig.is_simulated, rig.url, rig.arm_homed, rig.elev_mode = prev_rig
