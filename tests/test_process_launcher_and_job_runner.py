# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive tests for Wave 3A: process_launcher, job_runner, and cad_job_updated WS broadcasts."""

from __future__ import annotations

import ast
import asyncio
import errno
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any, Dict, List

import pytest

from backend import cad_adapters, cad_agent, cad_sandbox, job_runner, process_launcher
from backend.cad_agent import store as cad_agent_store
from backend.job_runner import HeavyJobRunner, QUEUE_FILENAME, reconcile_on_startup
from backend.process_launcher import SandboxConfig, SandboxUnavailableError

REPO_ROOT = Path(__file__).resolve().parent.parent

_EXPECTED_WS_KEYS = frozenset({
    "type",
    "scan_id",
    "job_id",
    "status",
    "ui_state",
    "stage",
    "queue_position",
    "process_alive",
    "elapsed_seconds",
    "last_activity_age_seconds",
    "chat_event_count",
    "updated_at",
})


def _wait_for_file(path: Path, timeout_s: float = 2.0) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {path.name} to be written")


def _assert_pid_dead(pid: int, timeout_s: float = 1.0) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() >= deadline:
            pytest.fail(f"Expected process PID {pid} to be dead, but it is still alive")
        time.sleep(0.02)


def _force_kill_quiet(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


# ---------------------------------------------------------------------------
# 1. backend/process_launcher.py
# ---------------------------------------------------------------------------


def test_process_launcher_rejects_shell_true_and_invalid_argv() -> None:
    bad_cmds: List[Any] = [
        "echo should_fail",
        b"echo should_fail",
        [],
        [""],
        ["   "],
        [sys.executable, "-c", "pass\x00bad"],
    ]

    for cmd in bad_cmds:
        with pytest.raises(ValueError):
            process_launcher.run_cmd(cmd)
        with pytest.raises(ValueError):
            process_launcher.popen_cmd(cmd)
        with pytest.raises(ValueError):
            asyncio.run(process_launcher.create_async_proc(cmd))
        with pytest.raises(ValueError):
            asyncio.run(process_launcher.run_async_cmd(cmd))

    valid_cmd = [sys.executable, "-c", "print('ok')"]
    with pytest.raises(ValueError, match="shell=True"):
        process_launcher.run_cmd(valid_cmd, shell=True)
    with pytest.raises(ValueError, match="shell=True"):
        process_launcher.popen_cmd(valid_cmd, shell=True)
    with pytest.raises(ValueError, match="shell=True"):
        asyncio.run(process_launcher.create_async_proc(valid_cmd, shell=True))
    with pytest.raises(ValueError, match="shell=True"):
        asyncio.run(process_launcher.run_async_cmd(valid_cmd, shell=True))


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group kill semantics")
def test_run_cmd_timeout_kills_sigterm_ignoring_grandchild(tmp_path: Path) -> None:
    gpid_file = tmp_path / "grandchild_sync.pid"
    script = (
        "import os, pathlib, signal, time\n"
        f"p = pathlib.Path({str(gpid_file)!r})\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    p.write_text(str(os.getpid()), encoding='utf-8')\n"
        "    time.sleep(30)\n"
        "else:\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    time.sleep(30)\n"
    )
    gpid: int | None = None
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            process_launcher.run_cmd(
                [sys.executable, "-c", script],
                start_new_session=True,
                timeout=0.4,
                grace_s=0.15,
                capture_output=True,
                text=True,
            )
        gpid = int(_wait_for_file(gpid_file, timeout_s=0.5))
        _assert_pid_dead(gpid)
    finally:
        if gpid is not None:
            _force_kill_quiet(gpid)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group kill semantics")
def test_run_async_cmd_timeout_kills_sigterm_ignoring_grandchild(tmp_path: Path) -> None:
    gpid_file = tmp_path / "grandchild_async.pid"
    script = (
        "import os, pathlib, signal, time\n"
        f"p = pathlib.Path({str(gpid_file)!r})\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    p.write_text(str(os.getpid()), encoding='utf-8')\n"
        "    time.sleep(30)\n"
        "else:\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    time.sleep(30)\n"
    )
    gpid: int | None = None
    try:
        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(
                process_launcher.run_async_cmd(
                    [sys.executable, "-c", script],
                    start_new_session=True,
                    timeout=0.4,
                    grace_s=0.15,
                )
            )
        gpid = int(_wait_for_file(gpid_file, timeout_s=0.5))
        _assert_pid_dead(gpid)
    finally:
        if gpid is not None:
            _force_kill_quiet(gpid)


def test_run_cmd_sandbox_wiring_and_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_dir = tmp_path / "sandbox_job"
    job_dir.mkdir()
    cfg = SandboxConfig(
        job_dir=job_dir,
        allow_network=False,
        require_sandbox=(sys.platform == "darwin"),
    )

    called = {"count": 0}
    real_run_in_sandbox = cad_sandbox.run_in_sandbox

    def _spy_run_in_sandbox(cmd: Any, config: SandboxConfig, **kwargs: Any) -> cad_sandbox.SandboxResult:
        called["count"] += 1
        assert config.allow_network is False
        assert config.job_dir == job_dir
        return real_run_in_sandbox(cmd, config, **kwargs)

    monkeypatch.setattr(process_launcher, "run_in_sandbox", _spy_run_in_sandbox)

    res = process_launcher.run_cmd(
        [sys.executable, "-c", "print('sandbox-ok')"],
        sandbox_opts=cfg,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert called["count"] == 1
    assert res.returncode == 0
    assert "sandbox-ok" in res.stdout

    # Fail closed when sandbox-exec is unavailable and require_sandbox=True
    monkeypatch.setattr(cad_sandbox, "find_sandbox_exec", lambda: None)
    strict_cfg = SandboxConfig(
        job_dir=job_dir,
        allow_network=False,
        require_sandbox=True,
    )
    with pytest.raises(SandboxUnavailableError):
        process_launcher.run_cmd(
            [sys.executable, "-c", "print('must-not-run')"],
            sandbox_opts=strict_cfg,
            capture_output=True,
            text=True,
        )


def test_cad_adapters_respects_code_exec_gate_and_passes_sandbox_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work_dir = tmp_path / "adapter_work"
    work_dir.mkdir()

    # Gate OFF must still refuse execution even if ORBITSCAN_CAD_SANDBOX=1
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
    monkeypatch.setenv("ORBITSCAN_CAD_SANDBOX", "1")
    with pytest.raises(PermissionError, match="ORBITSCAN_ALLOW_CAD_CODE_EXEC=1"):
        cad_adapters.execute_cad_script("build123d", "print('blocked')", work_dir)

    # Gate ON + sandbox ON must pass SandboxConfig(allow_network=False) to process_launcher.run_cmd
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    monkeypatch.setenv("ORBITSCAN_CAD_SANDBOX", "1")
    monkeypatch.setattr(cad_adapters, "_find_build123d", lambda: True)

    captured: Dict[str, Any] = {}

    def _fake_run_cmd(cmd: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = list(cmd)
        captured["sandbox_opts"] = kwargs.get("sandbox_opts")
        (work_dir / "rebuilt_cad_mm.stl").write_bytes(b"solid test\nendsolid test\n")
        return subprocess.CompletedProcess(args=list(cmd), returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(process_launcher, "run_cmd", _fake_run_cmd)

    result = cad_adapters.execute_cad_script("build123d", "# valid dummy script", work_dir)
    assert result["ok"] is True
    sandbox_opts = captured.get("sandbox_opts")
    assert isinstance(sandbox_opts, SandboxConfig)
    assert sandbox_opts.allow_network is False
    assert sandbox_opts.job_dir == work_dir


# ---------------------------------------------------------------------------
# 2. backend/job_runner.py
# ---------------------------------------------------------------------------


def test_job_queue_persistence_logs_loudly_on_enospc_without_path_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    runner = HeavyJobRunner(lambda: tmp_path, max_concurrent=1)

    def _raise_enospc(_src: Any, _dst: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(job_runner.os, "replace", _raise_enospc)

    async def _run() -> None:
        with caplog.at_level(logging.ERROR, logger="backend.job_runner"):
            async with runner.slot(job_id="job_enospc", kind="cad_agent", scan_id="scan_a"):
                pass

    asyncio.run(_run())

    assert runner.last_save_error is not None
    assert "No space left on device" in runner.last_save_error
    assert str(tmp_path) not in runner.last_save_error
    assert any(
        rec.levelno >= logging.ERROR and "Could not persist heavy-job queue state" in rec.getMessage()
        for rec in caplog.records
    )
    # Temp files should be cleaned up on failure
    assert list(tmp_path.glob(f".{QUEUE_FILENAME}.*.tmp")) == []


def test_heavy_job_runner_fifo_serialization_and_short_probe_bypass(tmp_path: Path) -> None:
    runner = HeavyJobRunner(lambda: tmp_path, max_concurrent=1)

    # Invalid kind must be rejected immediately
    with pytest.raises(ValueError, match="short_probe"):
        runner.submit(
            job_id="bad_job",
            kind="short_probe",
            scan_id="scan_x",
            coro_factory=lambda: asyncio.sleep(0),
        )

    async def _exercise() -> None:
        with pytest.raises(ValueError, match="short_probe"):
            async with runner.slot(job_id="bad_slot", kind="short_probe", scan_id="scan_x"):
                pass

        gate1 = asyncio.Event()
        gate2 = asyncio.Event()
        gate3 = asyncio.Event()
        started1 = asyncio.Event()
        started2 = asyncio.Event()
        started3 = asyncio.Event()
        finish_order: List[int] = []

        async def _job1() -> int:
            started1.set()
            await gate1.wait()
            finish_order.append(1)
            return 1

        async def _job2() -> int:
            started2.set()
            await gate2.wait()
            finish_order.append(2)
            return 2

        async def _job3() -> int:
            started3.set()
            await gate3.wait()
            finish_order.append(3)
            return 3

        t1 = runner.submit(job_id="j1", kind="reconstruction", scan_id="s1", coro_factory=_job1)
        await asyncio.wait_for(started1.wait(), timeout=2.0)

        t2 = runner.submit(job_id="j2", kind="stitch", scan_id="s2", coro_factory=_job2)
        t3 = runner.submit(job_id="j3", kind="cad_agent", scan_id="s3", coro_factory=_job3)
        await asyncio.sleep(0.05)

        assert runner.get_record("j1")["status"] == "running"
        assert runner.get_queue_position("j1") is None
        assert runner.get_queue_position("j2") == 1
        assert runner.get_queue_position("j3") == 2

        # Short probe runs immediately even while the heavy-job slot is held
        probe = await asyncio.to_thread(
            process_launcher.run_cmd,
            [sys.executable, "-c", "print('probe')"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        assert probe.returncode == 0
        assert probe.stdout.strip() == "probe"

        # Finish job 1 -> job 2 starts and job 3 shifts to position 1
        gate1.set()
        assert await t1 == 1
        await asyncio.wait_for(started2.wait(), timeout=2.0)
        assert runner.get_record("j2")["status"] == "running"
        assert runner.get_queue_position("j2") is None
        assert runner.get_queue_position("j3") == 1

        # Finish job 2 -> job 3 starts
        gate2.set()
        assert await t2 == 2
        await asyncio.wait_for(started3.wait(), timeout=2.0)
        assert runner.get_record("j3")["status"] == "running"
        assert runner.get_queue_position("j3") is None

        # Finish job 3
        gate3.set()
        assert await t3 == 3
        assert finish_order == [1, 2, 3]

        persisted = json.loads((tmp_path / QUEUE_FILENAME).read_text(encoding="utf-8"))
        assert persisted["running"] == []
        assert persisted["queued"] == []
        assert persisted["jobs"]["j1"]["status"] == "completed"
        assert persisted["jobs"]["j2"]["status"] == "completed"
        assert persisted["jobs"]["j3"]["status"] == "completed"

    asyncio.run(_exercise())


def test_reconcile_on_startup_handles_dead_and_live_pids_preserving_artifacts(tmp_path: Path) -> None:
    scans_dir = tmp_path

    # Spawn & wait for a quick child so its PID is guaranteed dead
    dead_proc = process_launcher.popen_cmd([sys.executable, "-c", "pass"])
    dead_pid = dead_proc.pid
    dead_proc.wait(timeout=5)

    # Dead running CAD job with existing workspace artifact
    dead_job_dir = scans_dir / "scan_dead" / "cad_job" / "job_dead"
    dead_job_dir.mkdir(parents=True)
    artifact_file = dead_job_dir / "rebuilt_cad_mm.stl"
    artifact_file.write_text("solid preserved\nendsolid preserved\n", encoding="utf-8")
    dead_state = {
        "id": "job_dead",
        "scan_id": "scan_dead",
        "status": "running",
        "pid": dead_pid,
        "pgid": dead_pid,
        "process_cmd_hint": "python",
        "queue_position": None,
        "process_alive": True,
    }
    (dead_job_dir / "job_state.json").write_text(json.dumps(dead_state), encoding="utf-8")

    # Live running CAD job with a real sleeper child process
    live_job_dir = scans_dir / "scan_live" / "cad_job" / "job_live"
    live_job_dir.mkdir(parents=True)
    live_proc = process_launcher.popen_cmd(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
    )
    try:
        live_pgid = os.getpgid(live_proc.pid) if os.name == "posix" else live_proc.pid
        live_state = {
            "id": "job_live",
            "scan_id": "scan_live",
            "status": "running",
            "pid": live_proc.pid,
            "pgid": live_pgid,
            "process_cmd_hint": Path(sys.executable).name,
            "queue_position": None,
            "process_alive": False,
        }
        (live_job_dir / "job_state.json").write_text(json.dumps(live_state), encoding="utf-8")

        # Persisted _job_queue.json with one queued job
        queue_payload = {
            "version": 1,
            "running": ["job_dead"],
            "queued": ["job_queued"],
            "jobs": {
                "job_dead": {
                    "job_id": "job_dead",
                    "kind": "cad_agent",
                    "scan_id": "scan_dead",
                    "status": "running",
                    "queue_position": None,
                    "pid": dead_pid,
                    "pgid": dead_pid,
                    "cmd_hint": "python",
                },
                "job_queued": {
                    "job_id": "job_queued",
                    "kind": "stitch",
                    "scan_id": "scan_q",
                    "status": "queued",
                    "queue_position": 1,
                    "pid": None,
                    "pgid": None,
                },
            },
        }
        (scans_dir / QUEUE_FILENAME).write_text(json.dumps(queue_payload), encoding="utf-8")

        summary = reconcile_on_startup(scans_dir)

        assert summary["checked_cad_jobs"] == 2
        assert "job_dead" in summary["interrupted_cad_jobs"]
        assert "job_live" in summary["live_cad_jobs"]
        assert "job_dead" in summary["interrupted_queue_jobs"]
        assert "job_queued" in summary["interrupted_queue_jobs"]

        dead_after = json.loads((dead_job_dir / "job_state.json").read_text(encoding="utf-8"))
        assert dead_after["status"] == "interrupted"
        assert dead_after["process_alive"] is False
        assert dead_after["queue_position"] is None
        assert dead_after["pid"] is None
        assert dead_after["pgid"] is None
        assert artifact_file.read_text(encoding="utf-8") == "solid preserved\nendsolid preserved\n"

        live_after = json.loads((live_job_dir / "job_state.json").read_text(encoding="utf-8"))
        assert live_after["status"] == "running"
        assert live_after["process_alive"] is True
        assert live_after["pid"] == live_proc.pid

        q_after = json.loads((scans_dir / QUEUE_FILENAME).read_text(encoding="utf-8"))
        assert q_after["queued"] == []
        assert q_after["running"] == []
        assert q_after["jobs"]["job_dead"]["status"] == "interrupted"
        assert q_after["jobs"]["job_queued"]["status"] == "interrupted"
        assert q_after["jobs"]["job_queued"]["queue_position"] is None
    finally:
        process_launcher.terminate_process_group(live_proc.pid, grace_s=0.2)
        try:
            live_proc.wait(timeout=2.0)
        except Exception:
            pass


def test_live_telemetry_enrichment_and_stream_cli_subprocess_pid_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(job_runner, "heavy_job_runner", HeavyJobRunner(lambda: tmp_path, max_concurrent=1))
    monkeypatch.setattr(cad_agent.diagnostics, "heavy_job_runner", job_runner.heavy_job_runner)

    # Enrich queued job using runner queue position
    queued_job: Dict[str, Any] = {
        "id": "q_tele",
        "scan_id": "s_tele",
        "status": "queued",
        "process_alive": True,
        "queue_position": 2,
    }
    enriched_q = cad_agent._enrich_job_live_timings(dict(queued_job))
    assert enriched_q["process_alive"] is False
    assert enriched_q["queue_position"] == 2

    # Enrich running job with elapsed_seconds and last_activity_age_seconds
    now_ts = time.time()
    running_job: Dict[str, Any] = {
        "id": "r_tele",
        "scan_id": "s_tele",
        "status": "running",
        "started_epoch": now_ts - 12.4,
        "last_activity_epoch": now_ts - 3.25,
        "queue_position": 1,
        "process_alive": True,
    }
    enriched_r = cad_agent._enrich_job_live_timings(dict(running_job))
    assert enriched_r["queue_position"] is None
    assert 11 <= enriched_r["elapsed_seconds"] <= 20
    assert 2.5 <= enriched_r["last_activity_age_seconds"] <= 10.0

    # Verify _stream_cli_subprocess persists live pid/pgid mid-stream and clears on exit
    scan_dir = tmp_path / "scan_stream"
    job_dir = scan_dir / "cad_job" / "job_stream"
    job_dir.mkdir(parents=True)
    (scan_dir / "session.json").write_text(json.dumps({"id": "scan_stream"}), encoding="utf-8")
    go_file = job_dir / "release.flag"
    state_file = job_dir / "job_state.json"

    child_script = (
        "import pathlib, time\n"
        f"flag = pathlib.Path({str(go_file)!r})\n"
        "print('hello-stream', flush=True)\n"
        "deadline = time.monotonic() + 10.0\n"
        "while not flag.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.02)\n"
        "print('done-stream', flush=True)\n"
    )
    stream_job: Dict[str, Any] = {
        "id": "job_stream",
        "scan_id": "scan_stream",
        "status": "running",
        "stage": "generating_cad",
        "started_epoch": time.time(),
        "log": [],
    }

    async def _run_stream() -> None:
        task = asyncio.create_task(
            cad_agent._stream_cli_subprocess(
                cmd=[sys.executable, "-u", "-c", child_script],
                run_env=dict(os.environ),
                job=stream_job,
                job_dir=job_dir,
                provider_label="TestCLI",
            )
        )
        # Poll job_state.json until live pid/pgid appear mid-stream
        deadline = time.monotonic() + 5.0
        mid_state: Dict[str, Any] | None = None
        while time.monotonic() < deadline:
            if state_file.is_file():
                data = json.loads(state_file.read_text(encoding="utf-8"))
                if data.get("process_alive") is True and isinstance(data.get("pid"), int):
                    mid_state = data
                    break
            await asyncio.sleep(0.02)

        assert mid_state is not None, "Expected live pid/pgid in job_state.json while subprocess runs"
        assert mid_state["pid"] > 0
        assert isinstance(mid_state["pgid"], int) and mid_state["pgid"] > 0
        assert mid_state["process_alive"] is True

        # Release child so it exits cleanly
        go_file.write_text("go", encoding="utf-8")
        out_lines = await asyncio.wait_for(task, timeout=5.0)
        assert "hello-stream" in out_lines
        assert "done-stream" in out_lines

        final_state = json.loads(state_file.read_text(encoding="utf-8"))
        assert final_state["process_alive"] is False
        assert final_state["pid"] is None
        assert final_state["pgid"] is None

    asyncio.run(_run_stream())


def test_cancel_job_queued_shifts_positions_and_terminates_running_pgid(tmp_path: Path) -> None:
    runner = HeavyJobRunner(lambda: tmp_path, max_concurrent=1)

    async def _exercise() -> None:
        started1 = asyncio.Event()
        gate1 = asyncio.Event()
        child_pid_holder: Dict[str, int] = {}

        child_proc = process_launcher.popen_cmd(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        child_pid_holder["pid"] = child_proc.pid

        try:
            async def _job1() -> None:
                runner.register_process("c1", child_proc.pid, cmd_hint="python")
                started1.set()
                await gate1.wait()

            async def _noop() -> str:
                return "ok"

            t1 = runner.submit(job_id="c1", kind="cad_agent", scan_id="s1", coro_factory=_job1)
            await asyncio.wait_for(started1.wait(), timeout=2.0)

            t2 = runner.submit(job_id="c2", kind="stitch", scan_id="s2", coro_factory=_noop)
            t3 = runner.submit(job_id="c3", kind="reconstruction", scan_id="s3", coro_factory=_noop)
            await asyncio.sleep(0.05)

            assert runner.get_queue_position("c2") == 1
            assert runner.get_queue_position("c3") == 2

            # Cancel queued job c2 -> c3 shifts from 2 to 1
            cancelled_q = await runner.cancel_job("c2", grace_s=0.2)
            assert cancelled_q is True
            assert runner.get_record("c2")["status"] == "cancelled"
            assert runner.get_queue_position("c3") == 1
            with pytest.raises(asyncio.CancelledError):
                await t2

            # Cancel running job c1 -> terminates registered child process group
            cancelled_r = await runner.cancel_job("c1", grace_s=0.2)
            assert cancelled_r is True
            assert runner.get_record("c1")["status"] == "cancelled"
            with pytest.raises(asyncio.CancelledError):
                await t1

            child_proc.wait(timeout=2.0)
            _assert_pid_dead(child_proc.pid)

            # c3 now executes and completes cleanly
            assert await asyncio.wait_for(t3, timeout=2.0) == "ok"
            assert runner.get_record("c3")["status"] == "completed"
        finally:
            _force_kill_quiet(child_pid_holder["pid"])

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 3. WebSocket cad_job_updated broadcast
# ---------------------------------------------------------------------------


def test_ws_cad_job_updated_schema_statuses_throttling_and_no_secret_leak() -> None:
    prev_broadcaster = cad_agent_store._WS_BROADCASTER
    emitted: List[tuple[str, Dict[str, Any]]] = []

    async def _capture(scan_id: str, payload: Dict[str, Any]) -> None:
        emitted.append((scan_id, payload))

    async def _exercise() -> None:
        cad_agent.set_ws_broadcaster(_capture)
        cad_agent_store._WS_LAST_SENT.clear()

        statuses = ("queued", "running", "completed", "failed", "cancelled", "interrupted")
        for idx, st in enumerate(statuses):
            job = {
                "id": f"ws_job_{idx}",
                "scan_id": "scan_ws",
                "status": st,
                "stage": f"stage_{st}",
                "queue_position": 2 if st == "queued" else None,
                "process_alive": st == "running",
                "started_epoch": time.time() - 5.0 if st == "running" else None,
                "last_activity_epoch": time.time() - 1.2 if st == "running" else None,
                "elapsed_seconds": 9 if st != "running" else None,
                "last_activity_age_seconds": 0.4 if st != "running" else None,
            }
            cad_agent.emit_cad_job_updated(job)

        await asyncio.sleep(0.02)
        assert len(emitted) == len(statuses)
        for (scan_id, payload), expected_status in zip(emitted, statuses, strict=True):
            assert scan_id == "scan_ws"
            assert set(payload.keys()) == _EXPECTED_WS_KEYS
            assert payload["type"] == "cad_job_updated"
            assert payload["status"] == expected_status
            if expected_status == "queued":
                assert payload["queue_position"] == 2
            else:
                assert payload["queue_position"] is None

        # Throttling: rapid identical running stage ticks emit once; stage/status change emits immediately
        emitted.clear()
        cad_agent_store._WS_LAST_SENT.clear()
        tick_job = {
            "id": "ws_throttle",
            "scan_id": "scan_ws",
            "status": "running",
            "stage": "generating_cad",
            "process_alive": True,
            "started_epoch": time.time() - 2.0,
            "last_activity_epoch": time.time(),
        }
        cad_agent.emit_cad_job_updated(tick_job)
        cad_agent.emit_cad_job_updated(tick_job)
        cad_agent.emit_cad_job_updated(tick_job)
        await asyncio.sleep(0.02)
        assert len(emitted) == 1

        tick_job["stage"] = "deviation_audit"
        cad_agent.emit_cad_job_updated(tick_job)
        tick_job["status"] = "completed"
        cad_agent.emit_cad_job_updated(tick_job)
        await asyncio.sleep(0.02)
        assert len(emitted) == 3
        assert emitted[1][1]["stage"] == "deviation_audit"
        assert emitted[2][1]["status"] == "completed"

        # Zero secret / path leakage
        emitted.clear()
        cad_agent_store._WS_LAST_SENT.clear()
        secret_key = "dummy-api-key-value-9876"
        secret_bearer = "Bearer token_dummy_1234"
        secret_path = "/opt/private/workspace/secret_dir/job"
        secret_notes = "internal customer calibration note"
        leaky_job = {
            "id": "ws_secret",
            "scan_id": "scan_ws",
            "status": "failed",
            "stage": "failed",
            "process_alive": False,
            "api_key": secret_key,
            "error": f"Auth failed at {secret_path} with {secret_bearer}",
            "notes": secret_notes,
        }
        cad_agent.emit_cad_job_updated(leaky_job)
        await asyncio.sleep(0.02)
        assert len(emitted) == 1
        dumped = json.dumps(emitted[0][1])
        assert set(emitted[0][1].keys()) == _EXPECTED_WS_KEYS
        assert secret_key not in dumped
        assert secret_bearer not in dumped
        assert "token_dummy_1234" not in dumped
        assert secret_path not in dumped
        assert secret_notes not in dumped

    try:
        asyncio.run(_exercise())
    finally:
        cad_agent.set_ws_broadcaster(prev_broadcaster)
        cad_agent_store._WS_LAST_SENT.clear()


# ---------------------------------------------------------------------------
# 4. AST spawn-site consolidation guard
# ---------------------------------------------------------------------------


_FORBIDDEN_SPAWN_ATTRS = frozenset({
    ("subprocess", "run"),
    ("subprocess", "Popen"),
    ("subprocess", "call"),
    ("subprocess", "check_call"),
    ("subprocess", "check_output"),
    ("asyncio", "create_subprocess_exec"),
    ("asyncio", "create_subprocess_shell"),
})


def test_backend_has_no_direct_subprocess_spawns_outside_launcher_and_sandbox() -> None:
    backend_dir = REPO_ROOT / "backend"
    allowed_files = {
        (backend_dir / "process_launcher.py").resolve(),
        (backend_dir / "cad_sandbox.py").resolve(),
    }
    violations: List[str] = []

    for py_file in sorted(backend_dir.rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        if py_file.resolve() in allowed_files:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                pair = (func.value.id, func.attr)
                if pair in _FORBIDDEN_SPAWN_ATTRS:
                    rel = py_file.relative_to(REPO_ROOT).as_posix()
                    violations.append(f"{rel}:{node.lineno} calls {pair[0]}.{pair[1]}")

    assert violations == [], "Direct subprocess spawns found outside process_launcher/cad_sandbox:\n" + "\n".join(
        violations
    )
