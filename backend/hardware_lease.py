# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single-owner motorized rig hardware lease manager for OrbitScan Studio.

Prevents concurrent rig motion across Manual Jog, Auto-Scan, Pre-Scan Setup,
Active Vision, Kinematic Calibration, Arm Vibration Tuning, and Aim-to-View.
Supports re-entrant refresh by the same `(holder, session_id)` and instant
E-Stop preemption with `hardware_lease_updated` WebSocket broadcasts.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Optional

from fastapi import HTTPException

logger = logging.getLogger(__name__)

VALID_HARDWARE_LEASE_HOLDERS = frozenset(
    {
        "manual_jog",
        "auto_scan",
        "prescan",
        "active_vision",
        "rig_calibration",
        "rig_vibration",
        "aim_to_view",
    }
)

_DEFAULT_HOLDER_LABELS: Dict[str, str] = {
    "manual_jog": "Manual Rig Jog",
    "auto_scan": "Auto-Scan",
    "prescan": "AI Pre-Scan Setup",
    "active_vision": "AI Active Vision",
    "rig_calibration": "Rig Calibration",
    "rig_vibration": "Arm Vibration Tuning",
    "aim_to_view": "Aim Rig to View",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class HardwareBusyError(HTTPException):
    """Raised (HTTP 409) when a distinct caller attempts to acquire an already-held rig lease."""

    def __init__(
        self,
        *,
        current_lease: Dict[str, Any],
        requested_holder: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        self.error_code: str = "hardware_busy"
        self.current_lease: Dict[str, Any] = dict(current_lease)
        holder_lbl = str(current_lease.get("label") or current_lease.get("holder") or "another operation")
        sid = current_lease.get("session_id")
        sid_suffix = f" (session '{sid}')" if sid else ""
        req_prefix = f"Cannot start {requested_holder}: " if requested_holder else ""
        msg = detail or f"{req_prefix}motorized rig is busy with {holder_lbl}{sid_suffix}."
        super().__init__(status_code=409, detail=msg)


class HardwareLeaseManager:
    """Asyncio-lock-guarded exclusive lease manager for the motorized rig."""

    def __init__(
        self,
        broadcaster: Optional[Callable[[Optional[str], Dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self._lock = asyncio.Lock()
        self._lease: Optional[Dict[str, Any]] = None
        self._depth: int = 0
        self._broadcaster = broadcaster

    def bind_broadcaster(
        self,
        broadcaster: Optional[Callable[[Optional[str], Dict[str, Any]], Awaitable[None]]],
    ) -> None:
        """Bind async callback `(session_id_or_none, ws_payload) -> None` for lease updates."""
        self._broadcaster = broadcaster

    def current_lease_dict(self) -> Optional[Dict[str, Any]]:
        """Return a shallow copy of the current active lease, or None if idle."""
        return dict(self._lease) if isinstance(self._lease, dict) else None

    async def _broadcast(self, session_id: Optional[str], lease: Optional[Dict[str, Any]]) -> None:
        broadcaster = self._broadcaster
        if broadcaster is None:
            return
        payload = {
            "type": "hardware_lease_updated",
            "session_id": session_id,
            "lease": dict(lease) if isinstance(lease, dict) else None,
        }
        try:
            await broadcaster(session_id, payload)
        except Exception:
            logger.debug("hardware_lease_updated broadcast failed", exc_info=True)

    def is_held_by(self, holder: str, session_id: Optional[str] = None) -> bool:
        """Return True iff the active, non-preempted lease matches `(holder, session_id)`."""
        clean_holder = str(holder or "").strip()
        clean_sid = str(session_id).strip() if session_id is not None and str(session_id).strip() else None
        return bool(
            self._lease is not None
            and not self._lease.get("preempted")
            and self._lease.get("holder") == clean_holder
            and self._lease.get("session_id") == clean_sid
        )

    async def acquire(
        self,
        holder: str,
        session_id: Optional[str] = None,
        *,
        label: Optional[str] = None,
        allow_reentrant: bool = True,
    ) -> Dict[str, Any]:
        """Acquire the hardware lease or (when `allow_reentrant=True`) refresh matching `(holder, session_id)`."""
        clean_holder = str(holder or "").strip()
        if clean_holder not in VALID_HARDWARE_LEASE_HOLDERS:
            raise ValueError(
                f"Invalid hardware lease holder '{clean_holder}'; "
                f"expected one of: {', '.join(sorted(VALID_HARDWARE_LEASE_HOLDERS))}"
            )
        clean_sid = str(session_id).strip() if session_id is not None and str(session_id).strip() else None
        eff_label = (str(label).strip() if isinstance(label, str) and label.strip() else _DEFAULT_HOLDER_LABELS[clean_holder])[:120]

        async with self._lock:
            if self._lease is not None:
                if (
                    allow_reentrant
                    and self._lease.get("holder") == clean_holder
                    and self._lease.get("session_id") == clean_sid
                    and not self._lease.get("preempted")
                ):
                    self._depth += 1
                    if label is not None and str(label).strip():
                        self._lease["label"] = eff_label
                    snapshot = dict(self._lease)
                else:
                    raise HardwareBusyError(
                        current_lease=dict(self._lease),
                        requested_holder=clean_holder,
                    )
            else:
                self._lease = {
                    "holder": clean_holder,
                    "session_id": clean_sid,
                    "label": eff_label,
                    "acquired_at": _now_iso(),
                    "preempted": False,
                }
                self._depth = 1
                snapshot = dict(self._lease)

        try:
            await self._broadcast(clean_sid, snapshot)
        except BaseException:
            self._release_nowait_if_held(clean_holder, clean_sid)
            raise
        return snapshot

    async def release(
        self,
        holder: str,
        session_id: Optional[str] = None,
        *,
        force: bool = False,
    ) -> bool:
        """Release a previously acquired lease if `(holder, session_id)` matches."""
        clean_holder = str(holder or "").strip()
        clean_sid = str(session_id).strip() if session_id is not None and str(session_id).strip() else None

        released_sid: Optional[str] = None
        cleared = False
        async with self._lock:
            if self._lease is None:
                return False
            if self._lease.get("holder") != clean_holder or self._lease.get("session_id") != clean_sid:
                return False
            if force or self._depth <= 1:
                released_sid = self._lease.get("session_id")
                self._lease = None
                self._depth = 0
                cleared = True
            else:
                self._depth -= 1
                return True

        if cleared:
            await self._broadcast(released_sid, None)
        return True

    def _release_nowait_if_held(self, holder: str, session_id: Optional[str]) -> Optional[str]:
        """Synchronous fallback release used inside CancelledError cleanup so a cancelled task never leaks."""
        clean_holder = str(holder or "").strip()
        clean_sid = str(session_id).strip() if session_id is not None and str(session_id).strip() else None
        if self._lease is None:
            return None
        if self._lease.get("holder") != clean_holder or self._lease.get("session_id") != clean_sid:
            return None
        if self._depth <= 1:
            prev_sid = self._lease.get("session_id")
            self._lease = None
            self._depth = 0
            return prev_sid
        self._depth -= 1
        return None

    @asynccontextmanager
    async def hold(
        self,
        holder: str,
        session_id: Optional[str] = None,
        *,
        label: Optional[str] = None,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Acquire the hardware lease for the scope of the block and always release on exit/cancel."""
        lease = await self.acquire(holder, session_id=session_id, label=label)
        try:
            yield lease
        finally:
            try:
                await asyncio.shield(self.release(holder, session_id=session_id))
            except asyncio.CancelledError:
                self._release_nowait_if_held(holder, session_id)
                raise

    async def preempt_estop(self, session_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Instantly revoke any active lease on E-Stop, mark `preempted=True`, and broadcast."""
        clean_sid = str(session_id).strip() if session_id is not None and str(session_id).strip() else None
        revoked: Optional[Dict[str, Any]] = None
        target_sid: Optional[str] = clean_sid

        async with self._lock:
            if self._lease is not None:
                revoked = dict(self._lease)
                revoked["preempted"] = True
                target_sid = clean_sid or revoked.get("session_id")
                self._lease = None
                self._depth = 0

        if revoked is not None:
            await self._broadcast(target_sid, revoked)
        elif target_sid is not None:
            await self._broadcast(target_sid, None)
        return revoked
