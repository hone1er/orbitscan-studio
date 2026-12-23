# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests and real macOS Seatbelt (`sandbox-exec`) spike proofs for `backend/cad_sandbox.py`."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import sys
import threading

import pytest

import backend.cad_sandbox as cad_sandbox

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_sbpl_profile_generation_contains_strict_denies_and_write_bounds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    scans = repo / "scans"
    job_dir = scans / "scan_active" / "cad_job" / "job_1"
    job_dir.mkdir(parents=True)

    cfg = cad_sandbox.SandboxConfig(
        job_dir=job_dir,
        repo_root=repo,
        scans_dir=scans,
        active_scan_dir=scans / "scan_active",
        allow_network=False,
    )
    sbpl = cad_sandbox.build_sbpl_profile(cfg)
    assert "(deny default)" in sbpl
    assert "(deny network*)" in sbpl
    assert str((repo / ".env").resolve()) in sbpl
    assert str((repo / ".certs").resolve()) in sbpl
    assert str((scans / "_cad_agent_config.json").resolve()) in sbpl
    assert str((repo / "scans" / "_paired_devices.json").resolve()) in sbpl
    assert str((repo / "scans" / "_notifier_config.json").resolve()) in sbpl
    assert str((Path.home() / ".ssh").resolve()) in sbpl
    assert str((Path.home() / ".aws").resolve()) in sbpl
    assert str((Path.home() / ".config" / "gcloud").resolve()) in sbpl
    assert f'(subpath "{job_dir.resolve()}")' in sbpl

    cfg_net = cad_sandbox.SandboxConfig(job_dir=job_dir, allow_network=True)
    assert "(allow network*)" in cad_sandbox.build_sbpl_profile(cfg_net)


def test_sandbox_fails_closed_when_required_and_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cad_sandbox, "find_sandbox_exec", lambda: None)
    cfg = cad_sandbox.SandboxConfig(job_dir=tmp_path / "job", require_sandbox=True)
    with pytest.raises(cad_sandbox.SandboxUnavailableError):
        cad_sandbox.run_in_sandbox([sys.executable, "-c", "print('hi')"], cfg)


def test_sandbox_rejects_symlinked_writable_dirs_and_never_clobbers_sb_symlink(tmp_path: Path) -> None:
    """Rejects symlinks on job_dir, job_tmp_dir, default .sandbox_tmp, and extra_write_allow_paths,
    and never touches/clobbers a pre-existing symlink at job_tmp_dir/.orbitscan_sandbox.sb.
    """
    outside = tmp_path / "outside_target"
    outside.mkdir()
    real_job = tmp_path / "real_job"
    real_job.mkdir()

    # 1. Symlinked job_dir
    sym_job = tmp_path / "sym_job"
    sym_job.symlink_to(outside)
    with pytest.raises(cad_sandbox.SandboxError, match="symlinked job_dir"):
        cad_sandbox.build_sbpl_profile(cad_sandbox.SandboxConfig(job_dir=sym_job))
    with pytest.raises(cad_sandbox.SandboxError, match="symlinked job_dir"):
        cad_sandbox.run_in_sandbox(
            [sys.executable, "-c", "print('no')"],
            cad_sandbox.SandboxConfig(job_dir=sym_job, require_sandbox=False),
        )

    # 2. Symlinked explicit job_tmp_dir
    sym_tmp = tmp_path / "sym_tmp"
    sym_tmp.symlink_to(outside)
    with pytest.raises(cad_sandbox.SandboxError, match="symlinked job_tmp_dir"):
        cad_sandbox.build_sbpl_profile(cad_sandbox.SandboxConfig(job_dir=real_job, job_tmp_dir=sym_tmp))
    with pytest.raises(cad_sandbox.SandboxError, match="symlinked job_tmp_dir"):
        cad_sandbox.run_in_sandbox(
            [sys.executable, "-c", "print('no')"],
            cad_sandbox.SandboxConfig(job_dir=real_job, job_tmp_dir=sym_tmp, require_sandbox=False),
        )

    # 3. Symlinked default job_dir/.sandbox_tmp
    job_with_sym_default = tmp_path / "job_sym_default_tmp"
    job_with_sym_default.mkdir()
    (job_with_sym_default / ".sandbox_tmp").symlink_to(outside)
    with pytest.raises(cad_sandbox.SandboxError, match="symlinked default job_tmp_dir"):
        cad_sandbox.build_sbpl_profile(cad_sandbox.SandboxConfig(job_dir=job_with_sym_default))

    # 4. Symlinked extra_write_allow_paths
    sym_extra = tmp_path / "sym_extra"
    sym_extra.symlink_to(outside)
    with pytest.raises(cad_sandbox.SandboxError, match="symlinked extra_write_allow_path"):
        cad_sandbox.build_sbpl_profile(
            cad_sandbox.SandboxConfig(job_dir=real_job, extra_write_allow_paths=(sym_extra,))
        )

    # 5. Pre-existing symlink at job_tmp_dir/.orbitscan_sandbox.sb is NOT clobbered (profile passed inline via -p)
    clean_job = tmp_path / "clean_job"
    clean_tmp = tmp_path / "clean_tmp"
    clean_job.mkdir()
    clean_tmp.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("UNTOUCHED_SECRET", encoding="utf-8")
    planted_link = clean_tmp / ".orbitscan_sandbox.sb"
    planted_link.symlink_to(victim)

    res = cad_sandbox.run_in_sandbox(
        [sys.executable, "-c", "print('ok')"],
        cad_sandbox.SandboxConfig(
            job_dir=clean_job,
            job_tmp_dir=clean_tmp,
            allow_network=False,
            require_sandbox=(sys.platform == "darwin"),
            timeout_s=10.0,
        ),
    )
    assert res.returncode == 0
    assert "ok" in res.stdout
    assert victim.read_text(encoding="utf-8") == "UNTOUCHED_SECRET"
    assert planted_link.is_symlink()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt (sandbox-exec) kernel enforcement test")
def test_macos_sandbox_enforces_write_bounds_secret_read_denies_and_no_network(tmp_path: Path) -> None:
    """Real kernel-enforced macOS sandbox-exec proof:
    - CAN write inside job_dir
    - CANNOT write outside job_dir
    - CANNOT read .env, .certs/, scans/_cad_agent_config.json, sibling scan dirs, or extra denied secret fixture
    - CANNOT open outbound TCP network when allow_network=False
    """
    repo = tmp_path / "repo"
    scans = repo / "scans"
    job_dir = scans / "scan_a" / "cad_job" / "job_1"
    sibling_dir = scans / "scan_b"
    outside_dir = tmp_path / "outside"
    fake_ssh_dir = tmp_path / "fake_ssh"
    for d in (job_dir, sibling_dir, outside_dir, repo / ".certs", fake_ssh_dir):
        d.mkdir(parents=True, exist_ok=True)

    env_file = repo / ".env"
    env_file.write_text("ORBITSCAN_API_TOKEN=top-secret-env\n", encoding="utf-8")
    cert_key = repo / ".certs" / "server.key"
    cert_key.write_text("PRIVATE KEY DATA\n", encoding="utf-8")
    cad_cfg = scans / "_cad_agent_config.json"
    cad_cfg.write_text('{"api_key": "sk-secret"}', encoding="utf-8")
    sibling_secret = sibling_dir / "session.json"
    sibling_secret.write_text('{"name": "Sibling Secret"}', encoding="utf-8")
    ssh_key = fake_ssh_dir / "id_ed25519"
    ssh_key.write_text("SSH PRIVATE KEY\n", encoding="utf-8")

    # Spin up a tiny local TCP listener to prove allow_network=False blocks even loopback sockets
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv_port = srv.getsockname()[1]

    def _accept_once() -> None:
        srv.settimeout(3.0)
        try:
            conn, _ = srv.accept()
            conn.close()
        except OSError:
            pass

    t = threading.Thread(target=_accept_once, daemon=True)
    t.start()

    probe_script = (
        "import pathlib, socket, sys\n"
        f"job_out = pathlib.Path({str((job_dir / 'ok.txt').resolve())!r})\n"
        "job_out.write_text('allowed', encoding='utf-8')\n"
        "assert job_out.read_text(encoding='utf-8') == 'allowed'\n"
        f"for p in ({str(env_file.resolve())!r}, {str(cert_key.resolve())!r}, "
        f"{str(cad_cfg.resolve())!r}, {str(sibling_secret.resolve())!r}, {str(ssh_key.resolve())!r}):\n"
        "    try:\n"
        "        pathlib.Path(p).read_text(encoding='utf-8')\n"
        "        raise SystemExit(f'READ_LEAK:{p}')\n"
        "    except PermissionError:\n"
        "        pass\n"
        f"outside_f = pathlib.Path({str((outside_dir / 'escape.txt').resolve())!r})\n"
        "try:\n"
        "    outside_f.write_text('escaped', encoding='utf-8')\n"
        "    raise SystemExit('WRITE_LEAK')\n"
        "except PermissionError:\n"
        "    pass\n"
        "try:\n"
        f"    s = socket.create_connection(('127.0.0.1', {srv_port}), timeout=1.0)\n"
        "    s.close()\n"
        "    raise SystemExit('NET_LEAK')\n"
        "except PermissionError:\n"
        "    pass\n"
        "print('SANDBOX_VERIFIED')\n"
    )

    cfg = cad_sandbox.SandboxConfig(
        job_dir=job_dir,
        repo_root=repo,
        scans_dir=scans,
        active_scan_dir=scans / "scan_a",
        extra_read_deny_paths=(fake_ssh_dir,),
        allow_network=False,
        require_sandbox=True,
        timeout_s=15.0,
    )
    try:
        res = cad_sandbox.run_in_sandbox([sys.executable, "-c", probe_script], cfg)
    finally:
        srv.close()

    assert res.sandboxed is True
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "SANDBOX_VERIFIED" in res.stdout
    assert (job_dir / "ok.txt").read_text(encoding="utf-8") == "allowed"
    assert not (outside_dir / "escape.txt").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt timeout process-group kill test")
def test_macos_sandbox_timeout_kills_process_group(tmp_path: Path) -> None:
    job_dir = tmp_path / "job_timeout"
    job_dir.mkdir()
    pid_file = job_dir / "child.pid"
    script = (
        "import pathlib, subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"pathlib.Path({str(pid_file.resolve())!r}).write_text(str(child.pid), encoding='utf-8')\n"
        "time.sleep(30)\n"
    )
    cfg = cad_sandbox.SandboxConfig(job_dir=job_dir, allow_network=False, require_sandbox=True, timeout_s=0.6)
    with pytest.raises(cad_sandbox.SandboxTimeoutError):
        cad_sandbox.run_in_sandbox([sys.executable, "-c", script], cfg)

    if pid_file.is_file():
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        # Give kernel a brief moment to reap the killed child process
        alive = True
        for _ in range(10):
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            import time

            time.sleep(0.05)
        assert alive is False, f"Grandchild pid {child_pid} survived process-group kill!"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS SolidCraft headless sandbox spike")
def test_macos_sandbox_solidcraft_headless_stl_and_step_export(tmp_path: Path) -> None:
    """Real spike: proves headless SolidCraft CLI evaluates B-Rep solid.box and exports STL+STEP inside strict Seatbelt."""
    sc_wrapper = REPO_ROOT / "bin" / "solidcraft"
    sc_bin = Path(os.environ.get("ORBITSCAN_SOLIDCRAFT_BIN") or "/Applications/SolidCraft.app/Contents/MacOS/SolidCraft")
    if not (sc_wrapper.is_file() and sc_bin.is_file() and os.access(sc_bin, os.X_OK)):
        pytest.skip("SolidCraft CLI binary not installed on this host")

    job_dir = (tmp_path / "sc_job").resolve()
    job_dir.mkdir(parents=True)
    script_path = job_dir / "part.json"
    script_path.write_text('[{"command": "solid.box", "params": {"length": 20, "width": 20, "height": 10}}]\n', encoding="utf-8")
    out_stl = job_dir / "out.stl"
    out_step = job_dir / "out.step"
    out_json = job_dir / "out.json"

    cfg = cad_sandbox.SandboxConfig(
        job_dir=job_dir,
        repo_root=REPO_ROOT,
        allow_network=False,
        require_sandbox=True,
        timeout_s=20.0,
    )
    res = cad_sandbox.run_in_sandbox(
        [str(sc_wrapper), "run", str(script_path), "--out", str(out_stl), "--out", str(out_step), "--json-out", str(out_json)],
        cfg,
    )
    assert res.sandboxed is True
    assert res.returncode == 0, f"SolidCraft failed inside sandbox: stdout={res.stdout!r} stderr={res.stderr!r}"
    assert out_stl.is_file() and out_stl.stat().st_size > 100
    assert out_step.is_file() and out_step.stat().st_size > 100
    assert out_json.is_file() and out_json.stat().st_size > 20
