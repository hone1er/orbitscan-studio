# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for version parity checker, safe RackMac deploy script, and CI workflow."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

from tools.check_version_parity import check_version_parity

REPO_ROOT = Path(__file__).resolve().parent.parent
PARITY_SCRIPT = REPO_ROOT / "tools" / "check_version_parity.py"
DEPLOY_SCRIPT = REPO_ROOT / "tools" / "service" / "deploy_rackmac.sh"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _write_synthetic_repo(
    root: Path,
    *,
    pyproject_ver: str = "0.3.0",
    backend_ver: str = "0.3.0",
    fw_path: str | None = "firmware/esp32_orbitscan_rig/src/main.cpp",
    fw_ver: str | None = "0.3.0",
) -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "orbitscan-studio"\nversion = "{pyproject_ver}"\n',
        encoding="utf-8",
    )
    (root / "backend").mkdir(parents=True, exist_ok=True)
    (root / "backend" / "server.py").write_text(
        f'APP_VERSION = "{backend_ver}"\n',
        encoding="utf-8",
    )
    if fw_path is not None and fw_ver is not None:
        target = root / fw_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f'#ifndef ORBITSCAN_FW_VERSION\n#define ORBITSCAN_FW_VERSION "{fw_ver}"\n#endif\n',
            encoding="utf-8",
        )


def test_version_parity_passes_on_real_repo() -> None:
    ok, versions, errors = check_version_parity(REPO_ROOT)
    assert ok is True, f"Unexpected version parity errors: {errors}"
    assert "pyproject.toml" in versions
    assert "backend/server.py" in versions
    assert len(set(versions.values())) == 1

    proc = subprocess.run(
        [sys.executable, str(PARITY_SCRIPT), "--root", str(REPO_ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK: Version parity passed" in proc.stdout


def test_version_parity_fails_on_mismatch_with_clear_diff(tmp_path: Path) -> None:
    _write_synthetic_repo(tmp_path, pyproject_ver="0.3.0", backend_ver="0.2.0", fw_ver="0.3.0")

    proc = subprocess.run(
        [sys.executable, str(PARITY_SCRIPT), "--root", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "Version mismatch detected" in proc.stderr
    assert "pyproject.toml: 0.3.0" in proc.stderr
    assert "!= backend/server.py: 0.2.0" in proc.stderr


def test_version_parity_supports_modularized_firmware_config_h(tmp_path: Path) -> None:
    # main.cpp modularized without macro; version lives in src/config.h
    _write_synthetic_repo(
        tmp_path,
        pyproject_ver="0.3.0",
        backend_ver="0.3.0",
        fw_path="firmware/esp32_orbitscan_rig/src/config.h",
        fw_ver="0.3.0",
    )
    (tmp_path / "firmware/esp32_orbitscan_rig/src/main.cpp").write_text(
        '#include "config.h"\nvoid setup() {}\n',
        encoding="utf-8",
    )
    ok, versions, errors = check_version_parity(tmp_path)
    assert ok is True, errors
    assert versions["firmware/esp32_orbitscan_rig/src/config.h"] == "0.3.0"

    # Mismatch inside config.h must fail
    (tmp_path / "firmware/esp32_orbitscan_rig/src/config.h").write_text(
        '#define ORBITSCAN_FW_VERSION "0.2.9"\n',
        encoding="utf-8",
    )
    ok2, _versions2, errors2 = check_version_parity(tmp_path)
    assert ok2 is False
    assert any("0.2.9" in e for e in errors2)


def test_version_parity_skips_missing_firmware_gracefully(tmp_path: Path) -> None:
    _write_synthetic_repo(tmp_path, pyproject_ver="0.3.0", backend_ver="0.3.0", fw_path=None, fw_ver=None)
    ok, versions, errors = check_version_parity(tmp_path)
    assert ok is True, errors
    assert set(versions.keys()) == {"pyproject.toml", "backend/server.py"}


def test_deploy_rackmac_script_syntax_permissions_and_hygiene() -> None:
    assert DEPLOY_SCRIPT.is_file()
    assert os.access(DEPLOY_SCRIPT, os.X_OK), "deploy_rackmac.sh must be executable"

    text = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    assert "SPDX-License-Identifier: AGPL-3.0-or-later" in text
    assert "set -euo pipefail" in text
    assert "swift-engine/.build/release/orbitscan-engine" in text
    assert "swift build -c release" in text
    # Zero hardcoded personal home directories or private LAN IPs
    pat_home = re.compile(r"/" + r"Users/[A-Za-z0-9._-]+/")
    assert pat_home.search(text) is None
    assert re.search(r"\b192\.168\.\d+\.\d+\b", text) is None
    assert re.search(r"\b100\.\d+\.\d+\.\d+\b", text) is None

    proc = subprocess.run(["bash", "-n", str(DEPLOY_SCRIPT)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr

    help_proc = subprocess.run([str(DEPLOY_SCRIPT), "--help"], capture_output=True, text=True, check=False)
    assert help_proc.returncode == 0, help_proc.stderr
    for flag in ("--repo-dir", "--port", "--force", "--target-sha", "--dry-run"):
        assert flag in help_proc.stdout

    # --skip-drain-check must fail without --force
    bad_proc = subprocess.run(
        [str(DEPLOY_SCRIPT), "--skip-drain-check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_proc.returncode == 2
    assert "--force" in bad_proc.stderr


def test_deploy_rackmac_dry_run_and_dirty_tree_guard(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "CI"], cwd=repo, check=True)
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    # Dry run on a clean repo with an unused high port succeeds cleanly
    dry = subprocess.run(
        [str(DEPLOY_SCRIPT), "--repo-dir", str(repo), "--port", "59991", "--dry-run"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry.returncode == 0, dry.stderr
    assert "[DRY-RUN] Git working tree: clean" in dry.stdout
    assert "Planned steps:" in dry.stdout

    # Dirty working tree must be rejected in non-dry-run mode
    (repo / "README.md").write_text("# dirty\n", encoding="utf-8")
    dirty = subprocess.run(
        [str(DEPLOY_SCRIPT), "--repo-dir", str(repo), "--port", "59991", "--force", "--skip-drain-check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert dirty.returncode == 1
    assert "dirty" in dirty.stderr.lower()


def test_ci_workflow_yaml_and_upgraded_gates() -> None:
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict)
    assert "jobs" in data
    jobs = data["jobs"]
    assert "test-and-lint" in jobs
    assert "pii-and-secret-hygiene" in jobs

    # No deprecated Node 20 action pins remain
    for old_ref in (
        "actions/checkout@v4",
        "actions/setup-python@v5",
        "actions/setup-node@v4",
        'node-version: "20"',
    ):
        assert old_ref not in raw, f"Deprecated pin still present in ci.yml: {old_ref}"

    test_steps = jobs["test-and-lint"]["steps"]
    uses_list = [s.get("uses", "") for s in test_steps if isinstance(s, dict)]
    assert "actions/checkout@v7" in uses_list
    assert "actions/setup-python@v7" in uses_list
    assert "actions/setup-node@v7" in uses_list

    runs_blob = "\n".join(str(s.get("run", "")) for s in test_steps if isinstance(s, dict))
    assert "python3 tools/check_version_parity.py" in runs_blob
    assert '".mjs"' in runs_blob
    assert "frontend/assets" in runs_blob
    assert '"vendor" in asset.parts' in runs_blob
