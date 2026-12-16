# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared test setup."""

import os
from pathlib import Path

import pytest

# Never pop real macOS Notification Center alerts during unit tests
os.environ.setdefault("ORBITSCAN_SKIP_OSASCRIPT", "1")

import backend.server as server


@pytest.fixture(autouse=True)
def no_open_project(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with no project open, and the developer's own open project stays as it is."""
    workspace: Path = tmp_path_factory.mktemp("workspace") / "_workspace.json"
    monkeypatch.setattr(server, "_workspace_path", lambda: workspace)
