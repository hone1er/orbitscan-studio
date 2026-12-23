# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and API tests for scale-invariant CAD-vs-raw-scan viewer angle alignment."""

from __future__ import annotations

import math
import os
from pathlib import Path

import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend import mcp_mesh_tools, server


def _make_asymmetric_taillight_mesh() -> trimesh.Trimesh:
    """Build an unambiguous asymmetric L-shaped taillight-like solid (~120 x 70 x 90 mm)."""
    body = m3d.Manifold.cube([110.0, 52.0, 34.0]).translate([-55.0, -26.0, 0.0])
    wing = m3d.Manifold.cube([42.0, 44.0, 68.0]).translate([18.0, -10.0, 22.0])
    bezel = m3d.Manifold.cylinder(18.0, 14.0, 11.0, 32).translate([-32.0, 12.0, 34.0])
    tab = m3d.Manifold.cube([26.0, 18.0, 16.0]).translate([-52.0, -40.0, 6.0])
    solid = m3d.Manifold.batch_boolean([body, wing, bezel, tab], m3d.OpType.Add)
    mm = solid.to_mesh()
    return trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=True,
    )


def _rotation_error_deg(r_est: np.ndarray, r_true: np.ndarray) -> float:
    cos_v = float(np.clip((np.trace(r_est.T @ r_true) - 1.0) * 0.5, -1.0, 1.0))
    return float(math.degrees(math.acos(cos_v)))


def test_compute_cad_view_alignment_recovers_rotation_under_2x_scale_and_3d_tilt(tmp_path: Path) -> None:
    """2.0x scaled scan rotated by 90° X + 35° yaw + 15° pitch recovers R < 2° with rigid=None."""
    cad = _make_asymmetric_taillight_mesh()

    r_x90 = trimesh.transformations.rotation_matrix(math.radians(90.0), [1, 0, 0])[:3, :3]
    r_pitch = trimesh.transformations.rotation_matrix(math.radians(15.0), [0, 1, 0])[:3, :3]
    r_yaw = trimesh.transformations.rotation_matrix(math.radians(35.0), [0, 0, 1])[:3, :3]
    r_cad_to_scan = r_yaw @ r_pitch @ r_x90
    r_true_scan_to_cad = r_cad_to_scan.T

    scan = cad.copy()
    tf_make_scan = np.eye(4, dtype=np.float64)
    tf_make_scan[:3, :3] = 2.0 * r_cad_to_scan
    tf_make_scan[:3, 3] = np.array([85.0, -60.0, 140.0])
    scan.apply_transform(tf_make_scan)

    scan_p = tmp_path / "stitched_full_360_mm.stl"
    cad_p = tmp_path / "rebuilt_cad_mm.stl"
    scan.export(str(scan_p))
    cad.export(str(cad_p))

    res = mcp_mesh_tools.compute_cad_view_alignment(str(scan_p), str(cad_p), sample_count=3000)
    assert res["scan_file"] == "stitched_full_360_mm.stl"
    assert res["cad_file"] == "rebuilt_cad_mm.stl"
    assert res["same_scale"] is False
    assert res["scan_to_cad_rigid"] is None
    assert abs(res["scale_ratio"] - 0.5) < 0.02, f"Expected scale_ratio ~0.5, got {res}"

    rot_4x4 = np.asarray(res["scan_to_cad_rotation"], dtype=np.float64)
    assert rot_4x4.shape == (4, 4)
    assert np.allclose(rot_4x4[:3, 3], [0.0, 0.0, 0.0], atol=1e-6)
    assert np.allclose(rot_4x4[3, :], [0.0, 0.0, 0.0, 1.0], atol=1e-6)

    r_est = rot_4x4[:3, :3]
    assert abs(float(np.linalg.det(r_est)) - 1.0) < 1e-4
    assert float(np.max(np.abs(r_est.T @ r_est - np.eye(3)))) < 1e-4

    ang_err = _rotation_error_deg(r_est, r_true_scan_to_cad)
    assert ang_err < 2.0, f"Rotation error too high under 2x scale mismatch: {ang_err:.2f} deg"
    assert res["aligned_median_mm"] < 0.5
    assert res["aligned_p95_mm"] < 1.5

    # Verify compare_cad_to_scan keeps honest 1:1 FAIL grade AND attaches view_alignment
    cmp_res = mcp_mesh_tools.compare_cad_to_scan(str(scan_p), str(cad_p), align_icp=True, sample_count=3000)
    assert cmp_res["grade"] == "FAIL"
    assert isinstance(cmp_res.get("view_alignment"), dict)
    assert cmp_res["view_alignment"]["same_scale"] is False
    assert cmp_res["view_alignment"]["scan_to_cad_rigid"] is None


def test_compute_cad_view_alignment_1to1_returns_accurate_rigid_transform(tmp_path: Path) -> None:
    """1:1 rotated + translated mesh sets same_scale=True and scan_to_cad_rigid aligns < 0.5 mm."""
    cad = _make_asymmetric_taillight_mesh()
    r_x = trimesh.transformations.rotation_matrix(math.radians(-22.0), [1, 0, 0])[:3, :3]
    r_z = trimesh.transformations.rotation_matrix(math.radians(127.0), [0, 0, 1])[:3, :3]
    r_cad_to_scan = r_z @ r_x
    r_true_scan_to_cad = r_cad_to_scan.T

    scan = cad.copy()
    tf_make_scan = np.eye(4, dtype=np.float64)
    tf_make_scan[:3, :3] = r_cad_to_scan
    tf_make_scan[:3, 3] = np.array([-34.0, 52.0, 19.0])
    scan.apply_transform(tf_make_scan)

    scan_p = tmp_path / "calibrated_part_mm.stl"
    cad_p = tmp_path / "rebuilt_cad_mm.stl"
    scan.export(str(scan_p))
    cad.export(str(cad_p))

    res = mcp_mesh_tools.compute_cad_view_alignment(str(scan_p), str(cad_p), sample_count=3000)
    assert res["same_scale"] is True
    assert abs(res["scale_ratio"] - 1.0) < 0.02
    assert res["scan_to_cad_rigid"] is not None

    rigid = np.asarray(res["scan_to_cad_rigid"], dtype=np.float64)
    assert rigid.shape == (4, 4)
    r_rig = rigid[:3, :3]
    assert abs(float(np.linalg.det(r_rig)) - 1.0) < 1e-5
    assert float(np.max(np.abs(r_rig.T @ r_rig - np.eye(3)))) < 1e-5
    assert _rotation_error_deg(r_rig, r_true_scan_to_cad) < 1.5

    moved_scan = scan.copy()
    moved_scan.apply_transform(rigid)
    pts, _ = trimesh.sample.sample_surface(moved_scan, 1000, seed=7)
    _, dists, _ = trimesh.proximity.closest_point(cad, pts)
    assert float(np.median(dists)) < 0.5
    assert float(np.percentile(dists, 95)) < 0.5


def test_session_cad_view_alignment_endpoint_caches_and_blocks_traversal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verify GET /api/sessions/{id}/cad-view-alignment resolves, caches, and blocks path traversal."""
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    client = TestClient(server.app)

    sid = client.post("/api/sessions", json={"name": "Taillight Sync Test"}).json()["id"]
    out_dir = scans_dir / sid / "output"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Missing STL -> available=False
    r_missing = client.get(f"/api/sessions/{sid}/cad-view-alignment")
    assert r_missing.status_code == 200
    assert r_missing.json() == {"ok": True, "available": False}

    # Seed calibrated_part_mm.stl (older) + stitched_full_360_mm.stl (newer, 2x scaled) + rebuilt_cad_mm.stl
    cad = _make_asymmetric_taillight_mesh()
    scan_2x = cad.copy()
    tf = np.eye(4, dtype=np.float64)
    tf[:3, :3] = 2.0 * trimesh.transformations.rotation_matrix(math.radians(40.0), [0, 0, 1])[:3, :3]
    scan_2x.apply_transform(tf)

    cal_p = out_dir / "calibrated_part_mm.stl"
    stitch_p = out_dir / "stitched_full_360_mm.stl"
    cad_p = out_dir / "rebuilt_cad_mm.stl"
    cad.export(str(cal_p))
    old_t = cal_p.stat().st_mtime - 30.0
    os.utime(cal_p, (old_t, old_t))
    scan_2x.export(str(stitch_p))
    cad.export(str(cad_p))

    call_count = 0
    orig_compute = server.compute_cad_view_alignment

    def _counting_compute(scan_path: str, cad_path: str, sample_count: int = 3000):
        nonlocal call_count
        call_count += 1
        return orig_compute(scan_path, cad_path, sample_count=sample_count)

    monkeypatch.setattr(server, "compute_cad_view_alignment", _counting_compute)

    # First hit computes & caches; picks stitched_full_360_mm.stl over older calibrated_part_mm.stl
    r1 = client.get(f"/api/sessions/{sid}/cad-view-alignment")
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    assert body1["ok"] is True and body1["available"] is True
    va1 = body1["view_alignment"]
    assert va1["scan_file"] == "stitched_full_360_mm.stl"
    assert va1["cad_file"] == "rebuilt_cad_mm.stl"
    assert va1["same_scale"] is False
    assert va1["scan_to_cad_rigid"] is None
    assert call_count == 1
    assert (out_dir / "_cad_view_alignment_cache.json").is_file()

    # Second hit serves directly from cache without recomputing
    r2 = client.get(f"/api/sessions/{sid}/cad-view-alignment")
    assert r2.status_code == 200
    assert r2.json() == body1
    assert call_count == 1

    # Explicit cad_job_id lookup resolves inside sdir/cad_job/<job_id>/rebuilt_cad_mm.stl
    job_dir = scans_dir / sid / "cad_job" / "cad_job_001"
    job_dir.mkdir(parents=True, exist_ok=True)
    cad.export(str(job_dir / "rebuilt_cad_mm.stl"))
    r_job = client.get(f"/api/sessions/{sid}/cad-view-alignment", params={"cad_job_id": "cad_job_001"})
    assert r_job.status_code == 200
    assert r_job.json()["available"] is True
    assert call_count == 2

    # Path traversal rejections (HTTP 400)
    for bad_jid in ("../etc", "a/b", "..\\win", ".hidden"):
        r_bad = client.get(f"/api/sessions/{sid}/cad-view-alignment", params={"cad_job_id": bad_jid})
        assert r_bad.status_code == 400, f"Expected 400 for cad_job_id={bad_jid!r}, got {r_bad.status_code}"
    for bad_file in ("../secret.stl", "sub/rebuilt_cad_mm.stl", "rebuilt_cad_mm.txt", ".hidden.stl"):
        r_bad = client.get(f"/api/sessions/{sid}/cad-view-alignment", params={"cad_file": bad_file})
        assert r_bad.status_code == 400, f"Expected 400 for cad_file={bad_file!r}, got {r_bad.status_code}"
