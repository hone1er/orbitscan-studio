# SPDX-License-Identifier: AGPL-3.0-or-later
"""Durable heavy-job queue, bounded concurrency, and restart recovery for OrbitScan Studio.

Scopes strictly to heavy compute jobs (``reconstruction``, ``stitch``, ``cad_agent``).
Short probes (``dns-sd``, ``openssl``, ``git``, slicer launch, ``--version``, model
discovery, Bonjour, CAD Cleanup, mesh edits) MUST bypass this queue and execute directly
via :mod:`backend.process_launcher`.

Key guarantees:
- Atomic JSON persistence to ``<scans_dir>/_job_queue.json`` (temp file + ``os.replace``)
  with loud logging on save failure (errors are never silently swallowed).
- FIFO serialization with bounded concurrency (``max_concurrent_heavy_jobs = 1`` default)
  and explicit ``queue_position`` tracking (1-indexed while queued, ``None`` once running).
- External child PID / PGID persistence and startup reconciliation
  (:func:`reconcile_on_startup`) marking dead persisted ``running``/``queued`` jobs
  ``interrupted`` without clobbering workspace files or live detached processes.
- Cooperative cancellation (:meth:`HeavyJobRunner.cancel_job`) with process-group teardown.
"""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Deque, Dict, List, Optional

from backend import process_launcher

logger = logging.getLogger(__name__)

HEAVY_JOB_KINDS = frozenset({"reconstruction", "stitch", "cad_agent"})
QUEUE_FILENAME = "_job_queue.json"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _default_max_concurrent() -> int:
    raw = os.environ.get("ORBITSCAN_MAX_CONCURRENT_HEAVY_JOBS", "1").strip()
    try:
        val = int(raw)
    except ValueError:
        val = 1
    return max(1, min(4, val))


def is_process_alive(
    pid: Optional[int],
    pgid: Optional[int] = None,
    cmd_hint: Optional[str] = None,
) -> bool:
    """Return True if ``pid`` refers to a live, non-zombie process matching ``cmd_hint`` (when available)."""
    if not isinstance(pid, int) or pid <= 0:
        return False

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists under another uid; continue to cmd_hint check if possible
        pass
    except OSError:
        return False

    # On POSIX, verify process is not a zombie and (when cmd_hint is provided) hasn't been
    # recycled to an unrelated executable.
    if os.name == "posix":
        try:
            res = process_launcher.run_cmd(
                ["ps", "-p", str(pid), "-o", "stat=,comm="],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if res.returncode != 0:
                return False
            line = (res.stdout or "").strip()
            if not line:
                return False
            parts = line.split(None, 1)
            stat = parts[0] if parts else ""
            comm = parts[1].strip() if len(parts) > 1 else ""
            if "Z" in stat.upper():
                return False
            if cmd_hint and comm:
                hint_base = Path(str(cmd_hint)).name.lower()
                comm_base = Path(comm).name.lower()
                # Allow python/python3 or matching executable prefix/substring
                if (
                    hint_base
                    and comm_base
                    and hint_base not in comm_base
                    and comm_base not in hint_base
                    and not (hint_base.startswith("python") and comm_base.startswith("python"))
                ):
                    return False
        except Exception:
            # If ps is unavailable or mocked out, trust os.kill(pid, 0)
            pass

    if isinstance(pgid, int) and pgid > 0 and os.name == "posix":
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            # Leader PID is alive even if pgid differs; do not override alive pid
            pass
        except OSError:
            pass

    return True


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> Optional[str]:
    """Write ``payload`` atomically to ``path`` via temp file + ``os.replace``.

    Returns ``None`` on success or a sanitized error string (no host paths) on failure,
    and ALWAYS logs loudly on error.
    """
    tmp_path: Optional[Path] = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        os.replace(tmp_path, path)
        return None
    except Exception as exc:
        logger.exception("Could not persist heavy-job queue state (%s)", path.name)
        reason = (exc.strerror if isinstance(exc, OSError) else None) or type(exc).__name__
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return f"Could not save heavy-job queue state: {reason}"


@dataclass
class HeavyJobRecord:
    job_id: str
    kind: str
    scan_id: str
    status: str = "queued"
    queue_position: Optional[int] = None
    pid: Optional[int] = None
    pgid: Optional[int] = None
    cmd_hint: Optional[str] = None
    queued_at: str = field(default_factory=_now_iso)
    started_at: Optional[str] = None
    started_epoch: Optional[float] = None
    updated_at: str = field(default_factory=_now_iso)
    ended_at: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "scan_id": self.scan_id,
            "status": self.status,
            "queue_position": self.queue_position,
            "pid": self.pid,
            "pgid": self.pgid,
            "cmd_hint": self.cmd_hint,
            "queued_at": self.queued_at,
            "started_at": self.started_at,
            "started_epoch": self.started_epoch,
            "updated_at": self.updated_at,
            "ended_at": self.ended_at,
        }


@dataclass
class _QueueWaiter:
    job_id: str
    event: asyncio.Event
    cancelled: bool = False
    on_queue_position_change: Optional[Callable[[Optional[int]], None]] = None


class HeavyJobRunner:
    """Shared persisted heavy-job scheduler for ``reconstruction``, ``stitch``, and ``cad_agent``."""

    def __init__(
        self,
        scans_dir_getter: Optional[Callable[[], Path]] = None,
        *,
        max_concurrent: Optional[int] = None,
    ) -> None:
        self._scans_dir_getter = scans_dir_getter
        self._max_concurrent = max_concurrent
        self._records: Dict[str, HeavyJobRecord] = {}
        self._running_ids: List[str] = []
        self._waiters: Deque[_QueueWaiter] = deque()
        self._tasks: Dict[str, asyncio.Task[Any]] = {}
        self._last_save_error: Optional[str] = None

    @property
    def max_concurrent(self) -> int:
        if self._max_concurrent is not None:
            return max(1, int(self._max_concurrent))
        return _default_max_concurrent()

    @property
    def last_save_error(self) -> Optional[str]:
        return self._last_save_error

    def set_scans_dir_getter(self, getter: Callable[[], Path]) -> None:
        self._scans_dir_getter = getter

    def _queue_file_path(self) -> Optional[Path]:
        if self._scans_dir_getter is None:
            return None
        try:
            sdir = Path(self._scans_dir_getter())
        except Exception:
            return None
        return sdir / QUEUE_FILENAME

    def _persist(self) -> Optional[str]:
        qpath = self._queue_file_path()
        if qpath is None:
            return None
        # Keep active/queued jobs plus recent terminal records (cap 50)
        ordered = list(self._records.values())
        active = [r for r in ordered if r.status in ("queued", "running")]
        terminal = [r for r in ordered if r.status not in ("queued", "running")][-50:]
        payload = {
            "version": 1,
            "updated_at": _now_iso(),
            "max_concurrent_heavy_jobs": self.max_concurrent,
            "running": [r.job_id for r in active if r.status == "running"],
            "queued": [w.job_id for w in self._waiters if not w.cancelled],
            "jobs": {r.job_id: r.to_dict() for r in [*terminal, *active]},
        }
        err = _write_json_atomic(qpath, payload)
        self._last_save_error = err
        return err

    def _recompute_queue_positions(self) -> None:
        pos = 1
        for waiter in self._waiters:
            if waiter.cancelled:
                continue
            rec = self._records.get(waiter.job_id)
            if rec is None:
                continue
            prev_pos = rec.queue_position
            rec.queue_position = pos
            rec.updated_at = _now_iso()
            if prev_pos != pos and waiter.on_queue_position_change is not None:
                try:
                    waiter.on_queue_position_change(pos)
                except Exception:
                    logger.exception("Queue position callback failed for %s", waiter.job_id)
            pos += 1

    def _wake_next_waiters(self) -> None:
        while len(self._running_ids) < self.max_concurrent and self._waiters:
            waiter = self._waiters.popleft()
            if waiter.cancelled:
                continue
            rec = self._records.get(waiter.job_id)
            if rec is None or rec.status == "cancelled":
                continue
            self._running_ids.append(waiter.job_id)
            rec.status = "running"
            rec.queue_position = None
            rec.started_at = _now_iso()
            rec.started_epoch = time.time()
            rec.updated_at = rec.started_at
            waiter.event.set()
        self._recompute_queue_positions()
        self._persist()

    def get_record(self, job_id: str) -> Optional[Dict[str, Any]]:
        rec = self._records.get(job_id)
        return rec.to_dict() if rec is not None else None

    def get_queue_position(self, job_id: str) -> Optional[int]:
        rec = self._records.get(job_id)
        if rec is None or rec.status != "queued":
            return None
        return rec.queue_position

    def register_process(
        self,
        job_id: str,
        pid: int,
        *,
        pgid: Optional[int] = None,
        cmd_hint: Optional[str] = None,
    ) -> None:
        rec = self._records.get(job_id)
        if rec is None:
            return
        eff_pgid = pgid
        if eff_pgid is None and os.name == "posix" and pid > 0:
            try:
                eff_pgid = os.getpgid(pid)
            except OSError:
                eff_pgid = pid
        rec.pid = int(pid)
        rec.pgid = int(eff_pgid) if eff_pgid is not None else int(pid)
        if cmd_hint:
            rec.cmd_hint = str(cmd_hint)
        rec.updated_at = _now_iso()
        self._persist()

    def clear_process(self, job_id: str) -> None:
        rec = self._records.get(job_id)
        if rec is None:
            return
        rec.pid = None
        rec.pgid = None
        rec.updated_at = _now_iso()
        self._persist()

    @asynccontextmanager
    async def slot(
        self,
        *,
        job_id: str,
        kind: str,
        scan_id: str,
        on_queued: Optional[Callable[[int], None]] = None,
        on_start: Optional[Callable[[], None]] = None,
        on_queue_position_change: Optional[Callable[[Optional[int]], None]] = None,
    ) -> AsyncIterator[HeavyJobRecord]:
        """Acquire a bounded heavy-job execution slot (FIFO queued when busy)."""
        if kind not in HEAVY_JOB_KINDS:
            raise ValueError(
                f"Unsupported heavy-job kind '{kind}'. Allowed: {', '.join(sorted(HEAVY_JOB_KINDS))}"
            )

        rec = HeavyJobRecord(job_id=job_id, kind=kind, scan_id=scan_id)
        self._records[job_id] = rec
        waiter: Optional[_QueueWaiter] = None

        if len(self._running_ids) < self.max_concurrent and not self._waiters:
            self._running_ids.append(job_id)
            rec.status = "running"
            rec.queue_position = None
            rec.started_at = _now_iso()
            rec.started_epoch = time.time()
            rec.updated_at = rec.started_at
            self._persist()
        else:
            ev = asyncio.Event()
            waiter = _QueueWaiter(
                job_id=job_id,
                event=ev,
                on_queue_position_change=on_queue_position_change,
            )
            self._waiters.append(waiter)
            rec.status = "queued"
            self._recompute_queue_positions()
            self._persist()
            if on_queued is not None and rec.queue_position is not None:
                try:
                    on_queued(rec.queue_position)
                except Exception:
                    logger.exception("on_queued callback failed for %s", job_id)
            try:
                await ev.wait()
            except asyncio.CancelledError:
                waiter.cancelled = True
                try:
                    self._waiters.remove(waiter)
                except ValueError:
                    pass
                rec.status = "cancelled"
                rec.queue_position = None
                rec.ended_at = _now_iso()
                rec.updated_at = rec.ended_at
                self._recompute_queue_positions()
                self._persist()
                raise
            if waiter.cancelled or rec.status == "cancelled":
                raise asyncio.CancelledError(f"Heavy job {job_id} was cancelled while queued")

        if on_start is not None:
            try:
                on_start()
            except Exception:
                logger.exception("on_start callback failed for %s", job_id)

        try:
            yield rec
        except asyncio.CancelledError:
            rec.status = "cancelled"
            rec.queue_position = None
            rec.pid = None
            rec.pgid = None
            rec.ended_at = _now_iso()
            rec.updated_at = rec.ended_at
            raise
        except Exception:
            rec.status = "failed"
            rec.queue_position = None
            rec.pid = None
            rec.pgid = None
            rec.ended_at = _now_iso()
            rec.updated_at = rec.ended_at
            raise
        else:
            if rec.status == "running":
                rec.status = "completed"
            rec.queue_position = None
            rec.pid = None
            rec.pgid = None
            rec.ended_at = _now_iso()
            rec.updated_at = rec.ended_at
        finally:
            if job_id in self._running_ids:
                self._running_ids.remove(job_id)
            self._wake_next_waiters()

    def submit(
        self,
        *,
        job_id: str,
        kind: str,
        scan_id: str,
        coro_factory: Callable[[], Awaitable[Any]],
        on_queued: Optional[Callable[[int], None]] = None,
        on_start: Optional[Callable[[], None]] = None,
        on_queue_position_change: Optional[Callable[[Optional[int]], None]] = None,
        task_name: Optional[str] = None,
    ) -> asyncio.Task[Any]:
        """Submit an async heavy job to the shared FIFO runner and return its asyncio Task."""
        if kind not in HEAVY_JOB_KINDS:
            raise ValueError(
                f"Unsupported heavy-job kind '{kind}'. Allowed: {', '.join(sorted(HEAVY_JOB_KINDS))}"
            )

        async def _runner() -> Any:
            async with self.slot(
                job_id=job_id,
                kind=kind,
                scan_id=scan_id,
                on_queued=on_queued,
                on_start=on_start,
                on_queue_position_change=on_queue_position_change,
            ):
                return await coro_factory()

        task = asyncio.create_task(_runner(), name=task_name or f"orbitscan-heavy-{kind}-{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: self._tasks.pop(jid, None))
        return task

    async def cancel_job(self, job_id: str, *, grace_s: float = 2.0) -> bool:
        """Cooperatively cancel a queued or running heavy job and tear down its child process group."""
        rec = self._records.get(job_id)
        found = rec is not None or job_id in self._tasks

        # 1. Remove from wait queue if still queued
        for waiter in list(self._waiters):
            if waiter.job_id == job_id:
                waiter.cancelled = True
                try:
                    self._waiters.remove(waiter)
                except ValueError:
                    pass
                waiter.event.set()
                found = True

        # 2. Terminate tracked child process group if alive
        if rec is not None:
            pgid_or_pid = rec.pgid or rec.pid
            if isinstance(pgid_or_pid, int) and pgid_or_pid > 0:
                await asyncio.to_thread(process_launcher.terminate_process_group, pgid_or_pid, grace_s)
            rec.status = "cancelled"
            rec.queue_position = None
            rec.pid = None
            rec.pgid = None
            rec.ended_at = _now_iso()
            rec.updated_at = rec.ended_at

        # 3. Cancel asyncio task
        task = self._tasks.get(job_id)
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=max(0.5, float(grace_s)))
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
            found = True

        self._recompute_queue_positions()
        self._persist()
        return found

    def active_ids_by_kind(self, kind: str) -> List[str]:
        return sorted(
            rec.job_id
            for rec in self._records.values()
            if rec.kind == kind and rec.status in ("queued", "running")
        )

    def active_summary(self) -> Dict[str, Any]:
        running = [self._records[jid].to_dict() for jid in self._running_ids if jid in self._records]
        queued = [
            self._records[w.job_id].to_dict()
            for w in self._waiters
            if not w.cancelled and w.job_id in self._records
        ]
        return {
            "max_concurrent": self.max_concurrent,
            "running_count": len(running),
            "queued_count": len(queued),
            "running": running,
            "queued": queued,
            "last_save_error": self._last_save_error,
        }

    def reset_for_tests(self) -> None:
        self._records.clear()
        self._running_ids.clear()
        self._waiters.clear()
        self._tasks.clear()
        self._last_save_error = None


def reconcile_on_startup(scans_dir: Path) -> Dict[str, Any]:
    """Reconcile persisted heavy-job queue and CAD job states after a Studio restart.

    - Inspects ``<scans_dir>/_job_queue.json`` and ``<scans_dir>/*/cad_job/*/job_state.json``.
    - For any persisted job in ``running``, ``waiting_input``, or ``queued``:
      * If a saved ``pid`` is still alive (:func:`is_process_alive`), preserves ``process_alive=True``
        and counts it as live (never clobbers a still-running external child!).
      * Otherwise marks it ``interrupted`` cleanly with ``process_alive=False`` and
        ``queue_position=None`` and persists atomically.
    """
    summary: Dict[str, Any] = {
        "checked_cad_jobs": 0,
        "interrupted_cad_jobs": [],
        "live_cad_jobs": [],
        "interrupted_queue_jobs": [],
        "live_queue_jobs": [],
        "errors": [],
    }
    scans_path = Path(scans_dir)
    if not scans_path.is_dir():
        return summary

    # 1. Reconcile persisted CAD job_state.json files
    for state_file in sorted(scans_path.glob("*/cad_job/*/job_state.json")):
        if state_file.is_symlink() or not state_file.is_file():
            continue
        summary["checked_cad_jobs"] += 1
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("Skipping unreadable CAD job state during startup recovery: %s", state_file.name)
            summary["errors"].append(state_file.parent.name)
            continue
        if not isinstance(data, dict):
            continue
        jid = str(data.get("id") or state_file.parent.name)
        status = str(data.get("status") or "").lower()
        if status not in ("running", "waiting_input", "queued"):
            continue

        pid = data.get("pid")
        pgid = data.get("pgid")
        cmd_hint = data.get("process_cmd_hint")
        alive = (
            status in ("running", "waiting_input")
            and isinstance(pid, int)
            and is_process_alive(pid, pgid=pgid if isinstance(pgid, int) else None, cmd_hint=cmd_hint)
        )
        if alive:
            data["process_alive"] = True
            data["queue_position"] = None
            summary["live_cad_jobs"].append(jid)
        else:
            data["status"] = "interrupted"
            data["process_alive"] = False
            data["queue_position"] = None
            data["pid"] = None
            data["pgid"] = None
            if not data.get("error"):
                data["error"] = "Studio restarted while this job was in progress."
            summary["interrupted_cad_jobs"].append(jid)

        err = _write_json_atomic(state_file, data)
        if err:
            summary["errors"].append(f"{jid}: {err}")

    # 2. Reconcile persisted _job_queue.json
    qpath = scans_path / QUEUE_FILENAME
    if qpath.is_file() and not qpath.is_symlink():
        try:
            qdata = json.loads(qpath.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("Skipping unreadable heavy-job queue file during startup recovery")
            summary["errors"].append(QUEUE_FILENAME)
            return summary

        if isinstance(qdata, dict) and isinstance(qdata.get("jobs"), dict):
            changed = False
            still_running: List[str] = []
            for jid, rec in list(qdata["jobs"].items()):
                if not isinstance(rec, dict):
                    continue
                st = str(rec.get("status") or "").lower()
                if st not in ("running", "queued"):
                    continue
                pid = rec.get("pid")
                pgid = rec.get("pgid")
                cmd_hint = rec.get("cmd_hint")
                alive = (
                    st == "running"
                    and isinstance(pid, int)
                    and is_process_alive(pid, pgid=pgid if isinstance(pgid, int) else None, cmd_hint=cmd_hint)
                )
                if alive:
                    still_running.append(jid)
                    summary["live_queue_jobs"].append(jid)
                else:
                    rec["status"] = "interrupted"
                    rec["queue_position"] = None
                    rec["pid"] = None
                    rec["pgid"] = None
                    rec["ended_at"] = _now_iso()
                    rec["updated_at"] = rec["ended_at"]
                    summary["interrupted_queue_jobs"].append(jid)
                    changed = True
            if changed or qdata.get("queued"):
                qdata["running"] = still_running
                qdata["queued"] = []
                qdata["updated_at"] = _now_iso()
                err = _write_json_atomic(qpath, qdata)
                if err:
                    summary["errors"].append(err)

    return summary


# Module-level singleton shared by server.py (reconstruction + stitch) and cad_agent
heavy_job_runner = HeavyJobRunner()


__all__ = [
    "HEAVY_JOB_KINDS",
    "QUEUE_FILENAME",
    "HeavyJobRecord",
    "HeavyJobRunner",
    "heavy_job_runner",
    "is_process_alive",
    "reconcile_on_startup",
]
