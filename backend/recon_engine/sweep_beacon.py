# SPDX-License-Identifier: AGPL-3.0-or-later
"""Async 100 Hz UDP Sweep Beacon Listener & angle interpolator for Project HyperMesh Wave 2B.

Receives ESP32 continuous-sweep JSON datagrams (`<= 512` bytes):
`{"v":1,"sweep_id":str,"seq":int,"t_ms":int,"tt_deg":float,"arm_deg":float,"vel_deg_s":float,"active":bool}`

Security & resource guarantees:
- Drops any datagram `> 512` bytes before UTF-8/JSON decoding.
- Strictly validates schema types and finite numeric bounds (rejects bool-as-int, NaN/Inf).
- Enforces monotonic `seq` per `sweep_id` (drops replayed or out-of-order packets).
- Bounds memory with `collections.deque(maxlen=2048)`.
- Rejects stale or out-of-window interpolation timestamps cleanly.
- Idempotent socket teardown on `stop()` / `close()`.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import json
import logging
import math
import statistics
import time
from typing import Any, Deque, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

SWEEP_BEACON_VERSION = 1
SWEEP_BEACON_MAX_BYTES = 512
SWEEP_BEACON_MAX_BUFFER = 2048
SWEEP_INTERP_MAX_GAP_MS = 1000
_MAX_SWEEP_ID_LEN = 64
_MAX_TRACKED_SWEEP_IDS = 64


@dataclass(frozen=True)
class SweepBeaconSample:
    """Validated 100 Hz ESP32 sweep telemetry sample."""

    v: int
    sweep_id: str
    seq: int
    t_ms: int
    tt_deg: float
    arm_deg: float
    vel_deg_s: float
    active: bool
    recv_mono_ms: float = 0.0
    recv_wall_ms: float = 0.0


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _parse_finite_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    try:
        f = float(val)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def parse_sweep_beacon_datagram(
    data: bytes,
    *,
    recv_mono_ms: Optional[float] = None,
    recv_wall_ms: Optional[float] = None,
) -> Optional[SweepBeaconSample]:
    """Validate and parse one ESP32 UDP sweep beacon datagram (`<= 512 B`)."""
    if not isinstance(data, (bytes, bytearray)) or len(data) == 0 or len(data) > SWEEP_BEACON_MAX_BYTES:
        return None
    try:
        text = bytes(data).decode("utf-8")
        obj = json.loads(text)
    except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(obj, dict):
        return None

    ver = obj.get("v")
    if not _is_strict_int(ver) or ver != SWEEP_BEACON_VERSION:
        return None

    raw_sweep_id = obj.get("sweep_id")
    if not isinstance(raw_sweep_id, str):
        return None
    sweep_id = raw_sweep_id.strip()
    if not sweep_id or len(sweep_id) > _MAX_SWEEP_ID_LEN:
        return None
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in sweep_id):
        return None

    seq = obj.get("seq")
    if not _is_strict_int(seq) or seq < 0:
        return None

    t_ms = obj.get("t_ms")
    if not _is_strict_int(t_ms) or t_ms < 0:
        return None

    tt_deg = _parse_finite_float(obj.get("tt_deg"))
    arm_deg = _parse_finite_float(obj.get("arm_deg"))
    vel_deg_s = _parse_finite_float(obj.get("vel_deg_s"))
    if tt_deg is None or arm_deg is None or vel_deg_s is None:
        return None
    if abs(tt_deg) > 100_000.0 or not (-10.0 <= arm_deg <= 95.0) or abs(vel_deg_s) > 500.0:
        return None

    active = obj.get("active")
    if not isinstance(active, bool):
        return None

    recv_ts = float(recv_mono_ms) if recv_mono_ms is not None else (time.monotonic() * 1000.0)
    wall_ts = float(recv_wall_ms) if recv_wall_ms is not None else (time.time() * 1000.0)
    return SweepBeaconSample(
        v=int(ver),
        sweep_id=sweep_id,
        seq=int(seq),
        t_ms=int(t_ms),
        tt_deg=tt_deg,
        arm_deg=arm_deg,
        vel_deg_s=vel_deg_s,
        active=active,
        recv_mono_ms=recv_ts,
        recv_wall_ms=wall_ts,
    )


class _SweepBeaconProtocol(asyncio.DatagramProtocol):
    def __init__(self, listener: "SweepBeaconListener") -> None:
        self._listener = listener

    def datagram_received(self, data: bytes, addr: Tuple[str, int]) -> None:
        _ = addr
        self._listener.ingest_datagram(data)

    def error_received(self, exc: Exception) -> None:
        logger.debug("UDP sweep beacon socket error: %s", exc)


class SweepBeaconListener:
    """Bounded async UDP receiver & linear angle interpolator for 100 Hz ESP32 sweep beacons."""

    def __init__(
        self,
        *,
        bind_host: str = "0.0.0.0",
        port: int = 0,
        max_samples: int = SWEEP_BEACON_MAX_BUFFER,
        max_interp_gap_ms: int = SWEEP_INTERP_MAX_GAP_MS,
        allowed_sweep_id: Optional[str] = None,
    ) -> None:
        self._bind_host = str(bind_host or "0.0.0.0")
        self._requested_port = int(port)
        self._bound_port: Optional[int] = None
        self._max_samples = max(16, min(SWEEP_BEACON_MAX_BUFFER, int(max_samples)))
        self._max_interp_gap_ms = max(20, int(max_interp_gap_ms))
        self._allowed_sweep_id: Optional[str] = (
            str(allowed_sweep_id).strip() if allowed_sweep_id else None
        )
        self._samples: Deque[SweepBeaconSample] = deque(maxlen=self._max_samples)
        self._last_seq_by_sweep: Dict[str, int] = {}
        self._transport: Optional[asyncio.DatagramTransport] = None

        self.accepted_count: int = 0
        self.dropped_oversize: int = 0
        self.dropped_invalid: int = 0
        self.dropped_out_of_order: int = 0

    @property
    def port(self) -> Optional[int]:
        return self._bound_port

    @property
    def is_running(self) -> bool:
        return self._transport is not None and not self._transport.is_closing()

    def set_allowed_sweep_id(self, sweep_id: Optional[str]) -> None:
        self._allowed_sweep_id = str(sweep_id).strip() if sweep_id else None

    async def start(self) -> int:
        if self._transport is not None and not self._transport.is_closing():
            assert self._bound_port is not None
            return self._bound_port
        loop = asyncio.get_running_loop()
        transport, _protocol = await loop.create_datagram_endpoint(
            lambda: _SweepBeaconProtocol(self),
            local_addr=(self._bind_host, self._requested_port),
        )
        self._transport = transport
        sockname = transport.get_extra_info("sockname")
        self._bound_port = int(sockname[1]) if sockname and len(sockname) >= 2 else self._requested_port
        return self._bound_port

    def close(self) -> None:
        transport = self._transport
        self._transport = None
        if transport is not None and not transport.is_closing():
            try:
                transport.close()
            except Exception:
                pass

    async def stop(self) -> None:
        self.close()

    def clear(self) -> None:
        self._samples.clear()
        self._last_seq_by_sweep.clear()

    def samples(self, sweep_id: Optional[str] = None) -> list[SweepBeaconSample]:
        if sweep_id is None:
            return list(self._samples)
        return [s for s in self._samples if s.sweep_id == sweep_id]

    def ingest_datagram(
        self,
        data: bytes,
        *,
        recv_mono_ms: Optional[float] = None,
        recv_wall_ms: Optional[float] = None,
    ) -> Optional[SweepBeaconSample]:
        """Validate, deduplicate, and store one UDP datagram into the bounded ring buffer."""
        if not isinstance(data, (bytes, bytearray)) or len(data) > SWEEP_BEACON_MAX_BYTES:
            self.dropped_oversize += 1
            return None
        sample = parse_sweep_beacon_datagram(
            data,
            recv_mono_ms=recv_mono_ms,
            recv_wall_ms=recv_wall_ms,
        )
        if sample is None:
            self.dropped_invalid += 1
            return None
        if self._allowed_sweep_id and sample.sweep_id != self._allowed_sweep_id:
            self.dropped_invalid += 1
            return None

        prev_seq = self._last_seq_by_sweep.get(sample.sweep_id)
        if prev_seq is not None and sample.seq <= prev_seq:
            self.dropped_out_of_order += 1
            return None

        if sample.sweep_id not in self._last_seq_by_sweep and len(self._last_seq_by_sweep) >= _MAX_TRACKED_SWEEP_IDS:
            oldest_key = next(iter(self._last_seq_by_sweep))
            self._last_seq_by_sweep.pop(oldest_key, None)
        self._last_seq_by_sweep[sample.sweep_id] = sample.seq
        self._samples.append(sample)
        self.accepted_count += 1
        return sample

    def interpolate_angle(
        self,
        t_ms: float,
        *,
        sweep_id: Optional[str] = None,
        max_gap_ms: Optional[int] = None,
    ) -> Optional[Dict[str, float]]:
        """Linearly interpolate `(turntable_deg, arm_deg, vel_deg_s)` at timestamp `t_ms`.

        Rejects non-finite, stale, out-of-window, or wide-gap timestamps by returning `None`.
        """
        t_val = _parse_finite_float(t_ms)
        if t_val is None or t_val < 0.0:
            return None

        target_sid = sweep_id or self._allowed_sweep_id
        if target_sid:
            series = [s for s in self._samples if s.sweep_id == target_sid]
        elif self._samples:
            latest_sid = self._samples[-1].sweep_id
            series = [s for s in self._samples if s.sweep_id == latest_sid]
        else:
            series = []

        if not series:
            return None

        gap_limit = self._max_interp_gap_ms if max_gap_ms is None else max(1, int(max_gap_ms))
        first = series[0]
        last = series[-1]
        query_t_ms = t_val
        if query_t_ms < float(first.t_ms) or query_t_ms > float(last.t_ms):
            # Translate server-aligned iPhone Unix epoch ms (>= 1e12) into ESP32 uptime t_ms
            # via the robust median wall-clock offset across samples in this sweep series.
            if query_t_ms >= 1e12 and all(s.recv_wall_ms > 0.0 for s in series):
                offset_ms = statistics.median(s.recv_wall_ms - float(s.t_ms) for s in series)
                query_t_ms = query_t_ms - offset_ms
                if query_t_ms < float(first.t_ms) or query_t_ms > float(last.t_ms):
                    return None
            else:
                return None

        # Exact endpoint or single-sample match
        if query_t_ms == float(first.t_ms):
            return {
                "turntable_deg": round(first.tt_deg, 3),
                "arm_deg": round(first.arm_deg, 2),
                "vel_deg_s": round(first.vel_deg_s, 2),
                "t_ms": float(t_val),
            }
        if query_t_ms == float(last.t_ms):
            return {
                "turntable_deg": round(last.tt_deg, 3),
                "arm_deg": round(last.arm_deg, 2),
                "vel_deg_s": round(last.vel_deg_s, 2),
                "t_ms": float(t_val),
            }

        # Find bracketing pair (series is monotonic in seq; guard against non-monotonic t_ms)
        lo = 0
        hi = len(series) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if float(series[mid].t_ms) <= query_t_ms:
                lo = mid
            else:
                hi = mid

        s0 = series[lo]
        s1 = series[hi]
        dt = float(s1.t_ms - s0.t_ms)
        if dt <= 0.0 or dt > float(gap_limit):
            return None

        alpha = (query_t_ms - float(s0.t_ms)) / dt
        tt_deg = s0.tt_deg + alpha * (s1.tt_deg - s0.tt_deg)
        arm_deg = s0.arm_deg + alpha * (s1.arm_deg - s0.arm_deg)
        vel_deg_s = s0.vel_deg_s + alpha * (s1.vel_deg_s - s0.vel_deg_s)
        return {
            "turntable_deg": round(tt_deg, 3),
            "arm_deg": round(arm_deg, 2),
            "vel_deg_s": round(vel_deg_s, 2),
            "t_ms": float(t_val),
        }
