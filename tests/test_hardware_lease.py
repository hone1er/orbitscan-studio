# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for `backend.hardware_lease.HardwareLeaseManager`."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.hardware_lease import (
    VALID_HARDWARE_LEASE_HOLDERS,
    HardwareBusyError,
    HardwareLeaseManager,
)


@pytest.mark.asyncio
async def test_acquire_release_contention_and_reentrant_refresh() -> None:
    broadcasts: List[Tuple[Optional[str], Dict[str, Any]]] = []

    async def _bc(sid: Optional[str], payload: Dict[str, Any]) -> None:
        broadcasts.append((sid, payload))

    mgr = HardwareLeaseManager(broadcaster=_bc)
    assert mgr.current_lease_dict() is None

    lease = await mgr.acquire("prescan", session_id="s1", label="Pre-Scan Probe")
    assert lease["holder"] == "prescan"
    assert lease["session_id"] == "s1"
    assert lease["label"] == "Pre-Scan Probe"
    assert lease["preempted"] is False
    assert mgr.current_lease_dict() == lease
    assert broadcasts[-1][1]["type"] == "hardware_lease_updated"
    assert broadcasts[-1][1]["lease"]["holder"] == "prescan"

    # Distinct holder gets HTTP 409 HardwareBusyError
    with pytest.raises(HardwareBusyError) as exc_info:
        await mgr.acquire("manual_jog")
    assert exc_info.value.status_code == 409
    assert exc_info.value.error_code == "hardware_busy"
    assert exc_info.value.current_lease["holder"] == "prescan"

    # Same holder on different session also gets 409
    with pytest.raises(HardwareBusyError) as exc_info2:
        await mgr.acquire("prescan", session_id="s2")
    assert exc_info2.value.status_code == 409
    assert exc_info2.value.error_code == "hardware_busy"

    # Same (holder, session_id) refreshes re-entrantly
    refreshed = await mgr.acquire("prescan", session_id="s1", label="Pre-Scan Cal")
    assert refreshed["label"] == "Pre-Scan Cal"

    # Wrong holder cannot release
    assert await mgr.release("manual_jog") is False
    assert mgr.current_lease_dict() is not None

    # First release decrements depth; still held
    assert await mgr.release("prescan", session_id="s1") is True
    assert mgr.current_lease_dict() is not None

    # Second release frees the lease and broadcasts lease=None
    assert await mgr.release("prescan", session_id="s1") is True
    assert mgr.current_lease_dict() is None
    assert broadcasts[-1][1]["type"] == "hardware_lease_updated"
    assert broadcasts[-1][1]["lease"] is None


@pytest.mark.asyncio
async def test_preempt_estop_revokes_immediately_and_broadcasts() -> None:
    broadcasts: List[Tuple[Optional[str], Dict[str, Any]]] = []

    async def _bc(sid: Optional[str], payload: Dict[str, Any]) -> None:
        broadcasts.append((sid, payload))

    mgr = HardwareLeaseManager(broadcaster=_bc)
    await mgr.acquire("active_vision", session_id="s_av", label="Active Vision NBV")
    assert mgr.current_lease_dict() is not None

    revoked = await mgr.preempt_estop(session_id="s_av")
    assert revoked is not None
    assert revoked["holder"] == "active_vision"
    assert revoked["preempted"] is True
    assert mgr.current_lease_dict() is None

    assert broadcasts[-1][1]["type"] == "hardware_lease_updated"
    assert broadcasts[-1][1]["lease"]["preempted"] is True

    # New caller can immediately acquire after preemption
    new_lease = await mgr.acquire("manual_jog")
    assert new_lease["holder"] == "manual_jog"
    assert new_lease["preempted"] is False


@pytest.mark.asyncio
async def test_hold_releases_on_exception_and_cancellation() -> None:
    mgr = HardwareLeaseManager()

    # Release on normal exception
    with pytest.raises(RuntimeError, match="boom"):
        async with mgr.hold("aim_to_view", session_id="s_aim"):
            assert mgr.current_lease_dict()["holder"] == "aim_to_view"
            raise RuntimeError("boom")
    assert mgr.current_lease_dict() is None

    # Release on asyncio.CancelledError
    started = asyncio.Event()

    async def _worker() -> None:
        async with mgr.hold("rig_vibration", session_id=None):
            started.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(_worker())
    await started.wait()
    assert mgr.current_lease_dict()["holder"] == "rig_vibration"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert mgr.current_lease_dict() is None


@pytest.mark.asyncio
async def test_invalid_holder_rejected_and_all_spec_holders_supported() -> None:
    mgr = HardwareLeaseManager()
    with pytest.raises(ValueError):
        await mgr.acquire("unknown_holder")
    expected = {
        "manual_jog",
        "auto_scan",
        "prescan",
        "active_vision",
        "rig_calibration",
        "rig_vibration",
        "aim_to_view",
    }
    assert VALID_HARDWARE_LEASE_HOLDERS == expected
    for holder in expected:
        async with mgr.hold(holder, session_id="s_all"):
            assert mgr.current_lease_dict()["holder"] == holder
    assert mgr.current_lease_dict() is None


def test_cleanup_scan_acquires_blocks_and_releases_hardware_lease(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #3 [P1]: Clean-Up Scan respects hardware_lease contention and releases on completion/error."""
    import json
    from fastapi.testclient import TestClient
    from backend import server

    scans_dir = tmp_path / "scans"
    sid = "sess_cleanup_lease"
    sdir = scans_dir / sid
    sdir.mkdir(parents=True, exist_ok=True)
    session_data = {
        "id": sid,
        "name": "Cleanup Lease Part",
        "created_at": "2027-01-01T00:00:00",
        "frames": [],
        "cleanup_targets": [{"arm_deg": 35.0, "turntable_deg": 90.0, "frame_id": "f1"}],
        "auto_pipeline": {},
    }
    (sdir / "session.json").write_text(json.dumps(session_data), encoding="utf-8")
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server.hub.rig, "connected", True)

    async def _fake_home(**_kw: Any) -> Dict[str, Any]:
        return {"connected": True, "arm_deg": 0.0, "turntable_deg": 0.0}

    async def _fake_stop(**_kw: Any) -> Dict[str, Any]:
        return {"connected": True, "stopped": True}

    async def _fake_move(**_kw: Any) -> Dict[str, Any]:
        return {"connected": True, "arm_deg": 35.0, "turntable_deg": 90.0}

    monkeypatch.setattr(server.hub.rig, "home", _fake_home)
    monkeypatch.setattr(server.hub.rig, "stop", _fake_stop)
    monkeypatch.setattr(server.hub.rig, "move", _fake_move)

    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        # 1. Contention: while prescan holds lease, cleanup scan is blocked with 409 hardware_busy
        asyncio.run(server.hub.hardware_lease.acquire("prescan", session_id=sid, label="AI Pre-Scan"))
        r_busy = client.post(f"/api/sessions/{sid}/auto-scan/cleanup", json={"dry_run": True, "auto_connect_rig": False})
        assert r_busy.status_code == 409
        assert r_busy.json()["error_code"] == "hardware_busy"
        asyncio.run(server.hub.hardware_lease.release("prescan", session_id=sid, force=True))

        # 2 & 3. Run on a single event loop with a fresh HardwareLeaseManager so asyncio.Lock never crosses loops
        async def _exercise_acquire_and_error_finally() -> None:
            fresh_mgr = HardwareLeaseManager(broadcaster=server.hub._broadcast_hardware_lease)
            monkeypatch.setattr(server.hub, "hardware_lease", fresh_mgr)
            monkeypatch.setattr(server.hub, "auto_scans", {})
            monkeypatch.setattr(server.hub, "auto_scan_tasks", {})

            acquired = asyncio.Event()

            async def _fake_loop(**_kw: Any) -> None:
                cur = server.hub.hardware_lease.current_lease_dict()
                assert cur is not None and cur["holder"] == "auto_scan"
                acquired.set()

            real_loop = server._run_cleanup_scan_loop
            monkeypatch.setattr(server, "_run_cleanup_scan_loop", _fake_loop)
            res = await server.start_cleanup_scan(sid, {"dry_run": True, "auto_connect_rig": False})
            assert res["status"] == "running"
            await acquired.wait()
            await server.hub.auto_scan_tasks[sid]
            await server.hub.hardware_lease.release("auto_scan", session_id=sid, force=True)
            assert server.hub.hardware_lease.current_lease_dict() is None

            # Real _run_cleanup_scan_loop releases lease even when rig.home raises
            await server.hub.hardware_lease.acquire("auto_scan", session_id=sid, label="Clean-Up Scan")
            server.hub.auto_scans[sid] = {"status": "running", "stop_requested": False}

            async def _boom_home(**_kw: Any) -> Dict[str, Any]:
                raise RuntimeError("simulated motor fault")

            monkeypatch.setattr(server.hub.rig, "home", _boom_home)
            await real_loop(
                session_id=sid,
                targets=[{"arm_deg": 35.0, "turntable_deg": 90.0}],
                manual_arm=False,
                settle_ms=0,
                max_retries=0,
                upload_timeout_s=0.2,
                auto_reconstruct=False,
                recon_detail="full",
                dry_run=True,
            )
            assert server.hub.hardware_lease.current_lease_dict() is None

        asyncio.run(_exercise_acquire_and_error_finally())


def test_resume_and_next_ring_preserve_state_and_estop_on_lease_contention(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding #1/#2/#3: /auto-scan/resume, /next-ring, /start, /cleanup preserve state & E-Stop latch on 409."""
    import json
    from fastapi.testclient import TestClient
    from backend import server

    scans_dir = tmp_path / "scans"
    sid = "sess_lease_order"
    sdir = scans_dir / sid
    sdir.mkdir(parents=True, exist_ok=True)
    session_data = {
        "id": sid,
        "name": "Lease Order Part",
        "created_at": "2027-01-01T00:00:00",
        "frames": [],
        "cleanup_targets": [{"arm_deg": 35.0, "turntable_deg": 90.0, "frame_id": "f1"}],
        "auto_pipeline": {},
    }
    (sdir / "session.json").write_text(json.dumps(session_data), encoding="utf-8")
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "elev_mode", "stepper")
    monkeypatch.setattr(server.hub.rig, "_stop_requested", False)

    async def _noop_broadcast(*_a: Any, **_kw: Any) -> None:
        return None

    async def _fake_stop(**_kw: Any) -> Dict[str, Any]:
        return {"connected": True, "stopped": True}

    monkeypatch.setattr(server.hub, "broadcast", _noop_broadcast)
    monkeypatch.setattr(server.hub.rig, "stop", _fake_stop)

    async def _run_all() -> None:
        fresh_mgr = HardwareLeaseManager(broadcaster=server.hub._broadcast_hardware_lease)
        monkeypatch.setattr(server.hub, "hardware_lease", fresh_mgr)
        monkeypatch.setattr(server.hub, "auto_scans", {})
        monkeypatch.setattr(server.hub, "auto_scan_tasks", {})

        # 1. /auto-scan/resume under contention preserves stopped state, resume_context & _stop_requested
        saved_ctx = {
            "elevation_angles": [20.0, 40.0],
            "shots_per_ring": 12,
            "next_ring_idx": 0,
            "next_shot_idx": 3,
            "manual_arm": False,
            "capture_mode": "stop_and_go",
            "dry_run": True,
        }
        server.hub.auto_scans[sid] = {
            "status": "stopped",
            "can_resume": True,
            "resume_context": dict(saved_ctx),
            "completed_shots": 3,
            "captured_photos": 3,
        }
        server.hub.rig._stop_requested = True
        await fresh_mgr.acquire("prescan", session_id=sid, label="AI Pre-Scan")

        with pytest.raises(HardwareBusyError):
            await server.resume_auto_scan(sid, {})
        st_after = server.hub.auto_scans[sid]
        assert st_after["status"] == "stopped"
        assert st_after["can_resume"] is True
        assert st_after["resume_context"] == saved_ctx
        assert server.hub.rig._stop_requested is True
        assert server.hub.active_autoscan_session() is None

        # Release lease and retry resume -> succeeds cleanly & clears E-Stop latch
        await fresh_mgr.release("prescan", session_id=sid, force=True)

        async def _fake_auto_loop(**_kw: Any) -> None:
            await fresh_mgr.release("auto_scan", session_id=sid, force=True)

        monkeypatch.setattr(server, "_run_auto_scan_loop", _fake_auto_loop)
        resumed = await server.resume_auto_scan(sid, {})
        assert resumed["status"] == "running"
        assert server.hub.rig._stop_requested is False
        await server.hub.auto_scan_tasks[sid]
        assert fresh_mgr.current_lease_dict() is None

        # 2. _start_manual_arm_ring (next-ring) under contention preserves waiting_for_arm & ring_index
        server.hub.auto_scan_tasks.pop(sid, None)
        server.hub.auto_scans[sid] = {
            "status": "waiting_for_arm",
            "manual_arm": True,
            "ring_index": 1,
            "shots_per_ring": 12,
            "completed_shots": 12,
            "captured_photos": 12,
        }
        server.hub.rig._stop_requested = True
        await fresh_mgr.acquire("prescan", session_id=sid, label="AI Pre-Scan")

        with pytest.raises(HardwareBusyError):
            await server._start_manual_arm_ring(sid)
        st_ma = server.hub.auto_scans[sid]
        assert st_ma["status"] == "waiting_for_arm"
        assert st_ma["ring_index"] == 1
        assert server.hub.rig._stop_requested is True
        assert server.hub.auto_scan_tasks.get(sid) is None

        # Release lease and retry next-ring -> succeeds cleanly & advances to ring 2
        await fresh_mgr.release("prescan", session_id=sid, force=True)

        async def _fake_ma_loop(_sid: str, **_kw: Any) -> None:
            await fresh_mgr.release("auto_scan", session_id=_sid, force=True)

        monkeypatch.setattr(server, "_run_manual_arm_ring_loop", _fake_ma_loop)
        next_st = await server._start_manual_arm_ring(sid)
        assert next_st["status"] == "running"
        assert next_st["ring_index"] == 2
        assert server.hub.rig._stop_requested is False
        await server.hub.auto_scan_tasks[sid]
        assert fresh_mgr.current_lease_dict() is None

        # 3. start_auto_scan / start_cleanup_scan preserve E-Stop latch on 409 hardware_busy
        server.hub.auto_scans.pop(sid, None)
        server.hub.rig._stop_requested = True
        await fresh_mgr.acquire("prescan", session_id=sid, label="AI Pre-Scan")
        with pytest.raises(HardwareBusyError):
            await server.start_auto_scan(sid, {"dry_run": True, "auto_connect_rig": False, "elevation_angles": [25.0], "shots_per_ring": 6})
        assert server.hub.rig._stop_requested is True
        assert sid not in server.hub.auto_scans
        with pytest.raises(HardwareBusyError):
            await server.start_cleanup_scan(sid, {"dry_run": True, "auto_connect_rig": False})
        assert server.hub.rig._stop_requested is True
        assert sid not in server.hub.auto_scans
        await fresh_mgr.release("prescan", session_id=sid, force=True)

        # 4. Full-auto start_auto_scan rolls back auto_scans[sid] and lease if create_task raises
        orig_create_task = asyncio.create_task

        def _boom_create_task(coro):
            coro.close()
            raise RuntimeError("simulated task spawn failure")

        monkeypatch.setattr(asyncio, "create_task", _boom_create_task)
        with pytest.raises(RuntimeError, match="simulated task spawn failure"):
            await server.start_auto_scan(sid, {"dry_run": True, "auto_connect_rig": False, "elevation_angles": [25.0], "shots_per_ring": 6})
        monkeypatch.setattr(asyncio, "create_task", orig_create_task)
        assert sid not in server.hub.auto_scans
        assert fresh_mgr.current_lease_dict() is None

    asyncio.run(_run_all())

    # 5. Contending HTTP /api/rig/jog preserves _stop_requested on 409 hardware_busy
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        server.hub.hardware_lease = HardwareLeaseManager(broadcaster=server.hub._broadcast_hardware_lease)
        server.hub.auto_scans = {}
        server.hub.auto_scan_tasks = {}
        asyncio.run(server.hub.hardware_lease.acquire("prescan", session_id=sid, label="AI Pre-Scan"))
        server.hub.rig._stop_requested = True
        r = client.post("/api/rig/jog", json={"delta_deg": 5.0})
        assert r.status_code == 409
        assert r.json()["error_code"] == "hardware_busy"
        assert server.hub.rig._stop_requested is True


def test_allow_reentrant_false_concurrent_double_submit_preempt_and_orphan_stop(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1fe21c6 regressions: no same-session double-submit race, E-Stop preemption during acquire, and orphan stop."""
    import json
    from fastapi import HTTPException
    from backend import server

    scans_dir = tmp_path / "scans"
    sid = "sess_race_guard"
    sdir = scans_dir / sid
    sdir.mkdir(parents=True, exist_ok=True)
    session_data = {
        "id": sid,
        "name": "Race Guard Part",
        "created_at": "2027-01-01T00:00:00",
        "frames": [],
        "cleanup_targets": [{"arm_deg": 35.0, "turntable_deg": 90.0, "frame_id": "f1"}],
        "auto_pipeline": {},
    }
    (sdir / "session.json").write_text(json.dumps(session_data), encoding="utf-8")
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server.hub.rig, "connected", True)
    monkeypatch.setattr(server.hub.rig, "arm_homed", True)
    monkeypatch.setattr(server.hub.rig, "elev_mode", "stepper")
    monkeypatch.setattr(server.hub.rig, "_stop_requested", False)

    async def _noop_broadcast(*_a: Any, **_kw: Any) -> None:
        return None

    async def _fake_stop(**_kw: Any) -> Dict[str, Any]:
        return {"connected": True, "stopped": True}

    monkeypatch.setattr(server.hub, "broadcast", _noop_broadcast)
    monkeypatch.setattr(server.hub.rig, "stop", _fake_stop)

    async def _run_all() -> None:
        # 1. allow_reentrant=False rejects same (holder, session_id); default True still refreshes
        reent_mgr = HardwareLeaseManager()
        await reent_mgr.acquire("prescan", session_id=sid)
        await reent_mgr.acquire("prescan", session_id=sid)
        assert reent_mgr._depth == 2
        with pytest.raises(HardwareBusyError):
            await reent_mgr.acquire("prescan", session_id=sid, allow_reentrant=False)
        assert reent_mgr._depth == 2
        await reent_mgr.release("prescan", session_id=sid, force=True)
        assert reent_mgr.is_held_by("prescan", sid) is False

        # 2. Concurrent double-submit on _start_manual_arm_ring with yielding WS broadcaster
        async def _yielding_bc(_sid: Optional[str], _payload: Dict[str, Any]) -> None:
            await asyncio.sleep(0)

        mgr = HardwareLeaseManager(broadcaster=_yielding_bc)
        monkeypatch.setattr(server.hub, "hardware_lease", mgr)
        monkeypatch.setattr(server.hub, "auto_scans", {})
        monkeypatch.setattr(server.hub, "auto_scan_tasks", {})

        spawned_ma = 0
        ma_depths: list[int] = []

        async def _fake_ma_loop(_sid: str, **_kw: Any) -> None:
            nonlocal spawned_ma
            spawned_ma += 1
            ma_depths.append(mgr._depth)
            await asyncio.sleep(0)
            await mgr.release("auto_scan", session_id=_sid, force=True)

        monkeypatch.setattr(server, "_run_manual_arm_ring_loop", _fake_ma_loop)
        server.hub.auto_scans[sid] = {
            "status": "waiting_for_arm",
            "manual_arm": True,
            "ring_index": 1,
            "shots_per_ring": 12,
            "completed_shots": 12,
            "captured_photos": 12,
        }
        ma_results = await asyncio.gather(
            server._start_manual_arm_ring(sid),
            server._start_manual_arm_ring(sid),
            return_exceptions=True,
        )
        ma_ok = [r for r in ma_results if isinstance(r, dict)]
        ma_busy = [r for r in ma_results if isinstance(r, HardwareBusyError)]
        assert len(ma_ok) == 1
        assert len(ma_busy) == 1
        assert server.hub.auto_scans[sid]["ring_index"] == 2
        await server.hub.auto_scan_tasks[sid]
        assert spawned_ma == 1
        assert ma_depths == [1]
        assert mgr.current_lease_dict() is None

        # 3. Concurrent double-submit on resume_auto_scan with yielding WS broadcaster
        spawned_res = 0
        res_depths: list[int] = []

        async def _fake_auto_loop(**_kw: Any) -> None:
            nonlocal spawned_res
            spawned_res += 1
            res_depths.append(mgr._depth)
            await asyncio.sleep(0)
            await mgr.release("auto_scan", session_id=sid, force=True)

        monkeypatch.setattr(server, "_run_auto_scan_loop", _fake_auto_loop)
        server.hub.auto_scan_tasks.pop(sid, None)
        server.hub.auto_scans[sid] = {
            "status": "stopped",
            "can_resume": True,
            "resume_context": {
                "elevation_angles": [20.0, 40.0],
                "shots_per_ring": 12,
                "next_ring_idx": 0,
                "next_shot_idx": 3,
                "manual_arm": False,
                "capture_mode": "stop_and_go",
                "dry_run": True,
            },
            "completed_shots": 3,
            "captured_photos": 3,
        }
        res_results = await asyncio.gather(
            server.resume_auto_scan(sid, {}),
            server.resume_auto_scan(sid, {}),
            return_exceptions=True,
        )
        res_ok = [r for r in res_results if isinstance(r, dict)]
        res_busy = [r for r in res_results if isinstance(r, HardwareBusyError)]
        assert len(res_ok) == 1
        assert len(res_busy) == 1
        await server.hub.auto_scan_tasks[sid]
        assert spawned_res == 1
        assert res_depths == [1]
        assert mgr.current_lease_dict() is None

        # 4. E-Stop preempting inside acquire broadcaster aborts without clearing _stop_requested or mutating state
        preempt_mgr: HardwareLeaseManager

        async def _preempt_in_bc(_sid: Optional[str], payload: Dict[str, Any]) -> None:
            if payload.get("lease") and not payload["lease"].get("preempted"):
                server.hub.rig._stop_requested = True
                await preempt_mgr.preempt_estop(session_id=_sid)

        preempt_mgr = HardwareLeaseManager(broadcaster=_preempt_in_bc)
        monkeypatch.setattr(server.hub, "hardware_lease", preempt_mgr)
        server.hub.auto_scan_tasks.pop(sid, None)
        server.hub.auto_scans[sid] = {
            "status": "stopped",
            "can_resume": True,
            "resume_context": {
                "elevation_angles": [20.0],
                "shots_per_ring": 12,
                "next_ring_idx": 0,
                "next_shot_idx": 1,
                "manual_arm": False,
                "capture_mode": "stop_and_go",
                "dry_run": True,
            },
        }
        with pytest.raises(HTTPException) as exc_info:
            await server.resume_auto_scan(sid, {})
        assert exc_info.value.status_code == 409
        assert server.hub.auto_scans[sid]["status"] == "stopped"
        assert server.hub.auto_scans[sid]["can_resume"] is True
        assert server.hub.rig._stop_requested is True

        server.hub.auto_scans[sid] = {
            "status": "waiting_for_arm",
            "manual_arm": True,
            "ring_index": 1,
            "shots_per_ring": 12,
        }
        with pytest.raises(HTTPException) as exc_ma:
            await server._start_manual_arm_ring(sid)
        assert exc_ma.value.status_code == 409
        assert server.hub.auto_scans[sid]["status"] == "waiting_for_arm"
        assert server.hub.auto_scans[sid]["ring_index"] == 1
        assert server.hub.rig._stop_requested is True

        # 5. stop_auto_scan recovers an orphaned "running" dict with no live task
        clean_mgr = HardwareLeaseManager()
        monkeypatch.setattr(server.hub, "hardware_lease", clean_mgr)
        server.hub.auto_scan_tasks.pop(sid, None)
        server.hub.auto_scans[sid] = {
            "status": "running",
            "elevation_angles": [20.0],
            "shots_per_ring": 12,
            "completed_shots": 2,
        }
        stopped = await server.stop_auto_scan(sid)
        assert stopped["status"] == "stopped"
        assert "resume_context" in stopped
        assert server.hub.auto_scans[sid]["status"] == "stopped"

    asyncio.run(_run_all())
