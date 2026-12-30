# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stops CAD-job scripts that use too much memory, before they can take over the computer.

CAD agents write and run their own helper scripts. They may run under an outside harness (T3 Code, a CLI agent), so a
limit set when Studio starts a process does not reach them, and macOS does not enforce `RLIMIT_AS`/`RLIMIT_RSS`. The
server therefore watches: once a second it measures every process of this user and stops job scripts over the limit.

A process counts as a job script when its own command line, or that of a process that started it, names a CAD job folder
(`scans/<scan>/cad_job/`), or names a scan folder and was not started by this server. The server itself, its own
reconstruction workers, AI agent programs and unrelated programs are never stopped.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import logging
import os
import re
import signal
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

GB = 1024**3
_POLL_S = 1.0
_KILL_AFTER_S = 2.0
_IGNORE_BELOW = 256 * 1024**2  # not worth looking up a command line for less than this
_AGENT_PROGRAMS = frozenset({"claude", "codex", "agy", "antigravity", "gemini", "opencode", "ollama"})
_JOB_RE = re.compile(r"(?P<job>[^\s'\"=]*scans/[^/\s'\"]+/cad_job(?:/cad_[A-Za-z0-9_]+)?)")
_SCAN_RE = re.compile(r"scans/scan_[A-Za-z0-9_]+")


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    started: int  # with the pid this identifies one process, because pids are reused
    memory: int


def memory_limits(total_ram: int) -> Tuple[int, int]:
    """(one process, all job scripts together) in bytes. (0, 0) turns the guard off."""
    raw = os.environ.get("ORBITSCAN_JOB_MEMORY_LIMIT_GB", "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = -1.0
        if value == 0:
            return 0, 0
        if 0 < value < 1e6:
            return int(value * GB), int(value * 1.5 * GB)
        logger.warning("Ignoring invalid ORBITSCAN_JOB_MEMORY_LIMIT_GB=%r", raw)
    one = max(3 * GB, int(total_ram * 0.40))
    return one, int(one * 1.5)


# ── Reading processes ────────────────────────────────────────────────────────


class _RusageV0(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (n, ctypes.c_uint64)
        for n in ("user", "system", "idle_wk", "intr_wk", "pageins", "wired", "resident", "footprint", "start", "exit")
    ]


class _BsdShortInfo(ctypes.Structure):
    _fields_ = [
        ("pid", ctypes.c_uint32), ("ppid", ctypes.c_uint32), ("pgid", ctypes.c_uint32), ("status", ctypes.c_uint32),
        ("comm", ctypes.c_char * 16), ("flags", ctypes.c_uint32), ("uid", ctypes.c_uint32), ("gid", ctypes.c_uint32),
        ("ruid", ctypes.c_uint32), ("rgid", ctypes.c_uint32), ("svuid", ctypes.c_uint32), ("svgid", ctypes.c_uint32),
        ("rfu", ctypes.c_uint32),
    ]


class _Darwin:
    """Memory is the physical footprint, the number Activity Monitor shows: it includes compressed and swapped pages."""

    def __init__(self) -> None:
        self.lib = ctypes.CDLL(ctypes.util.find_library("System") or "/usr/lib/libSystem.B.dylib", use_errno=True)

    def pids(self) -> List[int]:
        n = self.lib.proc_listallpids(None, 0)
        buf = (ctypes.c_int * (max(n, 0) + 128))()
        n = self.lib.proc_listallpids(buf, ctypes.sizeof(buf))
        return [p for p in buf[: max(n, 0)] if p > 1]

    def read(self, pid: int) -> Optional[Proc]:
        info, use = _BsdShortInfo(), _RusageV0()
        # 13 = PROC_PIDT_SHORTBSDINFO
        if self.lib.proc_pidinfo(pid, 13, ctypes.c_uint64(0), ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
            return None
        if info.uid != os.getuid() or self.lib.proc_pid_rusage(pid, 0, ctypes.byref(use)) != 0:
            return None
        return Proc(pid, info.ppid, use.start, use.footprint)

    def argv(self, pid: int) -> List[str]:
        mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t(0)
        if self.lib.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value < 4:
            return []
        buf = ctypes.create_string_buffer(size.value)
        if self.lib.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0 or size.value < 4:
            return []
        raw = buf.raw[: size.value]
        argc = struct.unpack("i", raw[:4])[0]
        rest = raw[raw.index(b"\0", 4) :].lstrip(b"\0")
        # Stop at argc: the environment comes next, and it can hold secrets
        return [a.decode("utf-8", "replace") for a in rest.split(b"\0", argc)[:argc]]


class _Linux:
    def pids(self) -> List[int]:
        return [int(p) for p in os.listdir("/proc") if p.isdigit() and int(p) > 1]

    def read(self, pid: int) -> Optional[Proc]:
        try:
            base = Path("/proc") / str(pid)
            if base.stat().st_uid != os.getuid():
                return None
            fields = (base / "stat").read_text(errors="replace").rsplit(")", 1)[1].split()
            kb = {
                k: int(v.split()[0])
                for k, _, v in (line.partition(":") for line in (base / "status").read_text(errors="replace").splitlines())
                if k in ("RssAnon", "VmSwap")
            }
            return Proc(pid, int(fields[1]), int(fields[19]), sum(kb.values()) * 1024)
        except (OSError, ValueError, IndexError):
            return None

    def argv(self, pid: int) -> List[str]:
        try:
            raw = (Path("/proc") / str(pid) / "cmdline").read_bytes()
        except OSError:
            return []
        return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


# ── Guard ────────────────────────────────────────────────────────────────────


class JobMemoryGuard:
    def __init__(self, total_ram: int, reader=None, on_stop: Optional[Callable[[str], None]] = None) -> None:
        self.limit, self.total_limit = memory_limits(total_ram)
        if reader is None:
            reader = _Darwin() if sys.platform == "darwin" else _Linux() if sys.platform.startswith("linux") else None
        self.reader = reader
        self.on_stop = on_stop
        self._asked: Dict[Tuple[int, int], float] = {}
        self._quit = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self.reader is None or not self.limit or self._thread is not None:
            return
        self._quit.clear()
        self._thread = threading.Thread(target=self._run, name="orbitscan-job-memory-guard", daemon=True)
        self._thread.start()
        logger.info("CAD job memory limit: %.1f GB per script, %.1f GB together", self.limit / GB, self.total_limit / GB)

    def stop(self) -> None:
        self._quit.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self) -> None:
        while not self._quit.wait(_POLL_S):
            try:
                self.check()
            except Exception:  # the guard must outlive one bad reading
                logger.exception("CAD job memory check failed")

    def _job_of(self, proc: Proc, seen: Dict[int, List[str]]) -> Optional[str]:
        """The job (or scan) folder this process works for, or None when it is not ours to stop."""

        def argv(pid: int) -> List[str]:
            if pid not in seen:
                seen[pid] = self.reader.argv(pid)
            return seen[pid]

        own = argv(proc.pid)
        if not own or proc.pid == os.getpid() or any(Path(a).name in _AGENT_PROGRAMS for a in own[:2]):
            return None
        scan, cur = None, proc
        for _ in range(32):
            if cur.pid == os.getpid():
                return None  # one of the server's own workers, with no CAD job in between
            text = " ".join(argv(cur.pid))
            job = _JOB_RE.search(text)
            if job:
                return job["job"]
            hit = _SCAN_RE.search(text)
            scan = scan or (hit and hit[0])
            up = self.reader.read(cur.ppid) if cur.ppid > 1 else None
            if up is None:
                break
            cur = up
        return scan

    def check(self) -> List[int]:
        """One pass. Returns the pids that were told to stop."""
        seen: Dict[int, List[str]] = {}
        jobs = []
        for pid in self.reader.pids():
            proc = self.reader.read(pid)
            if proc and proc.memory >= _IGNORE_BELOW:
                where = self._job_of(proc, seen)
                if where:
                    jobs.append((proc, where))
        jobs.sort(key=lambda j: -j[0].memory)
        together = sum(p.memory for p, _ in jobs)
        stopped = []
        for proc, where in jobs:
            if proc.memory <= self.limit and together <= self.total_limit:
                break
            together -= proc.memory
            if self._signal(proc, where, " ".join(seen.get(proc.pid, []))):
                stopped.append(proc.pid)
        alive = {(p.pid, p.started) for p, _ in jobs}
        self._asked = {k: t for k, t in self._asked.items() if k in alive}
        return stopped

    def _signal(self, proc: Proc, where: str, command: str) -> bool:
        key, now = (proc.pid, proc.started), time.monotonic()
        first = key not in self._asked
        if not first and now - self._asked[key] < _KILL_AFTER_S:
            return False
        again = self.reader.read(proc.pid)
        if again is None or again.started != proc.started:
            return False
        try:
            os.kill(proc.pid, signal.SIGTERM if first else signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return False
        if first:
            self._asked[key] = now
            self._report(proc, where, command)
        return True

    def _report(self, proc: Proc, where: str, command: str) -> None:
        text = (
            f"Stopped a CAD job script that used {proc.memory / GB:.1f} GB of memory "
            f"(limit {self.limit / GB:.1f} GB per script, {self.total_limit / GB:.1f} GB together)."
        )
        logger.warning("%s pid=%s job=%s", text, proc.pid, where)
        work = Path(where) / "work"
        if work.is_absolute() and work.is_dir() and not work.is_symlink() and Path(where).name.startswith("cad_"):
            entry = {
                "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "message": text, "command": command[:500],
                "what_to_do": "Do not rerun it unchanged. Work in smaller pieces; for rays use meshkit.io_utils.raycast_first_hit.",
            }
            try:
                fd = os.open(work / "memory_guard.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o644)
                with os.fdopen(fd, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry) + "\n")
            except OSError:
                logger.debug("Could not write the memory note", exc_info=True)
        if self.on_stop is not None:
            self.on_stop(text)
