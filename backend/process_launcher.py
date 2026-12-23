# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unified subprocess launcher and macOS Seatbelt sandbox bridge for OrbitScan Studio.

All backend subprocess execution (outside low-level `backend/cad_sandbox.py` internals)
routes through this module so every child process enforces:
- `shell=False` unconditionally (raw shell strings and `shell=True` are rejected).
- Optional process-group isolation (`start_new_session=True`) with clean SIGTERM -> SIGKILL
  group teardown (`terminate_process_group` / `aterminate_process_group`) on timeout or cancel.
- Optional macOS Seatbelt (`sandbox-exec`) wrapping via `backend/cad_sandbox.py` for CAD
  script and local CLI agent runs when enabled, while preserving unit-test monkeypatches on
  `subprocess.run` / `subprocess.Popen` / `asyncio.create_subprocess_exec`.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import signal
import subprocess
import time
from typing import Any, Mapping, Optional, Sequence

from backend import cad_sandbox
from backend.cad_sandbox import (
    SandboxConfig,
    SandboxError,
    SandboxResult,
    SandboxTimeoutError,
    SandboxUnavailableError,
    build_sbpl_profile,
    find_sandbox_exec,
    run_in_sandbox,
)

logger = logging.getLogger(__name__)

# Snapshot original stdlib callables so unit tests monkeypatching `subprocess.run`
# or `asyncio.create_subprocess_exec` continue to intercept calls cleanly.
_ORIG_SUBPROCESS_RUN = subprocess.run
_ORIG_CREATE_SUBPROCESS_EXEC = asyncio.create_subprocess_exec


def should_sandbox_cad_exec() -> bool:
    """Return True when macOS Seatbelt sandboxing is enabled for CAD script/CLI runs.

    Controlled by ``ORBITSCAN_CAD_SANDBOX=1`` (default off until explicitly enabled so
    non-sandboxed environments and legacy workflows remain predictable; never weakens the
    separate ``ORBITSCAN_ALLOW_CAD_CODE_EXEC=0`` default-OFF execution gate).
    """
    raw = os.environ.get("ORBITSCAN_CAD_SANDBOX", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _validate_argv(cmd: Sequence[str]) -> list[str]:
    if isinstance(cmd, (str, bytes)):
        raise ValueError("process_launcher requires an argv sequence, not a shell string")
    argv = [str(part) for part in cmd]
    if not argv or not argv[0].strip():
        raise ValueError("process_launcher requires a non-empty executable argv[0]")
    for part in argv:
        if "\x00" in part:
            raise ValueError("process_launcher argv contains forbidden NUL byte")
    return argv


def _reject_shell_true(shell: Any) -> None:
    if shell is True:
        raise ValueError("shell=True is forbidden in process_launcher")


def terminate_process_group(pid_or_pgid: int, grace_s: float = 2.0) -> bool:
    """Terminate a process group (SIGTERM -> grace -> SIGKILL) synchronously.

    Returns True if a signal was delivered or the process is already gone; False on
    invalid PID.
    """
    if not isinstance(pid_or_pgid, int) or pid_or_pgid <= 0:
        return False
    grace = max(0.05, float(grace_s))

    def _alive() -> bool:
        try:
            if os.name == "posix":
                os.killpg(pid_or_pgid, 0)
            else:
                os.kill(pid_or_pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            try:
                os.kill(pid_or_pgid, 0)
                return True
            except ProcessLookupError:
                return False
            except OSError:
                return False

    def _send(sig: int) -> bool:
        if os.name == "posix":
            try:
                os.killpg(pid_or_pgid, sig)
                return True
            except ProcessLookupError:
                return True
            except OSError:
                pass
        try:
            os.kill(pid_or_pgid, sig)
            return True
        except ProcessLookupError:
            return True
        except OSError:
            return False

    _send(signal.SIGTERM)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not _alive():
            return True
        time.sleep(0.05)

    if _alive():
        kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
        _send(kill_sig)
        kill_deadline = time.monotonic() + 1.0
        while time.monotonic() < kill_deadline and _alive():
            time.sleep(0.05)
    return True


async def aterminate_process_group(
    proc: asyncio.subprocess.Process,
    grace_s: float = 2.0,
) -> None:
    """Terminate an asyncio subprocess and its entire POSIX process group (SIGTERM -> SIGKILL)."""
    if proc.returncode is not None:
        return
    pid = proc.pid
    if pid is not None and os.name == "posix":
        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except ProcessLookupError:
                return
    else:
        try:
            proc.terminate()
        except ProcessLookupError:
            return

    try:
        await asyncio.wait_for(proc.wait(), timeout=max(0.05, float(grace_s)))
        return
    except asyncio.TimeoutError:
        pass

    if proc.returncode is None:
        if pid is not None and os.name == "posix":
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        else:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            pass


def _prepare_async_sandbox_argv(
    argv: list[str],
    sandbox_opts: SandboxConfig,
) -> list[str]:
    """Wrap argv with macOS `sandbox-exec -p <profile> -- <argv>` for async spawns."""
    profile = build_sbpl_profile(sandbox_opts)
    sandbox_bin = find_sandbox_exec()
    if sandbox_bin is None:
        if sandbox_opts.require_sandbox:
            raise SandboxUnavailableError(
                "macOS sandbox-exec is unavailable on this host and require_sandbox=True (failing closed)."
            )
        return argv
    job_dir, job_tmp_dir, _ = cad_sandbox._validate_sandbox_write_paths(sandbox_opts)
    job_dir.mkdir(parents=True, exist_ok=True)
    job_tmp_dir.mkdir(parents=True, exist_ok=True)
    return [sandbox_bin, "-p", profile, "--", *argv]


def popen_cmd(
    cmd: Sequence[str],
    *,
    cwd: Optional[str | Path] = None,
    env: Optional[Mapping[str, str]] = None,
    stdin: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    text: bool = False,
    start_new_session: bool = False,
    preexec_fn: Any = None,
    shell: bool = False,
    **extra: Any,
) -> subprocess.Popen[Any]:
    """Spawn a child process via `subprocess.Popen` with mandatory `shell=False`."""
    _reject_shell_true(shell)
    argv = _validate_argv(cmd)
    kwargs: dict[str, Any] = {
        "shell": False,
        "text": text,
        "start_new_session": start_new_session,
        **extra,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if env is not None:
        kwargs["env"] = dict(env)
    if stdin is not None:
        kwargs["stdin"] = stdin
    if stdout is not None:
        kwargs["stdout"] = stdout
    if stderr is not None:
        kwargs["stderr"] = stderr
    if preexec_fn is not None:
        kwargs["preexec_fn"] = preexec_fn
    return subprocess.Popen(argv, **kwargs)


def run_cmd(
    cmd: Sequence[str],
    *,
    cwd: Optional[str | Path] = None,
    env: Optional[Mapping[str, str]] = None,
    timeout: Optional[float] = None,
    capture_output: bool = False,
    text: bool = True,
    check: bool = False,
    stdin: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    input: Any = None,
    start_new_session: bool = False,
    preexec_fn: Any = None,
    sandbox_opts: Optional[SandboxConfig] = None,
    grace_s: float = 1.0,
    shell: bool = False,
    **extra: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run a command synchronously with mandatory `shell=False`, optional PGID timeout kill, and optional sandbox."""
    _reject_shell_true(shell)
    argv = _validate_argv(cmd)

    # Delegate to macOS Seatbelt sandbox when requested and stdlib subprocess.run isn't monkeypatched.
    if sandbox_opts is not None and subprocess.run is _ORIG_SUBPROCESS_RUN:
        eff_timeout = float(timeout) if timeout is not None else float(sandbox_opts.timeout_s)
        eff_cfg = SandboxConfig(
            job_dir=sandbox_opts.job_dir,
            job_tmp_dir=sandbox_opts.job_tmp_dir,
            repo_root=sandbox_opts.repo_root,
            scans_dir=sandbox_opts.scans_dir,
            active_scan_dir=sandbox_opts.active_scan_dir,
            allow_network=sandbox_opts.allow_network,
            extra_read_deny_paths=sandbox_opts.extra_read_deny_paths,
            extra_write_allow_paths=sandbox_opts.extra_write_allow_paths,
            require_sandbox=sandbox_opts.require_sandbox,
            timeout_s=eff_timeout,
        )
        res = run_in_sandbox(
            argv,
            eff_cfg,
            cwd=Path(cwd) if cwd is not None else None,
            env=env,
        )
        completed = subprocess.CompletedProcess(
            args=argv,
            returncode=res.returncode,
            stdout=res.stdout,
            stderr=res.stderr,
        )
        if check and completed.returncode != 0:
            raise subprocess.CalledProcessError(
                completed.returncode, argv, output=completed.stdout, stderr=completed.stderr
            )
        return completed

    # When isolating a process group with a bounded timeout (and not mocked), ensure the
    # entire process group is terminated cleanly if the timeout expires.
    if (
        start_new_session
        and timeout is not None
        and os.name == "posix"
        and subprocess.run is _ORIG_SUBPROCESS_RUN
    ):
        eff_stdout = subprocess.PIPE if capture_output else stdout
        eff_stderr = subprocess.PIPE if capture_output else stderr
        eff_stdin = subprocess.PIPE if input is not None and stdin is None else stdin
        proc = popen_cmd(
            argv,
            cwd=cwd,
            env=env,
            stdin=eff_stdin,
            stdout=eff_stdout,
            stderr=eff_stderr,
            text=text,
            start_new_session=True,
            preexec_fn=preexec_fn,
            **extra,
        )
        try:
            out, err = proc.communicate(input=input, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            terminate_process_group(proc.pid, grace_s=grace_s)
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
            raise subprocess.TimeoutExpired(
                cmd=argv,
                timeout=timeout,
                output=exc.output,
                stderr=exc.stderr,
            ) from exc
        completed = subprocess.CompletedProcess(
            args=argv,
            returncode=int(proc.returncode if proc.returncode is not None else -1),
            stdout=out,
            stderr=err,
        )
        if check and completed.returncode != 0:
            raise subprocess.CalledProcessError(
                completed.returncode, argv, output=completed.stdout, stderr=completed.stderr
            )
        return completed

    kwargs: dict[str, Any] = {
        "capture_output": capture_output,
        "text": text,
        "check": check,
        "shell": False,
        **extra,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if env is not None:
        kwargs["env"] = dict(env)
    if timeout is not None:
        kwargs["timeout"] = timeout
    if stdin is not None:
        kwargs["stdin"] = stdin
    if stdout is not None and not capture_output:
        kwargs["stdout"] = stdout
    if stderr is not None and not capture_output:
        kwargs["stderr"] = stderr
    if input is not None:
        kwargs["input"] = input
    if start_new_session:
        kwargs["start_new_session"] = True
    if preexec_fn is not None:
        kwargs["preexec_fn"] = preexec_fn
    return subprocess.run(argv, **kwargs)


async def create_async_proc(
    cmd: Sequence[str],
    *,
    cwd: Optional[str | Path] = None,
    env: Optional[Mapping[str, str]] = None,
    stdin: Any = None,
    stdout: Any = asyncio.subprocess.PIPE,
    stderr: Any = asyncio.subprocess.PIPE,
    start_new_session: bool = False,
    limit: Optional[int] = None,
    sandbox_opts: Optional[SandboxConfig] = None,
    shell: bool = False,
) -> asyncio.subprocess.Process:
    """Spawn an asyncio child process via `asyncio.create_subprocess_exec` with mandatory `shell=False`."""
    _reject_shell_true(shell)
    argv = _validate_argv(cmd)

    launch_argv = argv
    eff_env = dict(env) if env is not None else None
    if sandbox_opts is not None and asyncio.create_subprocess_exec is _ORIG_CREATE_SUBPROCESS_EXEC:
        launch_argv = _prepare_async_sandbox_argv(argv, sandbox_opts)
        _, job_tmp_dir, _ = cad_sandbox._validate_sandbox_write_paths(sandbox_opts)
        if eff_env is None:
            eff_env = dict(os.environ)
        eff_env["TMPDIR"] = str(job_tmp_dir)
        eff_env["TEMP"] = str(job_tmp_dir)
        eff_env["TMP"] = str(job_tmp_dir)

    kwargs: dict[str, Any] = {
        "stdout": stdout,
        "stderr": stderr,
    }
    if cwd is not None:
        kwargs["cwd"] = str(cwd)
    if eff_env is not None:
        kwargs["env"] = eff_env
    if stdin is not None:
        kwargs["stdin"] = stdin
    if start_new_session:
        kwargs["start_new_session"] = True
    if limit is not None:
        kwargs["limit"] = limit

    return await asyncio.create_subprocess_exec(*launch_argv, **kwargs)


async def run_async_cmd(
    cmd: Sequence[str],
    *,
    cwd: Optional[str | Path] = None,
    env: Optional[Mapping[str, str]] = None,
    timeout: Optional[float] = None,
    grace_s: float = 2.0,
    start_new_session: bool = True,
    sandbox_opts: Optional[SandboxConfig] = None,
    shell: bool = False,
) -> tuple[int, bytes, bytes]:
    """Run an async command with bounded timeout and process-group teardown on timeout/cancel."""
    proc = await create_async_proc(
        cmd,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=start_new_session and (os.name == "posix"),
        sandbox_opts=sandbox_opts,
        shell=shell,
    )
    try:
        if timeout is not None:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        else:
            stdout_b, stderr_b = await proc.communicate()
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await aterminate_process_group(proc, grace_s=grace_s)
        raise
    return int(proc.returncode if proc.returncode is not None else -1), stdout_b or b"", stderr_b or b""


__all__ = [
    "SandboxConfig",
    "SandboxError",
    "SandboxResult",
    "SandboxTimeoutError",
    "SandboxUnavailableError",
    "aterminate_process_group",
    "build_sbpl_profile",
    "create_async_proc",
    "find_sandbox_exec",
    "popen_cmd",
    "run_async_cmd",
    "run_cmd",
    "run_in_sandbox",
    "should_sandbox_cad_exec",
    "terminate_process_group",
]
