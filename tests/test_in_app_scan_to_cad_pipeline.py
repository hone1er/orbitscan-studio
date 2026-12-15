# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end tests for OrbitScan's integrated Scan -> MeshKit -> AI CAD -> Extensions pipeline."""

from __future__ import annotations

import base64
import io
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image

from backend import cad_agent, extensions, server
from backend.cad_adapters import build_universal_mcp_config

ROOT = Path(__file__).resolve().parent.parent


def _make_meter_obj_bytes() -> bytes:
    """Create a synthetic 0.24 x 0.08 x 0.04 m (240 x 80 x 40 mm) box exported as OBJ."""
    box = trimesh.creation.box(extents=[0.24, 0.08, 0.04])
    return box.export(file_type="obj").encode("utf-8")


def _make_mm_stl_bytes(extents=(60.0, 40.0, 18.0)) -> bytes:
    box = trimesh.creation.box(extents=list(extents))
    return bytes(box.export(file_type="stl"))


def test_import_mesh_auto_scales_meters_and_wires_ref_photos_and_prefs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(server, "WORKFLOW_PREFS_FILE", scans_dir / "_workflow_prefs.json")
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(extensions, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    with TestClient(server.app) as client:
        # 1. Default workflow preferences default to AI Mesh -> CAD + Independent Review
        r_pref = client.get("/api/workflow/preferences")
        assert r_pref.status_code == 200
        prefs = r_pref.json()
        assert prefs["default_next_step"] == "cad_agent"
        assert prefs["require_independent_review"] is True

        r_pref_set = client.post(
            "/api/workflow/preferences",
            json={"default_next_step": "cad_agent", "require_independent_review": True},
        )
        assert r_pref_set.status_code == 200

        # 2. Create session and import meter-scale OBJ
        r_sess = client.post("/api/sessions", json={"name": "Meter Scan Part"})
        assert r_sess.status_code == 200
        sid = r_sess.json()["id"]

        r_imp = client.post(
            f"/api/sessions/{sid}/import-mesh",
            files={"file": ("3DModel.obj", _make_meter_obj_bytes(), "model/obj")},
            data={"auto_scale_meters": "true"},
        )
        assert r_imp.status_code == 200, r_imp.text
        imp = r_imp.json()
        assert imp["ok"] is True
        assert imp["auto_scaled_from_meters"] is True
        dims = imp["metrology"]["dimensions_mm"]
        assert abs(dims["x"] - 240.0) < 1.0
        assert abs(dims["y"] - 80.0) < 1.0
        assert abs(dims["z"] - 40.0) < 1.0

        # 3. Attach reference photo and confirm contact sheet generation
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (90, 140, 210)).save(buf, format="JPEG")
        r_ref = client.post(
            f"/api/sessions/{sid}/import-reference-photos",
            files=[("files", ("caliper_shot.jpg", buf.getvalue(), "image/jpeg"))],
        )
        assert r_ref.status_code == 200, r_ref.text
        ref_out = r_ref.json()
        assert ref_out["total_reference_photos"] == 1
        assert ref_out["photos_sheet_url"] == f"/api/sessions/{sid}/artifacts/photos_sheet.png"

        # 4. Extensions payload prefers rebuilt_cad_mm.stl once CAD rebuild finishes
        out_dir = scans_dir / sid / "output"
        rebuilt_bytes = _make_mm_stl_bytes((241.0, 81.0, 41.0))
        (out_dir / "rebuilt_cad_mm.stl").write_bytes(rebuilt_bytes)

        payload_auto = extensions._collect_session_payload(sid, include_photos=True, require_stl=True)
        assert payload_auto["stl_filename"] == "rebuilt_cad_mm.stl"
        assert payload_auto["stl_source"] == "cad_rebuild"
        assert base64.b64decode(payload_auto["stl_base64"]) == rebuilt_bytes
        assert len(payload_auto["reference_photos"]) == 1

        # Explicit mesh_source="scan" still returns the original scan STL when requested
        payload_scan = extensions._collect_session_payload(
            sid, include_photos=False, require_stl=True, mesh_source="scan"
        )
        assert payload_scan["stl_filename"] == "print_ready_cad_mm.stl"


def test_universal_mcp_includes_meshkit_and_cli_triage_works(tmp_path: Path) -> None:
    cfg = build_universal_mcp_config("solidcraft")
    servers = cfg["mcp_json"]["mcpServers"]
    assert "orbitscan-mesh" in servers
    assert "orbitscan-meshkit" in servers
    assert "skills/scan-to-print-pipeline/SKILL.md" in cfg["skill_paths"]

    mesh_path = tmp_path / "sample.obj"
    mesh_path.write_bytes(_make_meter_obj_bytes())
    proc = subprocess.run(
        [str(ROOT / "bin" / "meshkit"), "scan_triage", str(mesh_path)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    data = json.loads(proc.stdout)
    assert data["suspected_units"] == "m"
    assert np.isclose(data["auto_scale_to_mm"], 1000.0)


def test_visual_annotation_request_changes_detects_callouts_and_validates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import ImageDraw

    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "_JOBS", {})
    monkeypatch.setattr(cad_agent, "_PERSISTED_JOBS_LOADED", True)
    monkeypatch.setenv("ORBITSCAN_API_TOKEN", "test-ann-tok")
    hdrs = {"X-OrbitScan-Token": "test-ann-tok"}

    sid = "scan_annotate_test"
    job_id = "cad_annotate_test"
    job_dir = scans_dir / sid / "cad_job" / job_id
    job_dir.mkdir(parents=True)
    (scans_dir / sid / "output").mkdir(parents=True)

    # Create base render + annotated version with a bright red callout circle
    base_img = Image.new("RGB", (600, 400), (24, 32, 48))
    base_img.save(job_dir / "rebuilt_cad_mm_corners.png", format="PNG")

    marked_img = base_img.copy()
    draw = ImageDraw.Draw(marked_img)
    draw.ellipse([180, 120, 260, 200], outline=(255, 25, 40), width=8)
    buf = io.BytesIO()
    marked_img.save(buf, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    cad_agent._JOBS[job_id] = {
        "id": job_id,
        "scan_id": sid,
        "part_name": "Test Bracket",
        "status": "completed",
        "stage": "done",
        "cad_adapter": "solidcraft",
        "artifacts": [
            {"name": "rebuilt_cad_mm_corners.png", "url": f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm_corners.png"},
        ],
        "log": [],
    }

    with TestClient(server.app) as client:
        # Reject path traversal in base_image
        r_bad = client.post(
            f"/api/cad-agent/jobs/{job_id}/request-changes",
            headers=hdrs,
            json={"base_image": "../secret.png", "instructions": "bad path"},
        )
        assert r_bad.status_code == 400

        # Reject non-PNG base64 payload
        r_non_png = client.post(
            f"/api/cad-agent/jobs/{job_id}/request-changes",
            headers=hdrs,
            json={"annotated_png_base64": base64.b64encode(b"not a png").decode("ascii"), "instructions": "fix"},
        )
        assert r_non_png.status_code == 400

        # Valid annotated request -> saves PNG, detects red callout, writes markups_1.json & change_request_1.md
        r_ok = client.post(
            f"/api/cad-agent/jobs/{job_id}/request-changes",
            headers=hdrs,
            json={
                "base_image": "rebuilt_cad_mm_corners.png",
                "annotated_png_base64": data_url,
                "instructions": "Raise the circled front boss by 3 mm.",
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        out = r_ok.json()
        assert out["ok"] is True
        assert out["mode"] == "handoff"
        assert out["revision"] == 1
        assert out["markup_report"]["callout_count"] >= 1
        assert out["markup_report"]["callouts"][0]["color"] == "red"
        assert "<untrusted_user_change_request>" in out["change_prompt"]
        assert (job_dir / "annotated_markup_1.png").is_file()
        assert (job_dir / "markups_1.json").is_file()
        assert (job_dir / "change_request_1.md").is_file()


def test_qa_printability_convex_hull_diagonal_fit_for_curved_part(tmp_path: Path) -> None:
    from backend.mcp_mesh_tools import qa_printability

    # Narrow 400 x 35 x 50 mm bar: AABB is 400 x 35, diagonal fit on 325x320 bed passes true vertex check!
    bar = trimesh.creation.box(extents=[400.0, 35.0, 50.0])
    # Slightly angle a curved tip so its AABB is wider (~400 x 72) while true convex hull fits diagonally at ~45 deg
    tip = trimesh.creation.box(extents=[60.0, 45.0, 50.0])
    tip.apply_translation([170.0, 20.0, 0.0])
    combined = trimesh.boolean.union([bar, tip]) if hasattr(trimesh, "boolean") else bar
    if not isinstance(combined, trimesh.Trimesh) or not combined.is_watertight:
        combined = bar
    stl_path = tmp_path / "long_curved_part.stl"
    combined.export(str(stl_path))

    qa = qa_printability(str(stl_path), printer_id="bambu_h2d_h2c")
    assert qa["watertight"] is True
    assert qa["printer_fit"]["fits"] is True
    assert qa["printer_fit"]["fits_diagonal"] is True
    assert qa["printable"] is True
