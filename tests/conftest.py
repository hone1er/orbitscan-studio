# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared test setup."""

from pathlib import Path

import pytest

import backend.server as server


@pytest.fixture(autouse=True)
def no_open_project(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with no project open, and the developer's own open project stays as it is."""
    workspace: Path = tmp_path_factory.mktemp("workspace") / "_workspace.json"
    monkeypatch.setattr(server, "_workspace_path", lambda: workspace)
