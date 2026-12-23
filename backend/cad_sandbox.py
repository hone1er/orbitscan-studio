# SPDX-License-Identifier: AGPL-3.0-or-later
"""macOS Seatbelt (`sandbox-exec`) execution wrapper for OrbitScan Studio CAD adapters.

Generates strict SBPL profiles isolating CAD script/CLI execution:
- Writes restricted exclusively to `job_dir` and `job_tmp_dir` (plus `/dev/null`, `/dev/zero`, `/dev/dtracehelper`).
- Explicitly denies reading host secrets (`.env`, `.certs/`, `scans/_cad_agent_config.json`,
  `~/.ssh`, `~/.aws`, `~/.config/gcloud`) and sibling scan directories under `SCANS_DIR`.
- Zero network (`(deny network*)`) by default for script adapters; network permitted only when
  `allow_network=True` (CLI agent adapters).
- Process-group isolation (`start_new_session=True`) with whole-process-group kill (`os.killpg`) on timeout.
- Fail-closed when `require_sandbox=True` and `/usr/bin/sandbox-exec` is unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from typing import Dict, Mapping, Optional, Sequence, Tuple


class SandboxError(RuntimeError):
    """Base error for CAD execution sandbox failures."""


class SandboxUnavailableError(SandboxError):
    """Raised when sandboxing is required (`require_sandbox=True`) but `sandbox-exec` is unavailable."""


class SandboxTimeoutError(SandboxError):
    """Raised when a sandboxed subprocess exceeds its timeout and its process group is killed."""


@dataclass(frozen=True)
class SandboxConfig:
    job_dir: Path
    job_tmp_dir: Optional[Path] = None
    repo_root: Optional[Path] = None
    scans_dir: Optional[Path] = None
    active_scan_dir: Optional[Path] = None
    allow_network: bool = False
    extra_read_deny_paths: Tuple[Path, ...] = field(default_factory=tuple)
    extra_write_allow_paths: Tuple[Path, ...] = field(default_factory=tuple)
    require_sandbox: bool = True
    timeout_s: float = 60.0


@dataclass(frozen=True)
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    sandboxed: bool
    profile_path: Optional[Path] = None


def find_sandbox_exec() -> Optional[str]:
    """Locate macOS `sandbox-exec` binary; returns `None` on non-macOS hosts."""
    if sys.platform != "darwin":
        return None
    fixed = Path("/usr/bin/sandbox-exec")
    if fixed.is_file() and os.access(fixed, os.X_OK):
        return str(fixed)
    return shutil.which("sandbox-exec")


def _sbpl_quote(path: Path) -> str:
    """Canonicalize a path (`resolve()`) and escape it safely for an SBPL string literal."""
    resolved = str(Path(path).resolve())
    if any(ch in resolved for ch in ("\x00", "\r", "\n")):
        raise SandboxError("Sandbox path contains forbidden control characters")
    escaped = resolved.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _dedupe_paths(paths: Sequence[Path]) -> list[Path]:
    out: list[Path] = []
    seen: set[str] = set()
    for p in paths:
        rp = Path(p).resolve()
        key = str(rp)
        if key not in seen:
            seen.add(key)
            out.append(rp)
    return out


def build_sbpl_profile(config: SandboxConfig) -> str:
    """Generate a strict macOS Seatbelt SBPL profile for `config`.

    Uses canonical resolved paths (`Path.resolve()`) because macOS Seatbelt matches kernel
    canonical paths (e.g., `/private/tmp/...` rather than `/tmp/...`).
    """
    job_dir = Path(config.job_dir).resolve()
    job_tmp_dir = Path(config.job_tmp_dir).resolve() if config.job_tmp_dir is not None else (job_dir / ".sandbox_tmp").resolve()

    lines: list[str] = [
        "(version 1)",
        "(deny default)",
        "(allow process-exec process-fork signal)",
        "(allow mach-lookup sysctl-read)",
        "(allow file-read*)",
    ]

    # Isolate sibling scan directories under SCANS_DIR while allowing this job's workspace
    if config.scans_dir is not None:
        scans_root = Path(config.scans_dir).resolve()
        lines.append(f"(deny file-read* (subpath {_sbpl_quote(scans_root)}))")
        allowed_scan_reads = [job_dir, job_tmp_dir]
        if config.active_scan_dir is not None:
            active_scan = Path(config.active_scan_dir).resolve()
            if active_scan.is_relative_to(scans_root):
                allowed_scan_reads.append(active_scan)
        for p in _dedupe_paths(allowed_scan_reads):
            lines.append(f"(allow file-read* (subpath {_sbpl_quote(p)}))")
        # Always re-deny _cad_agent_config.json even if under scans_root
        cfg_json = scans_root / "_cad_agent_config.json"
        lines.append(f"(deny file-read* (literal {_sbpl_quote(cfg_json)}))")

    # Explicitly deny sensitive repo and home-directory secret files/directories (last match wins)
    deny_literals: list[Path] = []
    deny_subpaths: list[Path] = []
    if config.repo_root is not None:
        repo = Path(config.repo_root).resolve()
        deny_literals.append(repo / ".env")
        deny_subpaths.append(repo / ".certs")
        deny_literals.append(repo / "scans" / "_cad_agent_config.json")

    home = Path.home().resolve()
    deny_subpaths.extend([home / ".ssh", home / ".aws", home / ".config" / "gcloud"])
    for extra in config.extra_read_deny_paths:
        rp = Path(extra).resolve()
        if rp.is_dir():
            deny_subpaths.append(rp)
        else:
            deny_literals.append(rp)
            deny_subpaths.append(rp)

    for lit in _dedupe_paths(deny_literals):
        lines.append(f"(deny file-read* (literal {_sbpl_quote(lit)}))")
    for sub in _dedupe_paths(deny_subpaths):
        lines.append(f"(deny file-read* (subpath {_sbpl_quote(sub)}))")

    # Strict write allowlist: job_dir + job_tmp_dir + minimal character devices
    write_subpaths = _dedupe_paths([job_dir, job_tmp_dir, *config.extra_write_allow_paths])
    lines.append("(allow file-write*")
    for wp in write_subpaths:
        lines.append(f"  (subpath {_sbpl_quote(wp)})")
    lines.append('  (literal "/dev/null")')
    lines.append('  (literal "/dev/zero")')
    lines.append('  (literal "/dev/dtracehelper"))')

    # Network isolation: zero network for script adapters; allow only when explicitly enabled
    if config.allow_network:
        lines.append("(allow network*)")
    else:
        lines.append("(deny network*)")

    return "\n".join(lines) + "\n"


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    """Terminate and forcefully kill an entire spawned process group."""
    if proc.poll() is not None:
        return
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except OSError:
            proc.terminate()
        try:
            proc.wait(timeout=0.5)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        except OSError:
            proc.kill()
    else:
        proc.kill()


def run_in_sandbox(
    cmd: Sequence[str],
    config: SandboxConfig,
    *,
    cwd: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> SandboxResult:
    """Execute `cmd` inside macOS `sandbox-exec` (or fail closed if `require_sandbox=True` and unavailable)."""
    argv = [str(a) for a in cmd]
    if not argv or not argv[0].strip() or argv[0].startswith("-"):
        raise SandboxError("Invalid sandbox command argv")

    job_dir = Path(config.job_dir).resolve()
    job_tmp_dir = (
        Path(config.job_tmp_dir).resolve()
        if config.job_tmp_dir is not None
        else (job_dir / ".sandbox_tmp").resolve()
    )
    job_dir.mkdir(parents=True, exist_ok=True)
    job_tmp_dir.mkdir(parents=True, exist_ok=True)

    sandbox_bin = find_sandbox_exec()
    if sandbox_bin is None:
        if config.require_sandbox:
            raise SandboxUnavailableError(
                "macOS sandbox-exec is unavailable on this host and require_sandbox=True (failing closed)."
            )
        profile_path: Optional[Path] = None
        launch_argv = argv
        sandboxed = False
    else:
        profile_text = build_sbpl_profile(config)
        profile_path = job_tmp_dir / ".orbitscan_sandbox.sb"
        fd = os.open(str(profile_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(profile_text)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        launch_argv = [sandbox_bin, "-f", str(profile_path), *argv]
        sandboxed = True

    child_env: Dict[str, str] = dict(env if env is not None else os.environ)
    child_env["TMPDIR"] = str(job_tmp_dir)
    child_env["TEMP"] = str(job_tmp_dir)
    child_env["TMP"] = str(job_tmp_dir)

    eff_cwd = str(Path(cwd).resolve() if cwd is not None else job_dir)
    try:
        proc = subprocess.Popen(
            launch_argv,
            cwd=eff_cwd,
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=False,
            start_new_session=(os.name == "posix"),
        )
    except OSError as exc:
        if sandboxed and config.require_sandbox:
            raise SandboxUnavailableError(f"Failed to start sandbox-exec: {exc}") from exc
        raise SandboxError(f"Failed to launch command: {exc}") from exc

    try:
        stdout, stderr = proc.communicate(timeout=float(config.timeout_s))
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=2.0)
        except Exception:
            pass
        raise SandboxTimeoutError(
            f"Sandboxed process timed out after {config.timeout_s:.1f}s and its process group was killed."
        ) from exc
    finally:
        if profile_path is not None:
            try:
                profile_path.unlink(missing_ok=True)
            except OSError:
                pass

    return SandboxResult(
        returncode=int(proc.returncode or 0),
        stdout=stdout or "",
        stderr=stderr or "",
        sandboxed=sandboxed,
        profile_path=None,
    )
