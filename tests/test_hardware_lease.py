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
