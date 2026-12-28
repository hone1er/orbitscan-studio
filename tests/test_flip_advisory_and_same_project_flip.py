# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for deterministic flip-rescan advisory and same-project Pass 2 flip/stitch workflow."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, Iterator, List

import manifold3d as m3d
import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from backend.flip_advisory import (
    assess_flip_recommendation,
    assess_flip_recommendation_from_stl,
)
import backend.server as server


def _hollow_bucket_mesh() -> trimesh.Trimesh:
    outer = m3d.Manifold.cylinder(110.0, 65.0, 72.0, 48)
    inner = m3d.Manifold.cylinder(108.0, 58.0, 64.0, 48).translate([0.0, 0.0, 4.0])
    mm = (outer - inner).to_mesh()
    return trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=True,
    )


def _open_box_mesh() -> trimesh.Trimesh:
    m = trimesh.creation.box((60.0, 60.0, 40.0))
    # Remove bottom faces so mesh is non-watertight / open underside
    keep = m.face_normals[:, 2] > -0.8
    m.update_faces(keep)
    m.remove_unreferenced_vertices()
    return m


# ---------------------------------------------------------------------------
# 1. Deterministic Flip Advisory Unit Tests
# ---------------------------------------------------------------------------


def test_flip_advisory_solid_box_and_thin_plate_not_recommended() -> None:
    box = trimesh.creation.box((40.0, 40.0, 30.0))
    box.vertices[:, 2] -= float(box.bounds[0][2])
    adv_box = assess_flip_recommendation(box, closure_info={"closure_method": "already_watertight"})
    assert adv_box["recommended"] is False
    assert adv_box["severity"] in ("none", "optional")
    assert adv_box["score"] < 0.42

    plate = trimesh.creation.box((80.0, 80.0, 4.0))
    plate.vertices[:, 2] -= float(plate.bounds[0][2])
    adv_plate = assess_flip_recommendation(plate, closure_info={"closure_method": "already_watertight"})
    assert adv_plate["recommended"] is False
    assert adv_plate["severity"] == "none"


def test_flip_advisory_hollow_bucket_arch_bridge_and_open_mesh() -> None:
    bucket = _hollow_bucket_mesh()
    bucket.vertices[:, 2] -= float(bucket.bounds[0][2])
    adv_bucket = assess_flip_recommendation(
        bucket,
        closure_info={"closure_method": "planar_earclip_cap"},
        platter_crop_diag={"albedo_aware": True, "platter_faces_dropped": 450},
    )
    assert adv_bucket["recommended"] is True
    assert adv_bucket["severity"] == "strong"
    assert adv_bucket["score"] >= 0.65
    codes = {r["code"] for r in adv_bucket["reasons"]}
    assert "concave_cavity" in codes
    assert "capped_resting_base" in codes
    assert "dark_underside_skirt" in codes

    box = trimesh.creation.box((50.0, 50.0, 40.0))
    adv_arch = assess_flip_recommendation(
        box,
        closure_info={"closure_method": "skipped_arch_bridge", "arch_bridge": {"detected": True}},
    )
    assert adv_arch["recommended"] is True
    assert adv_arch["severity"] == "strong"
    assert any(r["code"] == "arch_bridge_underside" for r in adv_arch["reasons"])

    open_box = _open_box_mesh()
    adv_open = assess_flip_recommendation(open_box, closure_info={"closure_method": "open"})
    assert adv_open["recommended"] is True
    assert adv_open["severity"] in ("recommended", "strong")
    assert any(r["code"] == "non_watertight_underside" for r in adv_open["reasons"])


def test_flip_advisory_from_stl_refuses_symlinks(tmp_path: Path) -> None:
    real_stl = tmp_path / "real.stl"
    _hollow_bucket_mesh().export(real_stl)
    assert assess_flip_recommendation_from_stl(real_stl) is not None

    leaf_sym = tmp_path / "leaf.stl"
    leaf_sym.symlink_to(real_stl)
    assert assess_flip_recommendation_from_stl(leaf_sym) is None

    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(tmp_path, target_is_directory=True)
    assert assess_flip_recommendation_from_stl(sym_dir / "real.stl") is None

    assert assess_flip_recommendation_from_stl(real_stl, max_bytes=16) is None


# ---------------------------------------------------------------------------
# 2. Same-Project Flip-Pass API & Lifecycle Tests
# ---------------------------------------------------------------------------


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    server.hub.flip_advisory_cache.clear()
    server.hub.active_jobs.clear()
    server.hub.auto_scans.clear()
    server.hub.active_stitches.clear()
    return tmp_path


@pytest.fixture
def client(isolated_env: Path) -> Iterator[TestClient]:
    with TestClient(server.app, client=("127.0.0.1", 50000)) as c:
        yield c


def _make_session_with_frames(
    scans_dir: Path,
    sid: str,
    *,
    with_pass1_stl: bool = True,
    n_frames: int = 8,
    metrology: Dict[str, Any] | None = None,
) -> Path:
    sdir = scans_dir / sid
    (sdir / "frames").mkdir(parents=True, exist_ok=True)
    (sdir / "thumbs").mkdir(parents=True, exist_ok=True)
    (sdir / "output").mkdir(parents=True, exist_ok=True)
    frames: List[Dict[str, Any]] = []
    for i in range(n_frames):
        fname = f"p1_{i:02d}.jpg"
        tname = f"p1_{i:02d}.jpg"
        (sdir / "frames" / fname).write_bytes(b"\xff\xd8\xff\xd9")
        (sdir / "thumbs" / tname).write_bytes(b"\xff\xd8\xff\xd9")
        frames.append(
            {
                "id": f"f_p1_{i:02d}",
                "filename": fname,
                "thumb_url": f"/api/sessions/{sid}/thumbs/{tname}",
                "image_url": f"/api/sessions/{sid}/frames/{fname}",
                "analysis": {"verdict": "pass", "quality_score": 85, "pose": {"detected_markers": 4}},
            }
        )
    if with_pass1_stl:
        _hollow_bucket_mesh().export(sdir / "output" / "calibrated_part_mm.stl")
    meta = metrology
    if meta is None and with_pass1_stl:
        meta = {
            "calibrated": True,
            "dimensions_mm": {"x": 144.0, "y": 144.0, "z": 110.0},
            "closure": {"closure_method": "planar_earclip_cap"},
            "outputs": {"stl": str(sdir / "output" / "calibrated_part_mm.stl")},
        }
    session = {
        "id": sid,
        "name": "Bucket Test",
        "created_at": "2026-12-27T23:00:00",
        "mat_preset": "xl_450",
        "frames": frames,
        "metrology": meta,
    }
    (sdir / "session.json").write_text(json.dumps(session), encoding="utf-8")
    return sdir


def _read_session(scans_dir: Path, sid: str) -> Dict[str, Any]:
    return json.loads((scans_dir / sid / "session.json").read_text(encoding="utf-8"))


def _add_pass2_frames(scans_dir: Path, sid: str, *, good: int = 6, bad: int = 1) -> None:
    sdir = scans_dir / sid
    data = _read_session(scans_dir, sid)
    for i in range(good + bad):
        is_bad = i >= good
        fname = f"p2_{i:02d}.jpg"
        (sdir / "frames" / fname).write_bytes(b"\xff\xd8\xff\xd9")
        (sdir / "thumbs" / fname).write_bytes(b"\xff\xd8\xff\xd9")
        data["frames"].append(
            {
                "id": f"f_p2_{i:02d}",
                "filename": fname,
                "thumb_url": f"/api/sessions/{sid}/thumbs/{fname}",
                "image_url": f"/api/sessions/{sid}/frames/{fname}",
                "scan_pass": 2,
                "analysis": {
                    "verdict": "reject" if is_bad else "pass",
                    "quality_score": 20 if is_bad else 88,
                    "pose": {"detected_markers": 4},
                },
            }
        )
    (sdir / "session.json").write_text(json.dumps(data), encoding="utf-8")


def test_flip_pass_start_guards_and_backfill(isolated_env: Path, client: TestClient) -> None:
    sid = "scan_flip_guards"
    _make_session_with_frames(isolated_env, sid, with_pass1_stl=False)

    # Cannot start without Pass 1 STL
    r_no_stl = client.post(f"/api/sessions/{sid}/flip-pass/start", json={})
    assert r_no_stl.status_code == 400
    assert "Pass 1" in r_no_stl.json()["detail"]

    # Bad options rejected with 400
    _hollow_bucket_mesh().export(isolated_env / sid / "output" / "calibrated_part_mm.stl")
    assert client.post(f"/api/sessions/{sid}/flip-pass/start", json={"auto_stitch": "yes"}).status_code == 400
    assert client.post(f"/api/sessions/{sid}/flip-pass/start", json={"merge_mode": "invalid"}).status_code == 400
    assert client.post(f"/api/sessions/{sid}/flip-pass/start", json={"reset_pass2": 1}).status_code == 400

    # Active work returns 409
    server.hub.active_jobs[sid] = {"status": "running"}
    try:
        assert client.post(f"/api/sessions/{sid}/flip-pass/start", json={}).status_code == 409
    finally:
        server.hub.active_jobs.clear()

    # Symlink refusal returns 400
    out_dir = isolated_env / sid / "output"
    elsewhere = isolated_env / "outside_out"
    elsewhere.mkdir()
    orig_stl = out_dir / "calibrated_part_mm.stl"
    orig_stl.rename(elsewhere / "calibrated_part_mm.stl")
    orig_stl.symlink_to(elsewhere / "calibrated_part_mm.stl")
    assert client.post(f"/api/sessions/{sid}/flip-pass/start", json={}).status_code == 400

    # Restore real STL and verify GET backfill is strictly read-only
    orig_stl.unlink()
    (elsewhere / "calibrated_part_mm.stl").rename(orig_stl)
    data = _read_session(isolated_env, sid)
    data["metrology"] = {
        "calibrated": True,
        "closure": {"closure_method": "planar_earclip_cap"},
        "dimensions_mm": {"x": 144.0, "y": 144.0, "z": 110.0},
    }
    (isolated_env / sid / "session.json").write_text(json.dumps(data), encoding="utf-8")
    r_get = client.get(f"/api/sessions/{sid}")
    assert r_get.status_code == 200
    rec = r_get.json()["metrology"]["flip_recommendation"]
    assert rec["recommended"] is True
    assert rec["severity"] == "strong"
    # Confirm session.json was NOT mutated on GET
    assert "flip_recommendation" not in _read_session(isolated_env, sid)["metrology"]


def test_same_project_flip_full_lifecycle_and_auto_stitch(
    isolated_env: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = "scan_flip_e2e"
    sdir = _make_session_with_frames(isolated_env, sid, with_pass1_stl=True, n_frames=6)
    pass1_bytes = (sdir / "output" / "calibrated_part_mm.stl").read_bytes()

    # 1. Start Pass 2
    r_start = client.post(
        f"/api/sessions/{sid}/flip-pass/start",
        json={"auto_stitch": True, "merge_mode": "auto"},
    )
    assert r_start.status_code == 200, r_start.text
    assert r_start.json()["active_scan_pass"] == 2
    assert (sdir / "output" / "pass1_calibrated_part_mm.stl").read_bytes() == pass1_bytes

    # 2. Add Pass 2 frames (6 good + 1 bad) and test clean-blurry isolation
    _add_pass2_frames(isolated_env, sid, good=6, bad=1)
    # Mark one Pass 1 frame as reject to prove Pass 2 clean-blurry never deletes Pass 1!
    data = _read_session(isolated_env, sid)
    data["frames"][0]["analysis"]["verdict"] = "reject"
    (sdir / "session.json").write_text(json.dumps(data), encoding="utf-8")

    r_clean = client.post(f"/api/sessions/{sid}/frames/clean-blurry")
    assert r_clean.status_code == 200
    assert r_clean.json()["deleted"] == 1
    data_after_clean = _read_session(isolated_env, sid)
    p1_left = [f for f in data_after_clean["frames"] if f.get("scan_pass") != 2]
    p2_left = [f for f in data_after_clean["frames"] if f.get("scan_pass") == 2]
    assert len(p1_left) == 6
    assert len(p2_left) == 6

    # 3. Run Pass 2 _run_reconstruction_pipeline directly (mocking engine + metrology + stitch)
    stitch_calls: List[Dict[str, Any]] = []

    def _fake_stitch(pass_a: Path, pass_b: Path, out: Path, **kwargs: Any) -> Dict[str, Any]:
        stitch_calls.append({"pass_a": pass_a, "pass_b": pass_b, "out": out, **kwargs})
        trimesh.creation.box((144, 144, 110)).export(out)
        return {
            "ok": True,
            "icp_rms_mm": 0.41,
            "merge_method": "screened_poisson_blend",
            "fit_quality": "good",
            "fit_warning": False,
            "warnings": [],
        }

    def _fake_calibrate(raw_obj_dir: Path, out_dir: Path, **kwargs: Any) -> Dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        stl = out_dir / "calibrated_part_mm.stl"
        trimesh.creation.box((140, 140, 108)).export(stl)
        return {
            "calibrated": True,
            "dimensions_mm": {"x": 140.0, "y": 140.0, "z": 108.0},
            "closure": {"closure_method": "already_watertight"},
            "outputs": {"stl": str(stl)},
        }

    monkeypatch.setattr(server, "stitch_dual_pass_meshes", _fake_stitch)
    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_calibrate)

    server.hub.active_jobs[sid] = {
        "status": "running",
        "stage": "staging",
        "progress": 0.05,
        "scan_pass": 2,
        "auto_stitch": True,
        "started_at": 1000.0,
        "log": [],
    }

    def _fake_colmap(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        out_obj = Path(args[1]) / "obj"
        out_obj.mkdir(parents=True, exist_ok=True)
        mp = out_obj / "model.obj"
        mp.write_text("# dummy\n", encoding="utf-8")
        return {"ok": True, "mesh_path": str(mp)}

    monkeypatch.setattr(server, "run_colmap_metrology_pipeline", _fake_colmap)

    async def _run_inside_slot() -> None:
        async with server.heavy_job_runner.slot(job_id=f"recon_{sid}", kind="reconstruction", scan_id=sid):
            await server._run_reconstruction_pipeline(
                session_id=sid,
                selected_frames=p2_left,
                engine="colmap",
                detail="medium",
                sensitivity="normal",
                object_masking=False,
                use_lens_undistort=False,
                z_crop_mm=0.45,
                scan_pass=2,
                auto_stitch=True,
                stitch_merge_mode="union",
            )

    asyncio.run(_run_inside_slot())

    # Pass 1 STL untouched, Pass 2 STL written, stitched STL created without deadlock!
    assert (sdir / "output" / "calibrated_part_mm.stl").read_bytes() == pass1_bytes
    assert (sdir / "output" / "pass2_calibrated_part_mm.stl").is_file()
    assert (sdir / "output" / "stitched_full_360_mm.stl").is_file()
    assert len(stitch_calls) == 1
    assert stitch_calls[0]["pass_a"].name == "pass1_calibrated_part_mm.stl"
    assert stitch_calls[0]["pass_b"].name == "pass2_calibrated_part_mm.stl"
    assert stitch_calls[0]["merge_mode"] == "union"
    assert stitch_calls[0]["allow_scale"] is False

    final_data = _read_session(isolated_env, sid)
    assert final_data["active_scan_pass"] == 1
    assert final_data["flip_pass"]["status"] == "stitched"
    assert final_data["dual_pass_stitch"]["same_project"] is True
    assert final_data["dual_pass_stitch"]["icp_rms_mm"] == 0.41
    assert client.get(f"/api/sessions/{sid}/handoff").json()["best_stl"]["filename"] == "stitched_full_360_mm.stl"

    # 4. DELETE /stitch-flip transitions flip_pass.status back to ready_to_stitch
    r_undo = client.delete(f"/api/sessions/{sid}/stitch-flip")
    assert r_undo.status_code == 200
    assert _read_session(isolated_env, sid)["flip_pass"]["status"] == "ready_to_stitch"

    # 5. Re-stitch via /stitch-flip with use_same_project_pass2=True AND /flip-pass/stitch
    r_re1 = client.post(
        f"/api/sessions/{sid}/stitch-flip",
        json={"use_same_project_pass2": True, "merge_mode": "poisson"},
    )
    assert r_re1.status_code == 200, r_re1.text
    assert r_re1.json()["same_project"] is True
    assert stitch_calls[-1]["merge_mode"] == "poisson"

    r_re2 = client.post(f"/api/sessions/{sid}/flip-pass/stitch", json={"merge_mode": "auto"})
    assert r_re2.status_code == 200, r_re2.text
    assert r_re2.json()["same_project"] is True
    assert stitch_calls[-1]["merge_mode"] == "auto"

    # 6. Cancel (pause vs discard) and Pass 2 clear_session_frames isolation
    client.post(f"/api/sessions/{sid}/flip-pass/start", json={})
    r_del_p2 = client.delete(f"/api/sessions/{sid}/frames")
    assert r_del_p2.status_code == 200
    assert r_del_p2.json()["deleted"] == 6
    assert r_del_p2.json()["remaining"] == 6
    # Verify stale Pass 2 artifacts & metadata were cleared on Pass 2 DELETE /frames
    after_del = _read_session(isolated_env, sid)
    assert after_del["flip_pass"]["status"] == "ready_to_capture"
    assert after_del["flip_pass"]["pass2_stl"] is None
    assert not (sdir / "output" / "pass2_calibrated_part_mm.stl").exists()

    # Verify HTTP 400 validation failure in _launch_reconstruction_job does NOT lock flip_pass.status="reconstructing"
    r_bad_recon = client.post(
        f"/api/sessions/{sid}/reconstruct",
        json={"engine": "colmap", "scan_pass": 2, "z_crop_mm": 0.45},
    )
    assert r_bad_recon.status_code == 400
    assert _read_session(isolated_env, sid)["flip_pass"]["status"] == "ready_to_capture"

    # Verify queued stitch in hub.active_stitches blocks reconstruct (409) & cancel (409)
    server.hub.active_stitches.append(sid)
    try:
        assert client.post(f"/api/sessions/{sid}/reconstruct", json={"scan_pass": 2}).status_code == 409
        assert client.post(f"/api/sessions/{sid}/flip-pass/cancel", json={"discard_pass2_frames": True}).status_code == 409
    finally:
        server.hub.active_stitches.remove(sid)

    # Restore Pass 2 STL to test pause -> ready_to_stitch -> discard cleanup
    trimesh.creation.box((140, 140, 108)).export(sdir / "output" / "pass2_calibrated_part_mm.stl")
    _add_pass2_frames(isolated_env, sid, good=2, bad=0)
    r_pause = client.post(f"/api/sessions/{sid}/flip-pass/cancel", json={"discard_pass2_frames": False})
    assert r_pause.status_code == 200
    assert r_pause.json()["active_scan_pass"] == 1
    assert r_pause.json()["flip_pass"]["status"] == "ready_to_stitch"

    r_discard = client.post(f"/api/sessions/{sid}/flip-pass/cancel", json={"discard_pass2_frames": True})
    assert r_discard.status_code == 200
    assert r_discard.json()["active_scan_pass"] == 1
    assert r_discard.json()["flip_pass"] is None
    assert not (sdir / "output" / "pass2_calibrated_part_mm.stl").exists()
    assert len(_read_session(isolated_env, sid)["frames"]) == 6
