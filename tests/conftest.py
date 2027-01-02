# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared hermetic test setup isolating SCANS_DIR, runtime state, and host side effects."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

# Safe non-intrusive host defaults before any backend module is imported.
os.environ.setdefault("ORBITSCAN_SKIP_OSASCRIPT", "1")
os.environ.setdefault("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")
os.environ.setdefault("ORBITSCAN_DISABLE_BG_LOOPS", "1")

# Redirect module-level SCANS_DIR away from the repo's live scans/ directory
# before pytest collects test modules (some import `from backend.server import SCANS_DIR`).
_SESSION_SCANS_DIR = Path(tempfile.mkdtemp(prefix="orbitscan-pytest-scans-"))
atexit.register(shutil.rmtree, _SESSION_SCANS_DIR, ignore_errors=True)

import backend.cad_agent as cad_agent  # noqa: E402
import backend.extensions as extensions  # noqa: E402
from backend.hardware_lease import HardwareLeaseManager  # noqa: E402
import backend.notifier as notifier  # noqa: E402
import backend.pipelines as pipelines  # noqa: E402
import backend.printer_profiles as printer_profiles  # noqa: E402
import backend.rig_controller as rig_controller  # noqa: E402
import backend.server as server  # noqa: E402

_SCANS_DIR_MODULES = (
    server,
    cad_agent,
    extensions,
    pipelines,
    notifier,
    printer_profiles,
)

for _mod in _SCANS_DIR_MODULES:
    _mod.SCANS_DIR = _SESSION_SCANS_DIR
server.WORKFLOW_PREFS_FILE = _SESSION_SCANS_DIR / "_workflow_prefs.json"


@pytest.fixture(autouse=True)
def isolate_scans_and_runtime_state(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Isolate SCANS_DIR, workspace/prefs, caches, and host side-effect env vars per test.

    Runs before test-local fixtures and test bodies so tests that explicitly
    monkeypatch `SCANS_DIR` or env vars (e.g. `ORBITSCAN_SKIP_OSASCRIPT`) cleanly
    override these defaults without ever touching the repository's live `scans/`.
    """
    scans_dir = tmp_path_factory.mktemp("scans")

    monkeypatch.setenv("ORBITSCAN_SKIP_OSASCRIPT", "1")
    monkeypatch.setenv("ORBITSCAN_SKIP_SLICER_LAUNCH", "1")
    monkeypatch.setenv("ORBITSCAN_DISABLE_BG_LOOPS", "1")
    # Clear any host ORBITSCAN_SCANS_DIR so mcp_mesh_tools follows cad_agent.SCANS_DIR
    # (both our isolated scans_dir and any test-local monkeypatch of cad_agent.SCANS_DIR).
    monkeypatch.delenv("ORBITSCAN_SCANS_DIR", raising=False)

    for mod in _SCANS_DIR_MODULES:
        monkeypatch.setattr(mod, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")

    # Standalone RigController() instances without custom getters must also stay inside scans_dir.
    monkeypatch.setattr(
        rig_controller.RigController,
        "_names_path",
        lambda self: (
            self._names_path_getter()
            if self._names_path_getter is not None
            else scans_dir / "_rig_names.json"
        ),
    )
    monkeypatch.setattr(
        rig_controller.RigController,
        "_state_path",
        lambda self: (
            self._state_path_getter()
            if self._state_path_getter is not None
            else scans_dir / "_rig_state.json"
        ),
    )

    # Keep test modules that did `from backend.server import SCANS_DIR` at import time
    # pointing at the exact same per-test isolated directory.
    test_mod = getattr(request, "module", None)
    if test_mod is not None and isinstance(getattr(test_mod, "SCANS_DIR", None), Path):
        monkeypatch.setattr(test_mod, "SCANS_DIR", scans_dir)

    # Reset mutable in-memory runtime caches so tests cannot bleed state into each other.
    monkeypatch.setattr(cad_agent, "_JOBS", {})
    monkeypatch.setattr(cad_agent, "_JOB_TASKS", {})
    monkeypatch.setattr(cad_agent, "_ACTIVE_JOB_TASK", None)
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", False)
    monkeypatch.setattr(cad_agent, "_MODEL_CATALOG_CACHE", {})
    monkeypatch.setattr(cad_agent, "_PUBLIC_CATALOG_CACHE", {})
    monkeypatch.setattr(pipelines, "_RUNS", {})
    monkeypatch.setattr(pipelines, "_RUN_TASKS", {})
    monkeypatch.setattr(notifier, "_WATCHER_SEEN", {})
    monkeypatch.setattr(notifier, "_WATCHER_INITIALIZED", False)
    monkeypatch.setattr(
        server.hub,
        "hardware_lease",
        HardwareLeaseManager(broadcaster=server.hub._broadcast_hardware_lease),
    )
    monkeypatch.setattr(server.hub, "auto_scans", {})
    monkeypatch.setattr(server.hub, "auto_scan_tasks", {})

    return scans_dir
