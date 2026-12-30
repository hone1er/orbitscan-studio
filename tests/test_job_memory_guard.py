# SPDX-License-Identifier: AGPL-3.0-or-later
"""A CAD job script must not be able to take over the computer's memory."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from backend import job_memory_guard as g

GB = g.GB
JOB = "/x/scans/scan_1/cad_job/cad_2"


class Fake:
    """pid -> (ppid, GB, argv)"""

    def __init__(self, procs):
        self.procs = procs

    def pids(self):
        return list(self.procs)

    def read(self, pid):
        p = self.procs.get(pid)
        return g.Proc(pid, p[0], 1000 + pid, int(p[1] * GB)) if p else None

    def argv(self, pid):
        return self.procs[pid][2] if pid in self.procs else []


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(g.os, "kill", lambda pid, sig: out.append((pid, sig)))
    monkeypatch.delenv("ORBITSCAN_JOB_MEMORY_LIMIT_GB", raising=False)
    return out


def _guard(procs):
    return g.JobMemoryGuard(16 * GB, reader=Fake(procs))


def test_limits(monkeypatch):
    monkeypatch.delenv("ORBITSCAN_JOB_MEMORY_LIMIT_GB", raising=False)
    one, both = g.memory_limits(16 * GB)
    assert one == int(6.4 * GB) and one < both < 16 * GB
    monkeypatch.setenv("ORBITSCAN_JOB_MEMORY_LIMIT_GB", "4")
    assert g.memory_limits(16 * GB) == (4 * GB, 6 * GB)
    monkeypatch.setenv("ORBITSCAN_JOB_MEMORY_LIMIT_GB", "0")
    assert g.memory_limits(16 * GB) == (0, 0)
    for bad in ("lots", "nan", "-3", "inf"):
        monkeypatch.setenv("ORBITSCAN_JOB_MEMORY_LIMIT_GB", bad)
        assert g.memory_limits(16 * GB)[0] == one


def test_script_over_the_limit_is_stopped_whichever_agent_started_it(sent):
    procs = {
        10: (1, 0.4, ["claude", "--resume"]),
        11: (10, 0.01, ["/bin/zsh", "-c", f".venv/bin/python {JOB}/work/a.py"]),
        12: (11, 38, ["Python", f"{JOB}/work/a.py"]),
        13: (11, 7, ["Python", "-"]),  # the path is only in the shell that started it
    }
    assert _guard(procs).check() == [12, 13]
    assert sent == [(12, signal.SIGTERM), (13, signal.SIGTERM)]


def test_several_scripts_below_the_limit_are_limited_together(sent):
    procs = {n: (1, 4, ["Python", f"{JOB}/work/{n}.py"]) for n in (21, 22, 23)}
    assert len(_guard(procs).check()) == 1


def test_everything_else_is_left_alone(sent):
    me = os.getpid()
    procs = {
        me: (1, 50, ["Python", "-m", "backend.server"]),
        31: (me, 50, ["Python", "joint_recon.py", "/x/scans/scan_1/recon_input"]),  # the server's own worker
        32: (1, 50, ["claude", f"Finish the job in {JOB}"]),
        33: (1, 50, ["node", "/opt/bin/codex", f"Finish the job in {JOB}"]),
        34: (1, 50, ["BambuStudio"]),
        35: (1, 6, ["Python", f"{JOB}/work/ok.py"]),
    }
    assert _guard(procs).check() == [] and sent == []


def test_job_script_of_an_agent_that_the_server_started(sent):
    me = os.getpid()
    procs = {
        me: (1, 1, ["Python", "-m", "backend.server"]),
        41: (me, 1, ["claude", f"Finish the job in {JOB}"]),
        42: (41, 9, ["Python", "-c", "x"]),
    }
    assert _guard(procs).check() == [42]


def test_kill_follows_when_a_script_ignores_the_request(sent, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(g.time, "monotonic", lambda: now[0])
    guard = _guard({51: (1, 9, ["Python", f"{JOB}/work/a.py"])})
    guard.check()
    now[0] += 1
    guard.check()
    assert sent == [(51, signal.SIGTERM)]
    now[0] += 1.5
    guard.check()
    assert sent[1:] == [(51, signal.SIGKILL)]


def test_a_reused_pid_is_not_signalled(sent):
    reader = Fake({61: (1, 9, ["Python", f"{JOB}/work/a.py"])})
    guard = g.JobMemoryGuard(16 * GB, reader=reader)
    assert guard._signal(g.Proc(61, 1, 5, 9 * GB), JOB, "") is False and sent == []


@pytest.mark.skipif(sys.platform not in ("darwin",) and not sys.platform.startswith("linux"), reason="needs macOS or Linux")
def test_a_real_script_is_stopped_and_told_why(tmp_path, monkeypatch):
    monkeypatch.setenv("ORBITSCAN_JOB_MEMORY_LIMIT_GB", "0.3")
    work = tmp_path / "scans" / "scan_t" / "cad_job" / "cad_1" / "work"
    work.mkdir(parents=True)
    script = work / "hog.py"
    script.write_text("import time\nx = bytearray(b'x') * (400 * 1024 * 1024)\nprint('ready', flush=True)\ntime.sleep(30)\n")
    messages = []
    guard = g.JobMemoryGuard(16 * GB, on_stop=messages.append)
    # Not a child of a guarded server here: this test process stands in for the harness
    monkeypatch.setattr(g.os, "getpid", lambda: -1)
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE)
    try:
        assert proc.stdout.readline() == b"ready\n"
        guard.start()
        start = time.monotonic()
        assert proc.wait(timeout=10) == -signal.SIGTERM
        assert time.monotonic() - start < 6
    finally:
        guard.stop()
        proc.kill()
        proc.stdout.close()
    note = json.loads((work / "memory_guard.jsonl").read_text().splitlines()[0])
    assert "limit 0.3 GB" in note["message"] and messages == [note["message"]]


def test_agents_are_told_the_rules_and_trimesh_uses_the_fast_ray_engine():
    import inspect
    import platform

    import trimesh
    from meshkit import bundle

    from backend.cad_agent import prompts, runners

    for text in (prompts.HEAVY_SCRIPT_RULES, inspect.getsource(bundle)):
        assert "raycast_first_hit" in text and "ONE heavy script" in text and "memory_guard.jsonl" in text
    for source in (prompts._build_resume_handoff_prompt, runners):
        assert "{HEAVY_SCRIPT_RULES}" in inspect.getsource(source)
    if platform.machine() != "aarch64":
        assert "embree" in type(trimesh.creation.box().ray).__module__
