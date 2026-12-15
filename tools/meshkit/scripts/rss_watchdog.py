#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a command and kill its whole process tree if total RSS exceeds a limit.

    rss_watchdog.py [--limit-gb 4] [--exclusive] -- <command> [args...]

--exclusive waits until no other --exclusive job is running on this Mac (one heavy job at a time, across threads).

Prints `[watchdog] peak_rss_gb=X.XX` to stderr on exit; exit code 137 when killed for memory.
Guards stress tests and e2e runs so a regression can't push the machine into swap.
"""
from __future__ import annotations

import os
import resource
import signal
import subprocess
import sys
import time


def _tree_rss_bytes(root: int) -> int:
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,rss="], capture_output=True, text=True).stdout
    kids: dict[int, list[int]] = {}
    rss: dict[int, int] = {}
    for line in out.splitlines():
        try:
            pid, ppid, kb = (int(x) for x in line.split())
        except ValueError:
            continue
        kids.setdefault(ppid, []).append(pid)
        rss[pid] = kb * 1024
    total, stack = 0, [root]
    while stack:
        p = stack.pop()
        total += rss.get(p, 0)
        stack.extend(kids.get(p, []))
    return total


LOCK_PATH = __import__("pathlib").Path.home() / "Library/Application Support/meshkit-inbox/heavy.lock"


def main() -> int:
    args = sys.argv[1:]
    limit_gb = 4.0
    exclusive = False
    while args and args[0] in ("--exclusive",) or args and args[0].split("=", 1)[0] in ("--limit-gb", "--max-gb"):
        if args[0] == "--exclusive":
            exclusive, args = True, args[1:]
            continue
        flag, eq, value = args[0].partition("=")  # --max-gb: alias older docs used
        rest = args[1:] if eq else args[2:]
        try:
            limit_gb = float(value if eq else args[1])
            if not limit_gb > 0:
                raise ValueError
        except (IndexError, ValueError):
            print(f"rss_watchdog: {flag} needs a positive number of GB, e.g. {flag} 8", file=sys.stderr)
            return 2
        args = rest
    if args[:1] == ["--"]:
        args = args[1:]
    if args and args[0].startswith("-"):
        print(f"rss_watchdog: unknown option {args[0]!r}", file=sys.stderr)
    if not args or args[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    lock = None
    if exclusive:
        import fcntl

        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        lock = open(LOCK_PATH, "a+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("[watchdog] another --exclusive heavy job is running; waiting for it", file=sys.stderr)
            fcntl.flock(lock, fcntl.LOCK_EX)
    proc = subprocess.Popen(args, start_new_session=True)
    peak = 0
    while proc.poll() is None:
        cur = _tree_rss_bytes(proc.pid)
        peak = max(peak, cur)
        if cur > limit_gb * 1024**3:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            print(f"[watchdog] KILLED: rss {cur / 1024**3:.2f} GB > {limit_gb} GB: {' '.join(args)[:160]}", file=sys.stderr)
            return 137
        time.sleep(0.25)
    # Polling misses short spikes; the kernel's high-water mark of the largest child does not.
    peak = max(peak, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * (1 if sys.platform == "darwin" else 1024))
    print(f"[watchdog] peak_rss_gb={peak / 1024**3:.2f}", file=sys.stderr)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
