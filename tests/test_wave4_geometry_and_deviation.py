# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive tests for Wave 4A Geometry & Metrology deliverables:
1. Joint 2-Pass Masked Reconstruction workspace pooling + job_runner API
2. Bounded TPS/RBF non-rigid drift refinement + seam_confidence emission & compare_cad_to_scan
3. Indexed Mesh + Binary Float32 Signed Deviation API (layout, hash, sign convention, caching)
4. Interactive 2-Point Caliper Scale API + bounds rejection + symlink refusal + undo
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct
from typing import Any, Dict, List

import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

import backend.geometry_routes as geometry_routes
import backend.joint_recon as joint_recon
import backend.mcp_mesh_tools as mcp_mesh_tools
import backend.server as server
from backend.dual_pass_stitch import stitch_dual_pass_meshes
from backend.job_runner import HeavyJobRunner


@pytest.fixture()
def isolated_scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(
        joint_recon,
        "heavy_job_runner",
        HeavyJobRunner(lambda: scans_dir, max_concurrent=1),
    )
    return scans_dir


def _make_session(client: TestClient, name: str) -> str:
    r = client.post("/api/sessions", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------------------------------------------------------------------------
# 1. Joint 2-Pass Masked Reconstruction
# ---------------------------------------------------------------------------


def test_joint_reconstruct_pools_frames_validates_inputs_and_runs_via_job_runner(
    isolated_scans: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    sid_a = _make_session(client, "Joint Pass A")
    sid_b = _make_session(client, "Joint Pass B")

    # Fails cleanly (400) when either pass lacks photos
    r_empty = client.post(f"/api/sessions/{sid_a}/joint-reconstruct", json={"pass_b_session_id": sid_b})
    assert r_empty.status_code == 400
    assert "no captured photos" in r_empty.json()["detail"].lower()

    # Seed photos in Pass A & Pass B (+ depth sidecar on one Pass A frame)
    frames_a = isolated_scans / sid_a / "frames"
    frames_b = isolated_scans / sid_b / "frames"
    frames_a.mkdir(parents=True, exist_ok=True)
    frames_b.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        (frames_a / f"a_{i:02d}.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (frames_a / "a_00_depth.bin").write_bytes(b"\x00" * 16)
    (frames_a / "a_00_depth.json").write_text('{"width": 2, "height": 2}', encoding="utf-8")
    for i in range(2):
        (frames_b / f"b_{i:02d}.jpg").write_bytes(b"\xff\xd8\xff\xd9")

    # Reject same session, traversal, non-bool mask_background, and missing pass B
    assert client.post(f"/api/sessions/{sid_a}/joint-reconstruct", json={"pass_b_session_id": sid_a}).status_code == 400
    assert client.post(f"/api/sessions/{sid_a}/joint-reconstruct", json={"pass_b_session_id": "../etc"}).status_code == 400
    assert client.post(
        f"/api/sessions/{sid_a}/joint-reconstruct",
        json={"pass_b_session_id": sid_b, "mask_background": "yes"},
    ).status_code == 400
    assert client.post(f"/api/sessions/{sid_a}/joint-reconstruct", json={"pass_b_session_id": "missing_sid"}).status_code == 404

    # Mock native engine execution so test runs deterministically without RealityKit/COLMAP
    calls: List[Dict[str, Any]] = []

    async def _fake_engine(
        pooled_dir: Path,
        out_dir: Path,
        mask_bg: bool,
        detail: str,
        engine_bin: Any,
    ) -> Dict[str, Any]:
        pooled_imgs = sorted(p.name for p in pooled_dir.glob("*.jpg"))
        calls.append({
            "pooled_imgs": pooled_imgs,
            "has_depth": any(pooled_dir.glob("*_depth.bin")),
            "mask_bg": mask_bg,
            "detail": detail,
        })
        return {"engine": "mock_joint", "frame_count": len(pooled_imgs)}

    monkeypatch.setattr(joint_recon, "execute_joint_engine", _fake_engine)

    r_ok = client.post(
        f"/api/sessions/{sid_a}/joint-reconstruct",
        json={"pass_b_session_id": sid_b, "mask_background": True},
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["ok"] is True
    assert body["status"] == "completed"
    jr = body["joint_recon"]
    assert jr["pass_a_session_id"] == sid_a
    assert jr["pass_b_session_id"] == sid_b
    assert jr["mask_background"] is True
    assert jr["frame_count_a"] == 3
    assert jr["frame_count_b"] == 2
    assert jr["total_frames"] == 5

    assert len(calls) == 1
    assert len(calls[0]["pooled_imgs"]) == 5
    assert calls[0]["has_depth"] is True
    assert calls[0]["mask_bg"] is True

    # Persisted in session.json and manifest written cleanly inside workspace
    saved = json.loads((isolated_scans / sid_a / "session.json").read_text(encoding="utf-8"))
    assert saved["joint_recon"]["total_frames"] == 5
    manifest_p = isolated_scans / sid_a / "output" / "joint_recon_workspace" / "joint_recon_manifest.json"
    assert manifest_p.is_file()
    assert json.loads(manifest_p.read_text(encoding="utf-8"))["total_frames"] == 5

    # Symlink refusal on Pass B frames directory
    elsewhere = isolated_scans / "_outside"
    elsewhere.mkdir()
    sid_sym = _make_session(client, "Symlink Pass")
    sym_frames = isolated_scans / sid_sym / "frames"
    if sym_frames.exists():
        sym_frames.rmdir()
    sym_frames.symlink_to(elsewhere, target_is_directory=True)
    r_sym = client.post(f"/api/sessions/{sid_a}/joint-reconstruct", json={"pass_b_session_id": sid_sym})
    assert r_sym.status_code == 400


# ---------------------------------------------------------------------------
# 2. Bounded TPS/RBF Non-Rigid Drift Refinement + seam_confidence Mask
# ---------------------------------------------------------------------------


def test_nonrigid_tps_drift_refinement_seam_confidence_and_compare_cad(tmp_path: Path) -> None:
    """Bounded TPS/RBF reduces smooth photogrammetric bend without exceeding cap, emits
    `stitch_seam_confidence.bin`, and `compare_cad_to_scan` computes `seam_weighted` while
    still catching genuine missing CAD features.
    """
    # Elongated asymmetric solid subdivided cleanly for smooth bending
    bar = m3d.Manifold.cube([120.0, 28.0, 22.0]).translate([-60.0, -14.0, 0.0])
    step = m3d.Manifold.cube([26.0, 18.0, 14.0]).translate([28.0, -6.0, 20.0])
    boss = m3d.Manifold.cylinder(8.0, 6.0, 6.0, 24).translate([-38.0, 4.0, 21.0])
    mm = m3d.Manifold.batch_boolean([bar, step, boss], m3d.OpType.Add).to_mesh()
    mesh_a = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=True,
    ).subdivide().subdivide()

    # Pass B: apply a smooth 2.4 mm quadratic Z-bow along X, then flip 180° + 25° yaw
    mesh_b = mesh_a.copy()
    vb = np.asarray(mesh_b.vertices, dtype=np.float64).copy()
    vb[:, 2] += 2.4 * ((vb[:, 0] / 60.0) ** 2)
    mesh_b.vertices = vb
    mesh_b.apply_transform(
        trimesh.transformations.rotation_matrix(np.deg2rad(25.0), [0, 0, 1])
        @ trimesh.transformations.rotation_matrix(np.deg2rad(180.0), [1, 0, 0])
    )
    mesh_b.apply_translation([5.0, -3.0, 40.0])

    pa = tmp_path / "pass_a.stl"
    pb = tmp_path / "pass_b.stl"
    out = tmp_path / "stitched_full_360_mm.stl"
    mesh_a.export(str(pa))
    mesh_b.export(str(pb))

    cap_mm = 4.0
    rep = stitch_dual_pass_meshes(
        pa,
        pb,
        out,
        flip_pass_b=True,
        merge_mode="union",
        enable_nonrigid_refinement=True,
        max_nonrigid_disp_mm=cap_mm,
    )
    assert out.is_file()
    nr = rep["nonrigid_refinement"]
    assert nr["applied"] is True, f"Expected TPS non-rigid drift fix to apply: {nr}"
    assert nr["after_rms_mm"] < nr["before_rms_mm"], f"Expected RMS drop: {nr}"
    assert nr["max_disp_mm"] <= cap_mm + 1e-4

    # Verify stitch_seam_confidence.bin matches reloaded vertex count & valid [0, 1] float32 values
    conf_path = tmp_path / "stitch_seam_confidence.bin"
    assert conf_path.is_file()
    reloaded = trimesh.load(str(out), force="mesh")
    conf_arr = np.fromfile(str(conf_path), dtype="<f4")
    assert len(conf_arr) == len(reloaded.vertices)
    assert rep["seam_confidence_meta"]["vertex_count"] == len(reloaded.vertices)
    assert rep["seam_confidence_meta"]["dtype"] == "float32_le"
    assert float(np.min(conf_arr)) >= 0.0 and float(np.max(conf_arr)) <= 1.0

    # Verify compare_cad_to_scan loads stitch_seam_confidence.bin & computes seam_weighted
    cad_good_p = tmp_path / "cad_good.stl"
    mesh_a.export(str(cad_good_p))
    cmp_ok = mcp_mesh_tools.compare_cad_to_scan(str(out), str(cad_good_p), align_icp=True, sample_count=3000)
    assert isinstance(cmp_ok.get("seam_weighted"), dict)
    assert cmp_ok["seam_weighted"]["confidence_file"] == "stitch_seam_confidence.bin"

    # Genuine missing CAD feature (removing the 14 mm tall step) MUST STILL FAIL even with seam_confidence!
    mm_missing = m3d.Manifold.batch_boolean([bar, boss], m3d.OpType.Add).to_mesh()
    cad_missing = trimesh.Trimesh(
        vertices=np.asarray(mm_missing.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm_missing.tri_verts, dtype=np.int64),
        process=True,
    )
    cad_miss_p = tmp_path / "cad_missing.stl"
    cad_missing.export(str(cad_miss_p))
    cmp_fail = mcp_mesh_tools.compare_cad_to_scan(str(out), str(cad_miss_p), align_icp=True, sample_count=3000)
    assert cmp_fail["grade"] == "FAIL"
    assert cmp_fail["missing_or_extra_feature_detected"] is True


# ---------------------------------------------------------------------------
# 3. Indexed Mesh + Binary Float32 Signed Deviation API
# ---------------------------------------------------------------------------


def test_cad_deviation_mesh_binary_layout_hash_sign_convention_and_cache(
    isolated_scans: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Known offset cube: CAD is +2 mm proud on ±X and -2 mm recessed on ±Y relative to 40³ scan."""
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    sid = _make_session(client, "Deviation Cube")
    out_dir = isolated_scans / sid / "output"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Missing STLs -> available=False on meta, 404 on binary endpoints
    assert client.get(f"/api/sessions/{sid}/cad-deviation-mesh").json() == {"ok": True, "available": False}
    assert client.get(f"/api/sessions/{sid}/cad-deviation-mesh/geometry").status_code == 404
    assert client.get(f"/api/sessions/{sid}/cad-deviation-mesh/values").status_code == 404

    scan_cube = trimesh.creation.box(extents=[40.0, 40.0, 40.0]).subdivide()
    # CAD cube: ±X at ±22 (+2.0 mm proud), ±Y at ±18 (-2.0 mm recessed), ±Z at ±20 (0.0 mm)
    cad_cube = trimesh.creation.box(extents=[44.0, 36.0, 40.0]).subdivide().subdivide()
    scan_cube.export(str(out_dir / "calibrated_part_mm.stl"))
    cad_cube.export(str(out_dir / "rebuilt_cad_mm.stl"))

    call_count = 0
    orig_fn = geometry_routes.compute_cad_deviation_mesh

    def _counting_dev(sp: str, cp: str, *, align_icp: bool = True):
        nonlocal call_count
        call_count += 1
        return orig_fn(sp, cp, align_icp=align_icp)

    monkeypatch.setattr(geometry_routes, "compute_cad_deviation_mesh", _counting_dev)

    r_meta = client.get(f"/api/sessions/{sid}/cad-deviation-mesh")
    assert r_meta.status_code == 200, r_meta.text
    meta = r_meta.json()
    assert meta["ok"] is True and meta["available"] is True
    assert meta["units"] == "mm"
    assert meta["vertex_count"] > 50
    assert meta["face_count"] > 100
    assert meta["signed_max_mm"] == pytest.approx(2.0, abs=0.15)
    assert meta["signed_min_mm"] == pytest.approx(-2.0, abs=0.15)
    assert call_count == 1

    # Fetch binary geometry & values using returned URLs; must hit cache (call_count stays 1)
    r_geom = client.get(meta["mesh_url"])
    r_vals = client.get(meta["deviations_url"])
    assert r_geom.status_code == 200 and r_vals.status_code == 200
    assert r_geom.headers["content-type"] == "application/octet-stream"
    assert r_vals.headers["content-type"] == "application/octet-stream"
    assert r_geom.headers["x-orbitscan-mesh-hash"] == meta["mesh_hash"]
    assert r_vals.headers["x-orbitscan-mesh-hash"] == meta["mesh_hash"]
    assert call_count == 1

    geom_bytes = r_geom.content
    vals_bytes = r_vals.content
    assert hashlib.sha256(geom_bytes).hexdigest()[:16] == meta["mesh_hash"]

    # Unpack exact documented little-endian layout
    fmt = meta["geometry_format"]
    assert fmt["endianness"] == "little"
    assert fmt["header_bytes"] == 8
    v_cnt, f_cnt = struct.unpack_from("<II", geom_bytes, 0)
    assert v_cnt == meta["vertex_count"]
    assert f_cnt == meta["face_count"]
    assert len(geom_bytes) == 8 + (12 * v_cnt) + (12 * f_cnt)
    assert len(vals_bytes) == 4 * v_cnt

    verts = np.frombuffer(geom_bytes, dtype="<f4", count=3 * v_cnt, offset=fmt["vertices_offset_bytes"]).reshape(v_cnt, 3)
    faces = np.frombuffer(geom_bytes, dtype="<u4", count=3 * f_cnt, offset=fmt["indices_offset_bytes"]).reshape(f_cnt, 3)
    devs = np.frombuffer(vals_bytes, dtype="<f4", count=v_cnt)
    assert int(np.max(faces)) < v_cnt

    # Verify exact sign convention on interior face vertices
    proud_mask = (np.abs(verts[:, 0]) > 21.5) & (np.abs(verts[:, 1]) < 15.0) & (np.abs(verts[:, 2]) < 15.0)
    recessed_mask = (np.abs(verts[:, 1]) > 17.5) & (np.abs(verts[:, 0]) < 15.0) & (np.abs(verts[:, 2]) < 15.0)
    flush_mask = (np.abs(verts[:, 2]) > 19.5) & (np.abs(verts[:, 0]) < 15.0) & (np.abs(verts[:, 1]) < 15.0)
    assert np.any(proud_mask) and np.any(recessed_mask) and np.any(flush_mask)
    assert float(np.median(devs[proud_mask])) == pytest.approx(2.0, abs=0.1)
    assert float(np.median(devs[recessed_mask])) == pytest.approx(-2.0, abs=0.1)
    assert float(np.median(devs[flush_mask])) == pytest.approx(0.0, abs=0.1)


# ---------------------------------------------------------------------------
# 4. Interactive 2-Point Caliper Scale API + Undo
# ---------------------------------------------------------------------------


def test_caliper_2pt_rescale_validation_derived_outdated_and_undo(isolated_scans: Path) -> None:
    client = TestClient(server.app, client=("127.0.0.1", 50000))
    sid = _make_session(client, "Caliper 2pt Test")
    out_dir = isolated_scans / sid / "output"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Seed 40 x 30 x 20 mm mesh + existing derived outputs
    box = trimesh.creation.box(extents=[40.0, 30.0, 20.0])
    box.apply_translation([0.0, 0.0, 10.0])
    box.export(str(out_dir / "calibrated_part_mm.stl"))
    box.export(str(out_dir / "print_ready_cad_mm.stl"))
    box.export(str(out_dir / "rebuilt_cad_mm.stl"))

    # Undo before any caliper rescale returns 404 cleanly
    assert client.post(f"/api/sessions/{sid}/rescale-caliper/undo").status_code == 404

    # Bounds & invalid input rejections (HTTP 400)
    bad_payloads = [
        {"point_a": [0, 0, 0], "point_b": [0.05, 0, 0], "true_distance_mm": 10.0},  # tiny span < 0.1 mm
        {"point_a": [0, 0, 0], "point_b": [10, 0, 0], "true_distance_mm": 0.0},     # zero true distance
        {"point_a": [0, 0, 0], "point_b": [10, 0, 0], "true_distance_mm": -5.0},    # negative true distance
        {"point_a": [0, 0, 0], "point_b": [10, 0, 0], "true_distance_mm": 0.1},     # scale 0.01 < 0.05
        {"point_a": [0, 0, 0], "point_b": [10, 0, 0], "true_distance_mm": 500.0},   # scale 50 > 20.0
        {"point_a": [0, 0], "point_b": [10, 0, 0], "true_distance_mm": 20.0},       # bad point length
        {"point_a": [True, 0, 0], "point_b": [10, 0, 0], "true_distance_mm": 20.0}, # bool coord
    ]
    for bad in bad_payloads:
        r_bad = client.post(f"/api/sessions/{sid}/rescale-caliper", json=bad)
        assert r_bad.status_code == 400, f"Expected 400 for {bad}, got {r_bad.status_code}"

    # Valid 2-point caliper rescale: diagonal [0,0,0] -> [40,30,0] has measured_mm = 50.0 -> 100.0 (2.0x)
    r_ok = client.post(
        f"/api/sessions/{sid}/rescale-caliper",
        json={"point_a": [0.0, 0.0, 0.0], "point_b": [40.0, 30.0, 0.0], "true_distance_mm": 100.0},
    )
    assert r_ok.status_code == 200, r_ok.text
    res = r_ok.json()
    assert res["ok"] is True
    assert res["measured_mm"] == pytest.approx(50.0, abs=1e-3)
    assert res["true_distance_mm"] == pytest.approx(100.0, abs=1e-3)
    assert res["scale_factor"] == pytest.approx(2.0, abs=1e-4)
    assert res["before_extents_mm"] == {"x": 40.0, "y": 30.0, "z": 20.0}
    assert res["after_extents_mm"] == {"x": 80.0, "y": 60.0, "z": 40.0}
    assert res["calibration_source"] == "caliper_2pt"
    assert res["can_undo"] is True
    assert "print_ready_cad_mm.stl" in res["derived_outdated"]
    assert "rebuilt_cad_mm.stl" in res["derived_outdated"]

    scaled_mesh = trimesh.load(str(out_dir / "calibrated_part_mm.stl"), force="mesh")
    assert np.allclose(scaled_mesh.extents, [80.0, 60.0, 40.0], atol=0.1)
    saved_sess = json.loads((isolated_scans / sid / "session.json").read_text(encoding="utf-8"))
    assert saved_sess["metrology"]["calibration_source"] == "caliper_2pt"

    # Undo restores exact pre-scale mesh & clears backup so 2nd undo returns 404
    r_undo = client.post(f"/api/sessions/{sid}/rescale-caliper/undo")
    assert r_undo.status_code == 200, r_undo.text
    u_body = r_undo.json()
    assert u_body["ok"] is True and u_body["restored"] is True and u_body["can_undo"] is False
    assert u_body["dimensions_mm"] == {"x": 40.0, "y": 30.0, "z": 20.0}

    restored_mesh = trimesh.load(str(out_dir / "calibrated_part_mm.stl"), force="mesh")
    assert np.allclose(restored_mesh.extents, [40.0, 30.0, 20.0], atol=0.1)
    assert client.post(f"/api/sessions/{sid}/rescale-caliper/undo").status_code == 404
