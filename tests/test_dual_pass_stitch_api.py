# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stitched top and bottom scan can be undone, and the stitch gets the merge and scale options it was asked for."""

import json
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest
import trimesh
from fastapi.testclient import TestClient

import backend.server as server

TOP, BOTTOM = "scan_top", "scan_bottom"
CALIBRATED = {"calibrated": True, "dimensions_mm": {"x": 10, "y": 10, "z": 10}}
GUESSED = {"calibrated": False, "calibration_method": "handheld", "dimensions_mm": {"x": 10, "y": 10, "z": 10}}


def _project(scans: Path, sid: str, metrology: Dict[str, Any], **fields: Any) -> Path:
    out = scans / sid / "output"
    out.mkdir(parents=True, exist_ok=True)
    session = {"id": sid, "name": sid, "created_at": "2026-12-21T08:00:00", "frames": [], "metrology": metrology, **fields}
    (scans / sid / "session.json").write_text(json.dumps(session))
    trimesh.creation.box((10, 10, 10)).export(out / "calibrated_part_mm.stl")
    return out


def _session(scans: Path, sid: str = TOP) -> Dict[str, Any]:
    return json.loads((scans / sid / "session.json").read_text())


@pytest.fixture
def scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    return tmp_path


@pytest.fixture
def client(scans: Path) -> Iterator[TestClient]:
    with TestClient(server.app, client=("127.0.0.1", 50000)) as c:
        yield c


@pytest.fixture
def stitches(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    """Record each stitch request and write a stand-in result, so these tests don't depend on the stitcher itself."""
    calls: List[Dict[str, Any]] = []

    def fake_stitch(pass_a: Path, pass_b: Path, out: Path, **options: Any) -> Dict[str, Any]:
        calls.append({"pass_a": Path(pass_a), "pass_b": Path(pass_b), **options})
        trimesh.creation.box((10, 10, 20)).export(out)
        return {"ok": True}

    monkeypatch.setattr(server, "stitch_dual_pass_meshes", fake_stitch)
    return calls


def _stitch(client: TestClient, **body: Any):
    return client.post(f"/api/sessions/{TOP}/stitch-flip", json={"flip_session_id": BOTTOM, **body})


def _undo(client: TestClient):
    return client.delete(f"/api/sessions/{TOP}/stitch-flip")


def test_undo_stitch_goes_back_to_the_top_pass(scans: Path, client: TestClient, stitches: List[Dict[str, Any]]) -> None:
    out = _project(scans, TOP, CALIBRATED)
    _project(scans, BOTTOM, CALIBRATED)
    scan = (out / "calibrated_part_mm.stl").read_bytes()
    assert _stitch(client).status_code == 200
    assert "dual_pass_stitch" in _session(scans)
    assert client.get(f"/api/sessions/{TOP}/handoff").json()["best_stl"]["filename"] == "stitched_full_360_mm.stl"

    for _ in range(2):  # a second undo does no harm
        r = _undo(client)
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True and r.json()["reverted"] is True
        assert r.json()["pipeline_handoff"]["best_stl"]["filename"] == "calibrated_part_mm.stl"
    assert not (out / "stitched_full_360_mm.stl").exists()
    assert "dual_pass_stitch" not in _session(scans)
    assert (out / "calibrated_part_mm.stl").read_bytes() == scan
    assert (scans / BOTTOM / "output" / "calibrated_part_mm.stl").is_file()
    assert client.delete("/api/sessions/no_such_scan/stitch-flip").status_code == 404


def test_undo_never_follows_a_link(scans: Path, client: TestClient) -> None:
    out = _project(scans, TOP, CALIBRATED, dual_pass_stitch={"ok": True})
    (out / "stitched_full_360_mm.stl").symlink_to(out / "calibrated_part_mm.stl")
    assert _undo(client).status_code == 400
    assert (out / "calibrated_part_mm.stl").is_file() and "dual_pass_stitch" in _session(scans)

    elsewhere = scans / "elsewhere"
    out.rename(elsewhere)
    (scans / TOP / "output").symlink_to(elsewhere, target_is_directory=True)
    assert _undo(client).status_code == 400
    assert (elsewhere / "calibrated_part_mm.stl").is_file() and (elsewhere / "stitched_full_360_mm.stl").is_symlink()


@pytest.mark.parametrize(("top", "bottom", "expected"), [
    (CALIBRATED, CALIBRATED, False), (CALIBRATED, GUESSED, True), (GUESSED, CALIBRATED, True), ({}, {}, True),
])
def test_scale_is_only_corrected_when_a_pass_was_not_measured(
    scans: Path, client: TestClient, stitches: List[Dict[str, Any]], top: Dict, bottom: Dict, expected: bool
) -> None:
    _project(scans, TOP, top)
    _project(scans, BOTTOM, bottom)
    assert _stitch(client).status_code == 200
    assert _stitch(client, allow_scale=None).status_code == 200
    assert [c["allow_scale"] for c in stitches] == [expected, expected]


def test_options_are_passed_to_the_stitch(scans: Path, client: TestClient, stitches: List[Dict[str, Any]]) -> None:
    _project(scans, TOP, CALIBRATED)
    _project(scans, BOTTOM, CALIBRATED)
    cases: List[Tuple[Dict[str, Any], Dict[str, Any]]] = [
        ({}, {"merge_mode": "auto", "allow_scale": False, "flip_pass_b": True}),
        ({"merge_mode": "poisson", "allow_scale": True}, {"merge_mode": "poisson", "allow_scale": True, "flip_pass_b": True}),
        ({"merge_mode": "union", "flip_pass_b": False}, {"merge_mode": "union", "allow_scale": False, "flip_pass_b": False}),
    ]
    for body, expected in cases:
        assert _stitch(client, **body).status_code == 200
        assert {k: stitches[-1][k] for k in expected} == expected
    assert stitches[0]["pass_a"] == scans / TOP / "output" / "calibrated_part_mm.stl"
    assert stitches[0]["pass_b"] == scans / BOTTOM / "output" / "calibrated_part_mm.stl"


@pytest.mark.parametrize("body", [
    {"merge_mode": "magic"}, {"merge_mode": "AUTO"}, {"merge_mode": None}, {"merge_mode": ["auto"]},
    {"allow_scale": "true"}, {"allow_scale": 1}, {"allow_scale": 0}, {"flip_pass_b": "false"},
])
def test_bad_options_are_refused(scans: Path, client: TestClient, stitches: List[Dict[str, Any]], body: Dict) -> None:
    _project(scans, TOP, CALIBRATED)
    _project(scans, BOTTOM, CALIBRATED)
    r = _stitch(client, **body)
    assert r.status_code == 400, r.text
    assert stitches == [] and not (scans / TOP / "output" / "stitched_full_360_mm.stl").exists()
