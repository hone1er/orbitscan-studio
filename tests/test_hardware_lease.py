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
