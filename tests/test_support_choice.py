# SPDX-License-Identifier: AGPL-3.0-or-later
"""A part with and without the thing it was standing on: calibration, exchange, and the API behind the card."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import cv2
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend import cad_agent, calibration_mat, mesh_metrology, server, support_choice
from backend.support_choice import (
    PART_STL,
    PICTURE_PNG,
    REPORT_JSON,
    WITH_SUPPORT_STL,
    WITHOUT_SUPPORT_STL,
    choose_version,
)
from tests import under_part_scenes as scenes
from tests.under_part_scenes import block, housing, make_scan, roll

SID = "scan_on_a_roll"
URL = f"/api/sessions/{SID}/under-part"
DOTS = roll(16, 9, dx=-26, dy=-16) + roll(16, 9, dx=26, dy=-16) + roll(16, 9, dx=0, dy=18)


def _raw_on_platter(folder: Path, scan: scenes.Scan) -> Dict[str, Any]:
    """A raw scan on the platter with its built-in markers, as arguments for the calibration."""
    layout = calibration_mat.compute_xl_platter_layout()
    obj = scenes.write_raw_scan(folder, scan, layout, white_markers=True)
    raw_poses, marker_poses = scenes.camera_places(folder)
    return {
        "raw_mesh_path": obj,
        "preset_name": "xl_450",
        "rk_poses_path": raw_poses,
        "frame_aruco_poses": marker_poses,
        "export_alt_formats": False,
    }


def _calibrate(raw: Dict[str, Any], out: Path, **changes: Any) -> Dict[str, Any]:
    report = mesh_metrology.calibrate_and_export_mesh(output_dir=out, **{**raw, **changes})
    assert report["calibrated"] is True
    return report


@pytest.fixture(scope="module")
def raw_roll(tmp_path_factory: pytest.TempPathFactory) -> Dict[str, Any]:
    return _raw_on_platter(tmp_path_factory.mktemp("raw_roll"), make_scan(roll(40, 32), housing(32)))


@pytest.fixture(scope="module")
def finished_roll(raw_roll: Dict[str, Any], tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("finished_roll") / "output"
    _calibrate(raw_roll, out)
    return out


@pytest.fixture
def out(finished_roll: Path, tmp_path: Path) -> Path:
    """The finished scan of a housing on a roll. Studio left out the roll."""
    return Path(shutil.copytree(finished_roll, tmp_path / "output"))


def _report(out: Path) -> Dict[str, Any]:
    return json.loads((out / REPORT_JSON).read_text(encoding="utf-8"))


def _height(path: Path) -> float:
    return float(trimesh.load(str(path), force="mesh").extents[2])


# ── Calibration ──────────────────────────────────────────────────────────────


def test_a_clear_support_is_left_out_and_the_other_version_kept(out: Path) -> None:
    report = _report(out)
    under = report["under_part"]
    assert (under["kind"], under["sure"], under["left_out"], under["decided"]) == ("stand", True, True, False)
    assert under["size_mm"] == pytest.approx([40, 40], abs=3.0) and under["height_mm"] == pytest.approx(32, abs=2.0)
    assert list(report["dimensions_mm"].values()) == pytest.approx([90, 60, 24], abs=0.6)
    assert report["is_watertight"] is True
    assert report["volume_cm3"] == pytest.approx(housing(0).volume() / 1000.0, rel=0.04)

    assert under["other"]["file"] == WITH_SUPPORT_STL
    assert _height(out / WITH_SUPPORT_STL) == pytest.approx(under["other"]["dimensions_mm"]["z"], abs=0.02)
    assert _height(out / WITH_SUPPORT_STL) > 50.0
    assert not (out / WITHOUT_SUPPORT_STL).exists()

    picture = cv2.imread(str(out / under["picture"]), cv2.IMREAD_UNCHANGED)
    assert picture.shape[2] == 4 and set(np.unique(picture[..., 3])) == {0, 255}
    orange = (picture[..., 2].astype(int) - picture[..., 0]) > 90
    assert under["marked_in"] == "orange" and 0.03 < orange.mean() < 0.5


@pytest.mark.parametrize(("choice", "left_out"), [("keep", False), ("remove", True)])
def test_an_earlier_answer_counts_for_the_next_build(raw_roll: Dict[str, Any], tmp_path: Path, choice: str, left_out: bool) -> None:
    report = _calibrate(raw_roll, tmp_path / "out", under_part=choice)
    under = report["under_part"]
    assert (under["left_out"], under["decided"]) == (left_out, True)
    assert (report["dimensions_mm"]["z"] < 25.0) is left_out
    assert under["other"]["file"] == (WITH_SUPPORT_STL if left_out else WITHOUT_SUPPORT_STL)


def test_an_unclear_case_keeps_everything_and_asks(tmp_path: Path) -> None:
    scan = make_scan(DOTS, housing(9), under_rgb=scenes.PUTTY, part_rgb=scenes.YELLOW)
    report = _calibrate(_raw_on_platter(tmp_path / "raw", scan), tmp_path / "out")
    under = report["under_part"]
    assert (under["sure"], under["left_out"], under["decided"]) == (False, False, False)
    assert report["dimensions_mm"]["z"] > 28.0  # the calibration has always cut off what is lowest
    assert list(under["other"]["dimensions_mm"].values()) == pytest.approx([90, 60, 24], abs=0.6)
    assert under["other"]["is_watertight"] is True
    assert support_choice.describe(under).endswith("until you say it isn't part of it.")
    assert "needs to know" in support_choice.note(under)


def test_paper_goes_with_the_platter_and_leaves_no_choice(tmp_path: Path) -> None:
    scan = make_scan(block(150, 110, 0.3), housing(0.3), under_rgb=scenes.PAPER)
    report = _calibrate(_raw_on_platter(tmp_path / "raw", scan), tmp_path / "out")
    under = report["under_part"]
    assert under["kind"] == "sheet" and under["left_out"] is True and under["other"] is None
    assert list(report["dimensions_mm"].values()) == pytest.approx([90, 60, 24], abs=0.7)
    assert not support_choice.has_other_version(report)
    assert support_choice.describe(under) == "Left out what the part was lying on (about 150 × 114 mm, less than 1 mm high)."
    assert support_choice.note(under) == ""
    assert not list((tmp_path / "out").glob("part_with*"))


def test_cardboard_on_the_printed_mat(tmp_path: Path) -> None:
    """It covers most of the part zone there, so the color of the mat has to come from outside of it."""
    scan = make_scan(block(100, 74, 3.5), housing(3.5), platter_radius=130.0, platter_rgb=(225, 225, 225))
    obj = scenes.write_raw_scan(tmp_path / "raw", scan, calibration_mat.compute_mat_layout("standard"), white_markers=False)
    report = _calibrate({"raw_mesh_path": obj, "preset_name": "standard", "export_alt_formats": False}, tmp_path / "out")
    under = report["under_part"]
    assert under["kind"] == "sheet" and under["left_out"] is False
    assert list(under["other"]["dimensions_mm"].values()) == pytest.approx([90, 60, 24], abs=0.7)


def test_nothing_under_the_part_leaves_the_report_empty(tmp_path: Path) -> None:
    raw = _raw_on_platter(tmp_path / "raw", make_scan(None, housing(0)))
    (tmp_path / "out").mkdir()
    for name in (WITH_SUPPORT_STL, WITHOUT_SUPPORT_STL, PICTURE_PNG):
        (tmp_path / "out" / name).write_bytes(b"from an older scan")
    report = _calibrate(raw, tmp_path / "out")
    assert report["under_part"] is None
    assert set(report["under_part_notes"]) == {"sheet", "stand"}
    assert not list((tmp_path / "out").glob("part_with*")) and not (tmp_path / "out" / PICTURE_PNG).exists()


def test_an_error_in_the_search_never_costs_the_scan(
    raw_roll: Dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no idea")

    monkeypatch.setattr(support_choice, "find_under_part", broken)
    report = _calibrate(raw_roll, tmp_path / "out")
    assert report["under_part"] is None
    assert report["under_part_notes"] == {"error": "RuntimeError: no idea"}
    assert _height(tmp_path / "out" / PART_STL) > 50.0


# ── One click exchanges both versions ────────────────────────────────────────


def test_exchange_and_back(out: Path) -> None:
    before, alone = _report(out), (out / PART_STL).read_bytes()

    report = choose_version(out, left_out=False)
    under = report["under_part"]
    assert report == _report(out)
    assert (under["left_out"], under["decided"]) == (False, True)
    assert report["dimensions_mm"] == before["under_part"]["other"]["dimensions_mm"]
    assert report["closure"] == before["under_part"]["other"]["closure"]
    assert report["triangle_count"] == len(trimesh.load(str(out / PART_STL), force="mesh").faces)
    assert under["other"]["dimensions_mm"] == before["dimensions_mm"]
    assert under["other"]["closure"] == before["closure"]
    assert (out / WITHOUT_SUPPORT_STL).read_bytes() == alone and not (out / WITH_SUPPORT_STL).exists()
    assert under["picture"] == PICTURE_PNG and (out / PICTURE_PNG).is_file()

    back = choose_version(out, left_out=True)
    for key in ("dimensions_mm", "volume_cm3", "is_watertight", "closure"):
        assert back[key] == before[key]
    assert (out / WITH_SUPPORT_STL).is_file() and not (out / WITHOUT_SUPPORT_STL).exists()
    assert sorted(p.name for p in out.iterdir() if p.name.startswith(".")) == []


def test_looks_right_changes_no_file(out: Path) -> None:
    files = {p.name: p.read_bytes() for p in out.iterdir() if p.name != REPORT_JSON}
    report = choose_version(out, left_out=True)
    assert report["under_part"]["decided"] is True
    assert {p.name: p.read_bytes() for p in out.iterdir() if p.name != REPORT_JSON} == files


def test_the_other_version_grows_with_a_corrected_scale(out: Path) -> None:
    tall = _report(out)["under_part"]["other"]["dimensions_mm"]["z"]
    mesh_metrology.rescale_session_mesh(out, known_dimension_mm=99.0, axis="x", measured_mm=90.0)
    report = choose_version(out, left_out=False)
    assert report["dimensions_mm"]["z"] == pytest.approx(tall * 1.1, abs=0.03)
    assert _height(out / PART_STL) == pytest.approx(tall * 1.1, abs=0.03)
    assert trimesh.load(str(out / PART_STL), force="mesh").bounds[0][2] == pytest.approx(0.0, abs=1e-4)
    # Other formats exist since the correction, so they follow as well
    assert _height(out / "calibrated_part_mm.obj") == pytest.approx(tall * 1.1, abs=0.03)
    assert choose_version(out, left_out=True)["dimensions_mm"]["z"] == pytest.approx(24.27 * 1.1, abs=0.3)


def test_undoing_a_caliper_correction_never_brings_the_wrong_version_back(out: Path) -> None:
    mesh_metrology.rescale_session_mesh_caliper(out, point_a=[0, 0, 0], point_b=[90, 0, 0], true_distance_mm=91.0)
    choose_version(out, left_out=False)
    with pytest.raises(FileNotFoundError, match="No 2-point caliper"):
        mesh_metrology.undo_caliper_rescale(out)
    assert _height(out / PART_STL) > 50.0


def test_exchange_refuses_links_and_missing_files(out: Path, tmp_path: Path) -> None:
    part = (out / PART_STL).read_bytes()
    elsewhere = tmp_path / "elsewhere.stl"
    shutil.move(out / WITH_SUPPORT_STL, elsewhere)
    with pytest.raises(FileNotFoundError):
        choose_version(out, left_out=False)
    (out / WITH_SUPPORT_STL).symlink_to(elsewhere)
    with pytest.raises(ValueError, match="symlink"):
        choose_version(out, left_out=False)
    assert (out / PART_STL).read_bytes() == part and _report(out)["under_part"]["left_out"] is True


# ── The API behind the card ──────────────────────────────────────────────────


@pytest.fixture
def project(isolate_scans_and_runtime_state: Path, finished_roll: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with the scan on a roll, and everything that was made from it."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    sdir = isolate_scans_and_runtime_state / SID
    shutil.copytree(finished_roll, sdir / "output")
    for name in ("print_ready_cad_mm.stl", "rebuilt_cad_mm.stl"):
        shutil.copy2(finished_roll / PART_STL, sdir / "output" / name)
    data = {
        "id": SID,
        "name": "Housing",
        "created_at": "2026-01-01T00:00:00",
        "frames": [],
        "metrology": _report(finished_roll),
        "cad_cleanup": {"download_url": "x"},
        "cad_rebuild": {"job_id": "done"},
    }
    (sdir / "session.json").write_text(json.dumps(data), encoding="utf-8")
    return sdir


@pytest.fixture
def client(project: Path) -> Any:
    with TestClient(server.app, client=("127.0.0.1", 50000)) as c:
        yield c


def _session(project: Path) -> Dict[str, Any]:
    return json.loads((project / "session.json").read_text(encoding="utf-8"))


def test_put_it_back(client: TestClient, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: List[Dict[str, Any]] = []

    async def record(_sid: str, message: Dict[str, Any]) -> None:
        sent.append(message)

    monkeypatch.setattr(server.hub, "broadcast", record)
    answer = client.post(URL, json={"left_out": False})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["changed"], body["stopped_cad_jobs"]) == (True, 0)
    assert body["metrology"]["dimensions_mm"]["z"] > 50.0
    assert body["metrology"]["printer_fit"] and body["metrology"]["flip_recommendation"]

    data = _session(project)
    assert data["metrology"]["under_part"]["left_out"] is False
    assert data["under_part_choice"] == "keep"
    assert "cad_cleanup" not in data and "cad_rebuild" not in data
    assert not (project / "output" / "rebuilt_cad_mm.stl").exists()
    assert not (project / "output" / "print_ready_cad_mm.stl").exists()
    assert {"metrology_updated", "session_updated"} <= {m["type"] for m in sent}

    assert client.post(URL, json={"left_out": True}).json()["metrology"]["dimensions_mm"]["z"] < 25.0
    assert _session(project)["under_part_choice"] == "remove"


def test_looks_right_keeps_everything_made_from_the_scan(client: TestClient, project: Path) -> None:
    body = client.post(URL, json={"left_out": True}).json()
    assert (body["ok"], body["changed"]) == (True, False)
    data = _session(project)
    assert data["metrology"]["under_part"]["decided"] is True and data["under_part_choice"] == "remove"
    assert data["cad_rebuild"] == {"job_id": "done"} and (project / "output" / "rebuilt_cad_mm.stl").is_file()


def test_a_cad_job_with_the_old_model_is_stopped(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    stopped: List[str] = []

    async def cancel(job_id: str) -> Dict[str, Any]:
        stopped.append(job_id)
        return {}

    monkeypatch.setattr(server, "api_cad_agent_job_cancel", cancel)
    jobs = {"waiting": ("waiting_input", SID), "done": ("completed", SID), "other": ("running", "another_scan")}
    monkeypatch.setattr(cad_agent, "_JOBS", {k: {"id": k, "status": s, "scan_id": sid} for k, (s, sid) in jobs.items()})
    assert client.post(URL, json={"left_out": True}).json()["stopped_cad_jobs"] == 0
    assert client.post(URL, json={"left_out": False}).json()["stopped_cad_jobs"] == 1
    assert stopped == ["waiting"]


@pytest.mark.parametrize("body", [{}, {"left_out": "yes"}, {"left_out": 1}, {"left_out": None}])
def test_an_unclear_answer_is_refused(client: TestClient, body: Dict[str, Any]) -> None:
    assert client.post(URL, json=body).status_code == 400


def test_no_exchange_during_a_build_or_without_a_choice(client: TestClient, project: Path) -> None:
    server.hub.active_jobs[SID] = {"status": "running"}
    try:
        assert client.post(URL, json={"left_out": False}).status_code == 409
    finally:
        server.hub.active_jobs.pop(SID, None)
    assert _height(project / "output" / PART_STL) < 25.0

    data = _session(project)
    data["metrology"]["under_part"]["other"] = None
    (project / "session.json").write_text(json.dumps(data), encoding="utf-8")
    assert client.post(URL, json={"left_out": False}).status_code == 404


def test_an_imported_model_forgets_both_versions(client: TestClient, project: Path) -> None:
    box = trimesh.creation.box((30, 20, 10)).export(file_type="stl")
    answer = client.post(f"/api/sessions/{SID}/import-mesh", files={"file": ("box.stl", box, "model/stl")})
    assert answer.status_code == 200, answer.text
    assert not (project / "output" / WITH_SUPPORT_STL).exists() and not (project / "output" / PICTURE_PNG).exists()
    assert not support_choice.has_other_version(_session(project)["metrology"])


def test_a_new_scan_in_the_same_project_forgets_the_answer(client: TestClient, project: Path) -> None:
    client.post(URL, json={"left_out": False})
    assert _session(project)["under_part_choice"] == "keep"
    assert client.delete(f"/api/sessions/{SID}/frames").status_code == 200
    assert "under_part_choice" not in _session(project)
    assert not list((project / "output").glob("part_with*"))
