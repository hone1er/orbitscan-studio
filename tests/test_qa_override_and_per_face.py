# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for explicit User QA Deviation Gate Override and ICP-aligned rich per-face diagnostics."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

import backend.auth_matrix as auth_matrix
import backend.cad_agent as cad_agent
import backend.cad_agent.runners as cad_runners
import backend.cad_agent.store as cad_store
import backend.cad_detail_vision as cad_detail_vision
import backend.server as server_mod


def _write_box_stl(path: Path, extents: tuple[float, float, float] = (30.0, 24.0, 18.0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    mesh = trimesh.creation.box(extents=extents)
    mesh.export(str(path))
    return path


def _make_job(
    scans_dir: Path,
    scan_id: str,
    job_id: str,
    *,
    status: str = "failed",
    promoted: bool = False,
    grade: str = "FAIL",
    p95_mm: float = 6.84,
    median_mm: float = 1.42,
    watertight: bool = True,
    printable: bool = True,
    with_step: bool = False,
    with_3mf: bool = False,
    triggered_by_autopilot: bool = False,
) -> tuple[Path, Path]:
    sdir = scans_dir / scan_id
    out_dir = sdir / "output"
    job_dir = sdir / "cad_job" / job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    job_dir.mkdir(parents=True, exist_ok=True)
    _write_box_stl(job_dir / "rebuilt_cad_mm.stl")
    if with_step:
        (job_dir / "rebuilt_cad_mm.step").write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    if with_3mf:
        (job_dir / "rebuilt_cad_mm.3mf").write_bytes(b"PK\x03\x04dummy-3mf")
    job_state: Dict[str, Any] = {
        "id": job_id,
        "scan_id": scan_id,
        "part_name": "Complex Bucket",
        "cad_adapter": "solidcraft",
        "ai_provider": "external_agent",
        "model": "mcp",
        "status": status,
        "stage": "deviation_audit" if status == "failed" else "done",
        "progress": 1.0,
        "promoted": promoted,
        "created_at": "2026-12-28T12:00:00",
        "revision_count": 0,
        "output_scale": 1.0,
        "error": f"CAD rebuild failed QA (Grade={grade}, Watertight={watertight}, Printable={printable})"
        if status == "failed"
        else None,
        "deviation": {
            "grade": grade,
            "p95_mm": p95_mm,
            "median_mm": median_mm,
            "cad_to_scan_median_mm": median_mm,
            "within_100mm_pct": 52.3,
            "per_face_mm": {
                "top": 5.59,
                "bottom": 12.2,
                "front": 6.02,
                "back": 11.7,
                "left": 9.21,
                "right": 6.84,
            },
        },
        "printability": {
            "watertight": watertight,
            "printable": printable,
            "extents_mm": {"x": 30.0, "y": 24.0, "z": 18.0},
        },
        "triggered_by_autopilot": triggered_by_autopilot,
        "log": [],
        "artifacts": [],
    }
    (job_dir / "job_state.json").write_text(json.dumps(job_state, indent=2), encoding="utf-8")
    cad_store._JOBS[job_id] = job_state
    return sdir, job_dir


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server_mod, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_agent, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_store, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(cad_runners, "SCANS_DIR", tmp_path)
    cad_store._JOBS.clear()
    with TestClient(server_mod.app, client=("127.0.0.1", 50000)) as client:
        sid = client.post("/api/sessions", json={"name": "QaOverrideTest"}).json()["id"]
        yield client, sid, tmp_path
    cad_store._JOBS.clear()


def test_override_qa_auth_matrix_coverage() -> None:
    _, missing, orphans = auth_matrix.audit_app_route_coverage(server_mod.app)
    assert missing == []
    assert orphans == []
    assert (
        auth_matrix.policy_tier_for_request("/api/cad-agent/jobs/cad_123/override-qa", "POST")
        == auth_matrix.TIER_PAIRED_DEVICE_CAD_EXEC
    )


def test_override_qa_validation_and_symlink_guards(isolated_env) -> None:
    client, sid, scans_dir = isolated_env
    _make_job(scans_dir, sid, "cad_fail_val")

    # Missing/false/non-bool confirm_override -> 400
    assert client.post("/api/cad-agent/jobs/cad_fail_val/override-qa", json={}).status_code == 400
    assert client.post("/api/cad-agent/jobs/cad_fail_val/override-qa", json={"confirm_override": False}).status_code == 400
    assert client.post("/api/cad-agent/jobs/cad_fail_val/override-qa", json={"confirm_override": "true"}).status_code == 400

    # Non-string reason -> 400
    assert client.post(
        "/api/cad-agent/jobs/cad_fail_val/override-qa",
        json={"confirm_override": True, "reason": 123},
    ).status_code == 400

    # Active job -> 409
    _make_job(scans_dir, sid, "cad_active_01", status="running")
    assert client.post(
        "/api/cad-agent/jobs/cad_active_01/override-qa",
        json={"confirm_override": True},
    ).status_code == 409

    # Missing STL -> 404
    _, missing_dir = _make_job(scans_dir, sid, "cad_no_stl")
    (missing_dir / "rebuilt_cad_mm.stl").unlink()
    assert client.post(
        "/api/cad-agent/jobs/cad_no_stl/override-qa",
        json={"confirm_override": True},
    ).status_code == 404

    # Corrupt STL -> 400
    _, bad_dir = _make_job(scans_dir, sid, "cad_bad_stl")
    (bad_dir / "rebuilt_cad_mm.stl").write_bytes(b"corrupt stl payload")
    assert client.post(
        "/api/cad-agent/jobs/cad_bad_stl/override-qa",
        json={"confirm_override": True},
    ).status_code == 400

    # Symlinked STL -> 400
    _, sym_dir = _make_job(scans_dir, sid, "cad_sym_stl")
    outside = scans_dir / "keep_outside.stl"
    _write_box_stl(outside)
    sym_stl = sym_dir / "rebuilt_cad_mm.stl"
    sym_stl.unlink()
    os.symlink(outside, sym_stl)
    assert client.post(
        "/api/cad-agent/jobs/cad_sym_stl/override-qa",
        json={"confirm_override": True},
    ).status_code == 400


def test_override_qa_promotes_preserves_metrics_redacts_reason_and_syncs_autopilot(isolated_env) -> None:
    client, sid, scans_dir = isolated_env
    sdir, job_dir = _make_job(
        scans_dir,
        sid,
        "cad_override_ok",
        status="failed",
        promoted=False,
        grade="FAIL",
        p95_mm=8.4,
        median_mm=1.36,
        with_step=False,
        with_3mf=False,
        triggered_by_autopilot=True,
    )
    out_dir = sdir / "output"
    (out_dir / "rebuilt_cad_mm.step").write_text("OLD STEP", encoding="utf-8")
    (out_dir / "rebuilt_cad_mm.3mf").write_bytes(b"OLD-3MF")

    sess_path = sdir / "session.json"
    sess_init = json.loads(sess_path.read_text(encoding="utf-8"))
    sess_init["autopilot_result"] = {"stage": "needs_attention", "cad_job_id": "cad_override_ok"}
    sess_path.write_text(json.dumps(sess_init, indent=2), encoding="utf-8")

    resp = client.post(
        "/api/cad-agent/jobs/cad_override_ok/override-qa",
        json={
            "confirm_override": True,
            "reason": "Curved bucket matches visually; token=sk-secret-value-1234567890",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["promoted"] is True
    assert body["manual_promoted"] is True
    assert body["qa_overridden"] is True
    assert set(body["removed_stale_files"]) == {"rebuilt_cad_mm.step", "rebuilt_cad_mm.3mf"}

    ov = body["qa_override"]
    assert ov["overridden"] is True
    assert ov["original_grade"] == "FAIL"
    assert ov["original_status"] == "failed"
    assert ov["p95_mm"] == 8.4
    assert ov["median_mm"] == 1.36
    assert "sk-secret-value" not in ov["reason"]

    # Raw deviation metrics stay completely honest / unchanged
    job = body["job"]
    assert job["status"] == "completed"
    assert job["stage"] == "done"
    assert job["promoted"] is True
    assert job["qa_overridden"] is True
    assert job["deviation"]["grade"] == "FAIL"
    assert job["deviation"]["p95_mm"] == 8.4

    # Artifacts replaced and stale siblings removed
    assert (out_dir / "rebuilt_cad_mm.stl").read_bytes() == (job_dir / "rebuilt_cad_mm.stl").read_bytes()
    assert not (out_dir / "rebuilt_cad_mm.step").exists()
    assert not (out_dir / "rebuilt_cad_mm.3mf").exists()

    # Persisted cleanly in job_state.json and session.json (including Autopilot state)
    persisted_job = json.loads((job_dir / "job_state.json").read_text(encoding="utf-8"))
    assert persisted_job["qa_overridden"] is True
    assert persisted_job["qa_override"]["original_grade"] == "FAIL"

    sdata = json.loads(sess_path.read_text(encoding="utf-8"))
    assert sdata["cad_rebuild"]["job_id"] == "cad_override_ok"
    assert sdata["cad_rebuild"]["promoted"] is True
    assert sdata["cad_rebuild"]["qa_overridden"] is True
    assert sdata["cad_rebuild"]["deviation"]["grade"] == "FAIL"
    assert sdata["autopilot_state"]["stage"] == "ready_for_inspection"
    assert sdata["autopilot_result"]["stage"] == "ready_for_inspection"


def test_per_face_deviation_rich_fields_and_dominant_issues() -> None:
    # 1. Identical mesh -> all 6 faces aligned
    base = trimesh.creation.box(extents=(40.0, 30.0, 20.0))
    same = cad_detail_vision.compute_per_face_deviation(base, base.copy(), sample_count=6000)
    for face in cad_detail_vision.FACE_ORDER:
        rec = same[face]
        assert rec["median_mm"] <= 0.05
        assert rec["within_1mm_pct"] >= 99.0
        assert rec["sample_count"] > 0
        assert rec["dominant_issue"] == "aligned"

    # 2. CAD protrudes +4 mm on +X (right) -> right reports cad_proud
    cad_proud = trimesh.creation.box(extents=(44.0, 30.0, 20.0))
    cad_proud.apply_translation([2.0, 0.0, 0.0])
    res_proud = cad_detail_vision.compute_per_face_deviation(base, cad_proud, sample_count=6000)
    assert res_proud["right"]["p95_mm"] >= 3.5
    assert res_proud["right"]["dominant_issue"] == "cad_proud"

    # 3. Scan has a boss/protrusion on +Y (back) missing from CAD -> back reports cad_missing
    scan_with_boss = base.copy()
    boss = trimesh.creation.box(extents=(12.0, 8.0, 10.0))
    boss.apply_translation([0.0, 19.0, 0.0])
    scan_with_boss = trimesh.util.concatenate([scan_with_boss, boss])
    res_miss = cad_detail_vision.compute_per_face_deviation(scan_with_boss, base, sample_count=8000)
    assert res_miss["back"]["p95_mm"] >= 3.0
    assert res_miss["back"]["dominant_issue"] == "cad_missing"

    # 4. Open-bottom scan with CAD bottom cap extending lower -> bottom reports scan_occlusion_likely
    open_scan = base.copy()
    open_scan.update_faces(open_scan.face_normals[:, 2] > -0.8)
    open_scan.remove_unreferenced_vertices()
    cad_with_base = trimesh.creation.box(extents=(40.0, 30.0, 24.0))
    cad_with_base.apply_translation([0.0, 0.0, -2.0])
    res_occ = cad_detail_vision.compute_per_face_deviation(
        open_scan,
        cad_with_base,
        sample_count=6000,
        open_bottom_scan=True,
    )
    assert res_occ["bottom"]["dominant_issue"] == "scan_occlusion_likely"


def test_compute_per_face_bundle_applies_icp_transform_for_rotated_shifted_cad(tmp_path: Path) -> None:
    scan_mesh = trimesh.creation.box(extents=(50.0, 34.0, 22.0))
    scan_path = tmp_path / "scan.stl"
    scan_mesh.export(str(scan_path))

    # Build CAD rotated 35 deg around Z and shifted [18, -12, 7] away from scan
    cad_to_scan = np.eye(4, dtype=np.float64)
    ang = np.radians(35.0)
    c, s = np.cos(ang), np.sin(ang)
    cad_to_scan[:3, :3] = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    cad_to_scan[:3, 3] = np.array([18.0, -12.0, 7.0])
    scan_to_cad = np.linalg.inv(cad_to_scan)

    cad_mesh = scan_mesh.copy()
    cad_mesh.apply_transform(scan_to_cad)
    cad_path = tmp_path / "cad.stl"
    cad_mesh.export(str(cad_path))

    pf_unaligned, _ = cad_runners._compute_per_face_bundle(scan_path, cad_path)
    pf_aligned, details_aligned = cad_runners._compute_per_face_bundle(
        scan_path,
        cad_path,
        cad_to_scan_transform=cad_to_scan.tolist(),
    )
    assert pf_unaligned is not None and max(pf_unaligned.values()) > 5.0
    assert pf_aligned is not None and max(pf_aligned.values()) <= 0.1
    assert details_aligned is not None
    assert all(details_aligned[f]["dominant_issue"] == "aligned" for f in cad_detail_vision.FACE_ORDER)
