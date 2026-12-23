# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for informational build-plate fit, scale-aware CAD QA/endpoints, and fast OSMB viewport meshes."""

from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path
import struct
import subprocess
import sys

from fastapi.testclient import TestClient
import numpy as np
import pytest
import trimesh

from backend import cad_agent, server
from backend.auth_matrix import audit_app_route_coverage
from backend.cad_agent.prompts import infer_requested_output_scale, parse_output_scale
from backend.mcp_mesh_tools import (
    _uniform_scale_mesh_copy,
    compare_cad_to_scan,
    compute_cad_deviation_mesh,
    qa_printability,
    render_comparison_views,
)
from backend.mesh_preview import OSMB_HEADER_STRUCT, OSMB_MAGIC, _decimate_indexed_mesh, build_or_load_viewport_mesh

ROOT = Path(__file__).resolve().parents[1]


def _make_box_stl(path: Path, extents: tuple[float, float, float]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=extents)
    mesh.apply_translation([0.0, 0.0, extents[2] * 0.5])
    mesh.export(str(path), file_type="stl")
    return path


def _make_session_with_cad(scans_dir: Path, session_id: str, job_id: str, extents=(100.0, 60.0, 40.0)):
    sdir = scans_dir / session_id
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    job_dir.mkdir(parents=True, exist_ok=True)

    scan_stl = _make_box_stl(out_dir / "calibrated_part_mm.stl", extents)
    cad_stl = _make_box_stl(job_dir / "rebuilt_cad_mm.stl", extents)
    out_cad = _make_box_stl(out_dir / "rebuilt_cad_mm.stl", extents)
    mesh_3mf = trimesh.load(str(cad_stl), force="mesh")
    mesh_3mf.export(str(job_dir / "rebuilt_cad_mm.3mf"), file_type="3mf")

    session_data = {
        "id": session_id,
        "name": "Scale Test Part",
        "capture_mode": "single",
        "mat_preset": "compact_190",
        "frames": [],
        "metrology": {
            "calibrated": True,
            "dimensions_mm": {"x": extents[0], "y": extents[1], "z": extents[2]},
        },
        "cad_rebuild": {
            "job_id": job_id,
            "part_name": "Scale Test Part",
            "cad_adapter": "solidcraft",
            "stl_filename": "rebuilt_cad_mm.stl",
            "stl_url": f"/api/sessions/{session_id}/artifacts/rebuilt_cad_mm.stl",
            "promoted": True,
            "grade": "PASS",
            "dimensions_mm": {"x": extents[0], "y": extents[1], "z": extents[2]},
            "output_scale": 1.0,
        },
    }
    (sdir / "session.json").write_text(json.dumps(session_data, indent=2), encoding="utf-8")

    job_state = {
        "id": job_id,
        "scan_id": session_id,
        "part_name": "Scale Test Part",
        "status": "completed",
        "stage": "done",
        "progress": 1.0,
        "ai_provider": "google_gemini",
        "model": "gemini-4-neon",
        "cad_adapter": "solidcraft",
        "require_review": False,
        "output_scale": 1.0,
        "promoted": True,
        "can_undo_scale": False,
        "rebuilt_stl_url": f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.stl",
        "log": [],
        "artifacts": [{"name": "rebuilt_cad_mm.stl", "url": f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.stl"}],
        "printability": {"extents_mm": {"x": extents[0], "y": extents[1], "z": extents[2]}, "watertight": True, "printable": True},
        "deviation": {"grade": "PASS", "p95_mm": 0.0},
    }
    (job_dir / "job_state.json").write_text(json.dumps(job_state, indent=2), encoding="utf-8")
    cad_agent._JOBS[job_id] = job_state
    return sdir, out_dir, job_dir, scan_stl, cad_stl, out_cad


def test_oversized_watertight_part_stays_printable_and_promotes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans_dir = tmp_path / "scans"
    sdir, out_dir, job_dir, scan_stl, cad_stl, _ = _make_session_with_cad(
        scans_dir, "scan_oversized_01", "cad_oversized_01", extents=(450.0, 200.0, 180.0)
    )
    qa = qa_printability(str(cad_stl), printer_id="bambu_a1_mini")
    assert qa["watertight"] is True
    assert qa["fits_build_plate"] is False
    assert qa["requires_multi_part_split"] is True
    assert qa["printable"] is True
    assert any("Multi-part print:" in w for w in qa["warnings"])

    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent.runners, "SCANS_DIR", scans_dir)
    job = {
        "id": "cad_oversized_01",
        "scan_id": "scan_oversized_01",
        "part_name": "Taillight",
        "cad_adapter": "solidcraft",
        "require_review": False,
        "output_scale": 1.0,
        "log": [],
        "artifacts": [],
    }
    cad_agent._JOBS[job["id"]] = job
    asyncio.run(
        cad_agent._finalize_rebuilt_cad_job(
            job=job,
            job_id=job["id"],
            scan_id=job["scan_id"],
            sdir=sdir,
            out_dir=out_dir,
            job_dir=job_dir,
            mesh_path=scan_stl,
            rebuilt_stl=cad_stl,
            part_name="Taillight",
            cad_adapter="solidcraft",
        )
    )
    assert job["status"] == "completed"
    assert job["promoted"] is True
    assert job["printability"]["fits_build_plate"] is False
    assert job["printability"]["printable"] is True
    assert any("split" in w.lower() for w in (job["dfam_summary"] or {}).get("warnings", []))


def test_non_watertight_part_still_fails_qa(tmp_path: Path) -> None:
    bad_stl = tmp_path / "open_shell.stl"
    mesh = trimesh.creation.box(extents=(40.0, 40.0, 40.0))
    mesh.update_faces(np.arange(len(mesh.faces) - 1))  # drop one face to open shell
    mesh.export(str(bad_stl), file_type="stl")
    qa = qa_printability(str(bad_stl), printer_id="bambu_h2d_h2c")
    assert qa["watertight"] is False
    assert qa["printable"] is False


def test_compare_deviation_and_render_with_expected_scale_half(tmp_path: Path) -> None:
    scan_stl = _make_box_stl(tmp_path / "scan.stl", (120.0, 80.0, 40.0))
    half_mesh = _uniform_scale_mesh_copy(trimesh.load(str(scan_stl), force="mesh"), 0.5)
    cad_stl = tmp_path / "cad_half.stl"
    half_mesh.export(str(cad_stl), file_type="stl")

    # Without expected_scale, 50%-scaled CAD fails comparison against full scan
    dev_unscaled = compare_cad_to_scan(str(scan_stl), str(cad_stl), sample_count=2000)
    assert dev_unscaled["grade"] == "FAIL"

    # With expected_scale=0.5, exact 50%-scaled CAD passes cleanly!
    dev_scaled = compare_cad_to_scan(str(scan_stl), str(cad_stl), sample_count=2000, expected_scale=0.5)
    assert dev_scaled["grade"] == "PASS"
    assert dev_scaled["expected_scale"] == pytest.approx(0.5, abs=1e-4)
    assert dev_scaled["p95_mm"] < 0.05

    # Deviation mesh with expected_scale=0.5 also yields near-zero signed deviations
    meta, _, vals_bytes = compute_cad_deviation_mesh(str(scan_stl), str(cad_stl), expected_scale=0.5)
    assert meta["expected_scale"] == pytest.approx(0.5, abs=1e-4)
    assert meta["p95_mm"] < 0.05
    vals = np.frombuffer(vals_bytes, dtype="<f4")
    assert float(np.max(np.abs(vals))) < 0.05

    # Comparison render accepts expected_scale without error
    out_png = tmp_path / "cmp_half.png"
    res = render_comparison_views(str(scan_stl), str(cad_stl), str(out_png), expected_scale=0.5)
    assert Path(res["png_path"]).is_file()
    assert Path(res["png_path"]).stat().st_size > 1000


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Please scale down the final product by 50%", 0.5),
        ("reduce by 20% for a test print", 0.8),
        ("scale to 75%", 0.75),
        ("make it 50% size", 0.5),
        ("scale up by 25%", 1.25),
        ("scale to 0.5x", 0.5),
        ("2x scale", 2.0),
        ("scale factor 0.6", 0.6),
        ("Print half size", 0.5),
        ("quarter scale model", 0.25),
        ("double size replica", 2.0),
        ("Keep wall thickness 2.4 mm and add M4 holes", None),
    ],
)
def test_infer_requested_output_scale(text: str, expected: float | None) -> None:
    got = infer_requested_output_scale(text)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected, abs=1e-4)


def test_parse_output_scale_validation() -> None:
    assert parse_output_scale(0.5) == 0.5
    assert parse_output_scale(raw_percent=50) == 0.5
    with pytest.raises(ValueError):
        parse_output_scale(0.01)
    with pytest.raises(ValueError):
        parse_output_scale(50.0)
    with pytest.raises(ValueError):
        parse_output_scale(True)
    with pytest.raises(ValueError):
        parse_output_scale(0.5, raw_percent=50)


def test_cad_job_scale_and_undo_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans_dir = tmp_path / "scans"
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent.routes, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent.store, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent.runners, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    sdir, out_dir, job_dir, _, _, _ = _make_session_with_cad(
        scans_dir, "scan_scale_api", "cad_scale_api", extents=(120.0, 80.0, 40.0)
    )
    client = TestClient(server.app, client=("127.0.0.1", 50000))

    # 1. Scale down to 50%
    r = client.post("/api/cad-agent/jobs/cad_scale_api/scale", json={"scale_percent": 50})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True
    assert d["output_scale"] == pytest.approx(0.5, abs=1e-4)
    assert d["dimensions_mm"]["x"] == pytest.approx(60.0, abs=0.1)
    assert d["dimensions_mm"]["y"] == pytest.approx(40.0, abs=0.1)
    assert d["dimensions_mm"]["z"] == pytest.approx(20.0, abs=0.1)
    assert d["can_undo_scale"] is True
    assert d["job"]["deviation"]["grade"] == "PASS"
    assert d["job"]["promoted"] is True

    # 2. Target longest side = 90 mm (always scales from pristine backup, no compounding drift!)
    r2 = client.post(
        "/api/cad-agent/jobs/cad_scale_api/scale",
        json={"target_axis": "longest", "target_mm": 90.0},
    )
    assert r2.status_code == 200, r2.text
    d2 = r2.json()
    assert d2["output_scale"] == pytest.approx(0.75, abs=1e-4)
    assert d2["dimensions_mm"]["x"] == pytest.approx(90.0, abs=0.1)

    # 3. Reject out-of-range scale
    r_bad = client.post("/api/cad-agent/jobs/cad_scale_api/scale", json={"scale_factor": 0.01})
    assert r_bad.status_code == 400

    # 4. Reject symlinked rebuilt_cad_mm.stl
    real_stl = job_dir / "rebuilt_cad_mm.stl"
    moved_stl = tmp_path / "external.stl"
    moved_stl.write_bytes(real_stl.read_bytes())
    real_stl.unlink()
    real_stl.symlink_to(moved_stl)
    r_sym = client.post("/api/cad-agent/jobs/cad_scale_api/scale", json={"scale_percent": 50})
    assert r_sym.status_code == 400
    real_stl.unlink()
    real_stl.write_bytes(moved_stl.read_bytes())

    # 5. Undo restores pristine 100% dimensions
    r_undo = client.post("/api/cad-agent/jobs/cad_scale_api/scale/undo", json={})
    assert r_undo.status_code == 200, r_undo.text
    du = r_undo.json()
    assert du["output_scale"] == pytest.approx(1.0, abs=1e-4)
    assert du["dimensions_mm"]["x"] == pytest.approx(120.0, abs=0.1)
    assert du["can_undo_scale"] is False

    # 6. Reject 409 while running
    js_path = job_dir / "job_state.json"
    js_obj = json.loads(js_path.read_text(encoding="utf-8"))
    js_obj["status"] = "running"
    js_path.write_text(json.dumps(js_obj), encoding="utf-8")
    cad_agent.store._JOBS["cad_scale_api"]["status"] = "running"
    r_busy = client.post("/api/cad-agent/jobs/cad_scale_api/scale", json={"scale_percent": 50})
    assert r_busy.status_code == 409
    assert (sdir / "session.json").is_file()
    assert (out_dir / "rebuilt_cad_mm.stl").is_file()


def test_viewport_mesh_osmb_gzip_etag_decimation_and_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans_dir = tmp_path / "scans"
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent.routes, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(cad_agent.store, "SCANS_DIR", scans_dir)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    _, out_dir, job_dir, scan_stl, _, _ = _make_session_with_cad(
        scans_dir, "scan_vp_01", "cad_vp_01", extents=(80.0, 50.0, 30.0)
    )
    client = TestClient(server.app, client=("127.0.0.1", 50000))

    # Session & CAD job viewport-mesh endpoints serve valid gzipped OSMB
    for url in (
        "/api/sessions/scan_vp_01/viewport-mesh/calibrated_part_mm.stl",
        "/api/cad-agent/jobs/cad_vp_01/viewport-mesh/rebuilt_cad_mm.stl",
    ):
        resp = client.get(url, headers={"Accept-Encoding": "gzip"})
        assert resp.status_code == 200, f"{url}: {resp.text}"
        assert resp.headers.get("etag")
        assert resp.headers.get("x-content-type-options") == "nosniff"
        raw = resp.content  # TestClient auto-decompresses gzip responses
        magic, v_cnt, f_cnt, min_x, min_y, min_z, max_x, max_y, max_z = OSMB_HEADER_STRUCT.unpack_from(raw, 0)
        assert magic == OSMB_MAGIC
        assert v_cnt > 0 and f_cnt > 0
        assert len(raw) == 36 + 12 * v_cnt + 12 * f_cnt
        assert max_x - min_x == pytest.approx(80.0, abs=0.05)
        assert max_y - min_y == pytest.approx(50.0, abs=0.05)
        assert max_z - min_z == pytest.approx(30.0, abs=0.05)

        # Conditional 304 Not Modified
        etag = resp.headers["etag"]
        resp_304 = client.get(url, headers={"If-None-Match": etag})
        assert resp_304.status_code == 304

    # Non-STL rejected
    assert client.get("/api/sessions/scan_vp_01/viewport-mesh/mesh_analysis.json").status_code == 400
    assert client.get("/api/cad-agent/jobs/cad_vp_01/viewport-mesh/job_state.json").status_code == 400

    # Symlink rejected
    sym_stl = out_dir / "sym.stl"
    sym_stl.symlink_to(scan_stl)
    assert client.get("/api/sessions/scan_vp_01/viewport-mesh/sym.stl").status_code == 400

    # Decimation caps high-poly meshes cleanly while preserving original bounds
    hi_stl = tmp_path / "hipoly.stl"
    sphere = trimesh.creation.icosphere(subdivisions=4)  # 5,120 faces
    sphere.export(str(hi_stl), file_type="stl")
    res_hi = build_or_load_viewport_mesh(hi_stl, tmp_path / "cache", max_faces=1000)
    assert res_hi.orig_faces == 5120
    assert res_hi.preview_faces <= 1000
    assert res_hi.decimated is True
    raw_hi = gzip.decompress(res_hi.gz_bytes)
    magic, vc, fc, *_ = struct.unpack_from("<4sII6f", raw_hi, 0)
    assert magic == OSMB_MAGIC and vc > 0 and fc == res_hi.preview_faces

    # Second call hits disk cache
    res_hit = build_or_load_viewport_mesh(hi_stl, tmp_path / "cache", max_faces=1000)
    assert res_hit.cache_hit is True
    assert res_hit.etag == res_hi.etag

    # Auth matrix has 0 missing / 0 orphan routes
    reg_count, missing, orphans = audit_app_route_coverage(server.app)
    assert reg_count > 100
    assert missing == [], f"Missing auth policies: {missing}"
    assert orphans == [], f"Orphan auth policies: {orphans}"
    assert (job_dir / "rebuilt_cad_mm.stl").is_file()


def test_viewport_decimation_keeps_the_shape_and_open_edges() -> None:
    ball = trimesh.creation.icosphere(subdivisions=5, radius=40.0)  # 20,480 faces
    ball.vertices += ball.vertex_normals * np.sin(ball.vertices[:, :1] / 3.0)
    verts, faces, decimated = _decimate_indexed_mesh(ball.vertices, ball.faces, 5000)
    small = trimesh.Trimesh(verts, faces, process=False)
    assert decimated and len(faces) <= 5000
    assert small.volume == pytest.approx(ball.volume, rel=0.005)  # also negative if the triangles were turned inside out
    assert np.allclose(small.bounds, ball.bounds, atol=0.25)

    bowl = ball.slice_plane([0, 0, 0], [0, 0, -1])
    verts, faces, decimated = _decimate_indexed_mesh(bowl.vertices, bowl.faces, 3000)
    assert decimated and len(faces) <= 3000
    assert trimesh.Trimesh(verts, faces, process=False).bounds[1][2] == pytest.approx(0.0, abs=1e-3)


def test_viewport_decimation_does_not_load_pymeshlab_into_the_server() -> None:
    code = (
        "import sys, trimesh; from backend.mesh_preview import _decimate_indexed_mesh as d; "
        "s = trimesh.creation.icosphere(subdivisions=4); r = d(s.vertices, s.faces, 1000); "
        "print(r[2], len(r[1]) <= 1000, 'pymeshlab' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["True", "True", "False"]
