# SPDX-License-Identifier: AGPL-3.0-or-later
"""Printing a scan opens the right file, at the right size, and only for someone sitting at the Mac."""

import json
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest
import trimesh
from fastapi.testclient import TestClient

import backend.cad_agent as cad_agent
import backend.print_kits as print_kits
import backend.server as server

SID = "scan_print_test"
SCAN = {"calibrated": True, "calibration_method": "handheld_known_dimension", "dimensions_mm": {"x": 10, "y": 10, "z": 10}}


@pytest.fixture
def scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(print_kits, "detect_local_slicers", lambda: [
        {"id": "bambu_studio", "name": "Bambu Studio", "installed": True, "path": "/Applications/BambuStudio.app"}
    ])
    return tmp_path


@pytest.fixture
def local(scans: Path) -> Iterator[TestClient]:
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        yield client


def _project(scans: Path, **fields: Any) -> Path:
    out = scans / SID / "output"
    out.mkdir(parents=True, exist_ok=True)
    data: Dict[str, Any] = {"id": SID, "name": "House", "created_at": "2026-12-16T08:00:00", "frames": [], **fields}
    (scans / SID / "session.json").write_text(json.dumps(data))
    return out


def _box(path: Path) -> None:
    trimesh.creation.box((10, 10, 10)).export(path)


def _open(client: TestClient):
    return client.post(f"/api/sessions/{SID}/open-in-slicer", json={"slicer": "auto"})


def test_opens_the_scan(scans: Path, local: TestClient) -> None:
    _box(_project(scans, metrology=SCAN) / "calibrated_part_mm.stl")
    res = _open(local)
    assert res.status_code == 200, res.text
    assert (res.json()["filename"], res.json()["slicer"]) == ("House_calibrated_part_mm.stl", "Bambu Studio")


def test_failed_cad_is_never_printed_and_an_accepted_change_is(scans: Path, local: TestClient) -> None:
    out = _project(scans, metrology=SCAN, cad_rebuild={"promoted": False, "grade": "FAIL", "stl_url": "x"})
    _box(out / "calibrated_part_mm.stl")
    _box(out / "rebuilt_cad_mm.stl")
    assert _open(local).json()["filename"] == "House_calibrated_part_mm.stl"

    # A change the user asked for differs from the scan on purpose, so its grade can be FAIL.
    _project(scans, metrology=SCAN, cad_rebuild={"promoted": True, "grade": "FAIL", "stl_url": "x"})
    assert _open(local).json()["filename"] == "House_rebuilt_cad_mm.stl"


def test_a_scan_without_real_size_is_refused(scans: Path, local: TestClient) -> None:
    _box(_project(scans, metrology={**SCAN, "calibrated": False, "calibration_method": "handheld"}) / "calibrated_part_mm.stl")
    res = _open(local)
    assert res.status_code == 409 and "known dimension" in res.json()["detail"]


def test_refuses_no_model_symlinks_and_other_devices(scans: Path, local: TestClient) -> None:
    out = _project(scans, metrology=SCAN)
    assert _open(local).status_code == 404

    secret = scans / "secret.stl"
    _box(secret)
    (out / "calibrated_part_mm.stl").symlink_to(secret)
    assert _open(local).status_code == 400

    if not cad_agent.get_api_token():
        with TestClient(server.app, client=("192.168.1.20", 50000)) as phone:
            assert _open(phone).status_code == 403


def test_authenticated_remote_client_downloads_instead_of_launching(
    scans: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _box(_project(scans, metrology=SCAN) / "calibrated_part_mm.stl")
    launched: list[str] = []
    monkeypatch.setattr(server, "launch_3mf_in_slicer", lambda p, slicer_id="auto": launched.append(str(p)) or {"launched": True})
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "test-slicer-tok")
    monkeypatch.setattr(cad_agent, "get_api_token", lambda: "test-slicer-tok")
    with TestClient(server.app, client=("192.168.1.20", 50000)) as remote:
        res = remote.post(
            f"/api/sessions/{SID}/open-in-slicer",
            json={"slicer": "auto"},
            headers={"Authorization": "Bearer test-slicer-tok"},
        )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["launched"] is False
    assert body["reason"] == "remote_client"
    assert body["stl_url"] == f"/api/sessions/{SID}/artifacts/calibrated_part_mm.stl"
    assert launched == []
