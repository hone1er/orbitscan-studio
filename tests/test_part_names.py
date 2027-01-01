# SPDX-License-Identifier: AGPL-3.0-or-later
"""Files that leave Studio carry the part's name, with `_` where the user typed spaces."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
import pytest

from backend import extensions, server
from backend.part_names import part_slug, with_part_name


@pytest.mark.parametrize(("typed", "slug"), [
    ("Hobbit horn cover", "Hobbit_horn_cover"),
    ("  Bracket / left (v1.2) ", "Bracket_left_v1_2"),
    ("Abdeckung für Tür", "Abdeckung_fur_Tur"),
    ("../../evil\r\nname", "evil_name"),
    ("部品", ""),
    (None, ""),
    ("x" * 200, "x" * 60),
])
def test_part_slug(typed: object, slug: str) -> None:
    assert part_slug(typed) == slug


def test_with_part_name() -> None:
    assert with_part_name("rebuilt_cad_mm.step", "Horn cover") == "Horn_cover_rebuilt_cad_mm.step"
    assert with_part_name("horn_cover_print_ready.3mf", "Horn cover") == "horn_cover_print_ready.3mf"  # never twice
    assert with_part_name("calibrated_part_mm.stl", "Part") == "Part_calibrated_part_mm.stl"
    assert with_part_name("calibrated_part_mm.mtl", "Horn cover") == "calibrated_part_mm.mtl"  # the .obj points to it
    assert with_part_name("mcp.json", "Horn cover") == "mcp.json"
    assert with_part_name("part.stl", "") == "part.stl"


def test_downloads_and_project_zip_carry_the_part_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(extensions, "SCANS_DIR", tmp_path)
    out = tmp_path / "scan_a" / "output"
    out.mkdir(parents=True)
    (tmp_path / "scan_a" / "session.json").write_text(json.dumps({"id": "scan_a", "name": "Horn cover", "frames": []}))
    (tmp_path / "scan_a" / "extension_jobs.json").write_text(json.dumps({"cost-estimator": ["job_1"]}))
    for name in ("rebuilt_cad_mm.step", "calibrated_part_mm.obj", "calibrated_part_mm.mtl", "preview.png"):
        (out / name).write_bytes(b"data")
    with TestClient(server.app, client=("127.0.0.1", 50000)) as client:
        def sent_as(name: str) -> str:
            return client.get(f"/api/sessions/scan_a/artifacts/{name}").headers["content-disposition"]

        assert sent_as("rebuilt_cad_mm.step") == 'attachment; filename="Horn_cover_rebuilt_cad_mm.step"'
        assert sent_as("preview.png?inline=1") == 'inline; filename="preview.png"'
        packed = zipfile.ZipFile(io.BytesIO(client.get("/api/sessions/scan_a/export-zip").content)).namelist()
    assert {"mesh/Horn_cover_rebuilt_cad_mm.step", "mesh/Horn_cover_calibrated_part_mm.obj", "mesh/calibrated_part_mm.mtl"} <= set(packed)
    assert extensions._project_name_for_job("cost-estimator", "job_1") == "Horn cover"
    assert extensions._project_name_for_job("cost-estimator", "job_2") == ""
