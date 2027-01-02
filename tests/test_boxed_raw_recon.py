# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & dispatch tests for 2-pass boxed RealityKit `.raw` OBB reconstruction."""

from __future__ import annotations

import asyncio
import json
import math
import os
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from backend import server
from backend.recon_engine import boxed_raw
from backend.recon_engine.contracts import EngineCapabilities

ROOT = Path(__file__).resolve().parents[1]


def _euler_xyz_matrix(rx_deg: float, ry_deg: float, rz_deg: float) -> np.ndarray:
    rx, ry, rz = math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    Rx = np.array([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=np.float64)
    Ry = np.array([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=np.float64)
    Rz = np.array([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    return Rz @ Ry @ Rx


def _make_synthetic_rig_scan(
    tmp_path: Path,
    *,
    scale_mm_per_rk: float = 980.0,
    rot_deg: tuple[float, float, float] = (31.0, -24.0, 52.0),
    t_mm: tuple[float, float, float] = (14.5, -9.2, 18.0),
    single_ring: bool = False,
    add_outlier_pose: bool = False,
    write_ply: bool = False,
) -> Dict[str, Any]:
    """Generate synthetic Pass-1 RK poses + point cloud + matching ArUco mat poses."""
    R_rk_to_mat = _euler_xyz_matrix(*rot_deg)
    t_vec = np.array(t_mm, dtype=np.float64)

    def mat_to_rk(pts_mat: np.ndarray) -> np.ndarray:
        return ((pts_mat - t_vec[None, :]) @ R_rk_to_mat) / scale_mm_per_rk

    # Camera dome in mat mm frame (2 rings or 1 coplanar ring)
    rings = [30.0] if single_ring else [22.0, 50.0]
    cam_centers_mat: List[np.ndarray] = []
    fnames: List[str] = []
    idx = 0
    for el_deg in rings:
        el = math.radians(el_deg)
        for j in range(10):
            az = 2.0 * math.pi * float(j) / 10.0
            r_cam = 260.0
            cam_centers_mat.append(
                np.array(
                    [
                        r_cam * math.cos(el) * math.cos(az),
                        r_cam * math.cos(el) * math.sin(az),
                        r_cam * math.sin(el),
                    ],
                    dtype=np.float64,
                )
            )
            fnames.append(f"frame_{idx:03d}.jpg")
            idx += 1

    cam_mat_arr = np.vstack(cam_centers_mat)
    cam_rk_arr = mat_to_rk(cam_mat_arr)
    if add_outlier_pose:
        cam_rk_arr[0] += np.array([0.45, -0.35, 0.25], dtype=np.float64)

    rk_poses_payload = {
        "poses": [
            {
                "id": i,
                "filename": fnames[i],
                "position": cam_rk_arr[i].tolist(),
                "rotation_quat_xyzw": [0.0, 0.0, 0.0, 1.0],
            }
            for i in range(len(fnames))
        ]
    }
    rk_poses_path = tmp_path / "pass1_rk_poses.json"
    rk_poses_path.write_text(json.dumps(rk_poses_payload), encoding="utf-8")

    aruco_poses: Dict[str, Dict[str, Any]] = {}
    for i, fname in enumerate(fnames):
        T = np.eye(4, dtype=np.float64)
        # Camera optical center in mat frame is -R.T @ t -> with R=I, t = -C
        T[:3, 3] = -cam_mat_arr[i]
        aruco_poses[fname] = {"pose_valid": True, "T_mat_to_cam": T.tolist()}

    # Point cloud: part inside [-30..35, -25..28, 2..48] mm + platter z=0 + room clutter
    rng = np.random.default_rng(1234)
    part_pts = np.column_stack(
        [
            rng.uniform(-30.0, 35.0, size=600),
            rng.uniform(-25.0, 28.0, size=600),
            rng.uniform(2.0, 48.0, size=600),
        ]
    )
    platter_angles = rng.uniform(0.0, 2.0 * math.pi, size=400)
    platter_r = rng.uniform(10.0, 88.0, size=400)
    platter_pts = np.column_stack(
        [
            platter_r * np.cos(platter_angles),
            platter_r * np.sin(platter_angles),
            rng.uniform(-0.25, 0.25, size=400),
        ]
    )
    clutter_pts = np.column_stack(
        [
            rng.uniform(260.0, 420.0, size=120),
            rng.uniform(-380.0, 380.0, size=120),
            rng.uniform(5.0, 95.0, size=120),
        ]
    )
    ceiling_pts = np.column_stack(
        [
            rng.uniform(-20.0, 20.0, size=20),
            rng.uniform(-20.0, 20.0, size=20),
            rng.uniform(850.0, 950.0, size=20),
        ]
    )
    all_mat = np.vstack([part_pts, platter_pts, clutter_pts, ceiling_pts])
    all_rk = mat_to_rk(all_mat)

    if write_ply:
        pc_path = tmp_path / "pass1_pc.ply"
        header = (
            "ply\n"
            "format binary_little_endian 1.0\n"
            f"element vertex {len(all_rk)}\n"
            "property float x\n"
            "property float y\n"
            "property float z\n"
            "property uchar red\n"
            "property uchar green\n"
            "property uchar blue\n"
            "end_header\n"
        ).encode("ascii")
        body = bytearray()
        for pt in all_rk:
            body.extend(struct.pack("<fffBBB", float(pt[0]), float(pt[1]), float(pt[2]), 180, 190, 200))
        pc_path.write_bytes(header + bytes(body))
    else:
        pc_path = tmp_path / "pass1_pc.json"
        pc_path.write_text(json.dumps({"point_count": len(all_rk), "points": all_rk.tolist()}), encoding="utf-8")

    return {
        "rk_poses_path": rk_poses_path,
        "pc_path": pc_path,
        "aruco_poses": aruco_poses,
        "R_rk_to_mat": R_rk_to_mat,
        "t_mm": t_vec,
        "scale": scale_mm_per_rk,
        "fnames": fnames,
    }


def test_quat_rotation_roundtrip_and_180_deg_cases() -> None:
    """Verify SO(3) <-> quat_xyzw round-trip across arbitrary and 180-degree rotations."""
    cases = [
        (0.0, 0.0, 0.0),
        (180.0, 0.0, 0.0),
        (0.0, 180.0, 0.0),
        (0.0, 0.0, 180.0),
        (37.5, -62.25, 141.0),
        (-125.0, 88.0, -19.5),
    ]
    for angles in cases:
        R = _euler_xyz_matrix(*angles)
        q = boxed_raw.rotation_matrix_to_quat_xyzw(R)
        assert len(q) == 4
        assert abs(math.sqrt(sum(c * c for c in q)) - 1.0) < 1e-12
        R_rt = boxed_raw.quat_xyzw_to_rotation_matrix(q)
        assert np.allclose(R_rt, R, atol=1e-10)


def test_sim3_to_platter_obb_and_z_floor_crop(tmp_path: Path) -> None:
    """Verify Sim(3) -> platter-aligned OBB math, exact z_platter + 0.5 mm crop, and corner round-trip."""
    scene = _make_synthetic_rig_scan(tmp_path, add_outlier_pose=True)
    bbox_path = tmp_path / "rk_bbox.json"

    written, diag = boxed_raw.build_and_write_bbox_json(
        scene["rk_poses_path"],
        bbox_path,
        point_cloud_path=scene["pc_path"],
        frame_aruco_poses=scene["aruco_poses"],
        preset_name="standard",
        z_platter_mm=0.0,
        z_floor_clearance_mm=0.5,
    )
    assert written == bbox_path and bbox_path.is_file()
    assert diag["ok"] is True
    assert diag["summary"]["sim3_source"] == "aruco"
    assert diag["summary"]["sim3_rms_mm"] < 0.05
    assert diag["summary"]["sim3_inliers"] == 19  # 1 synthetic outlier rejected cleanly

    data = json.loads(bbox_path.read_text(encoding="utf-8"))
    mb = data["mat_bounds_mm"]
    # Exact z_platter + 0.5 mm bottom crop to exclude platter/mat surface
    assert mb["z_min"] == pytest.approx(0.5, abs=1e-3)
    # Z top covers the 48 mm part + safety margin, NOT the 900 mm ceiling floater
    assert 55.0 <= mb["z_max"] <= 80.0
    # XY tightly wraps [-30..35, -25..28] + margin, strictly inside mat radius + safety margin
    assert -60.0 <= mb["x_min"] <= -35.0
    assert 40.0 <= mb["x_max"] <= 65.0
    assert -55.0 <= mb["y_min"] <= -30.0
    assert 33.0 <= mb["y_max"] <= 60.0

    # All 8 RealityKit OBB corners transformed by Sim(3) must match mat_bounds_mm corners exactly
    corners_rk = boxed_raw.obb_corners_world(
        data["center"],
        data["extent"],
        data["rotation_quat_xyzw"],
    )
    corners_mat = (scene["scale"] * (corners_rk @ scene["R_rk_to_mat"].T)) + scene["t_mm"][None, :]
    assert corners_mat[:, 0].min() == pytest.approx(mb["x_min"], abs=1e-2)
    assert corners_mat[:, 0].max() == pytest.approx(mb["x_max"], abs=1e-2)
    assert corners_mat[:, 1].min() == pytest.approx(mb["y_min"], abs=1e-2)
    assert corners_mat[:, 1].max() == pytest.approx(mb["y_max"], abs=1e-2)
    assert corners_mat[:, 2].min() == pytest.approx(mb["z_min"], abs=1e-2)
    assert corners_mat[:, 2].max() == pytest.approx(mb["z_max"], abs=1e-2)


def test_single_ring_coplanar_sim3_and_binary_ply_point_cloud(tmp_path: Path) -> None:
    """Single-ring turntable poses and binary_little_endian PLY point clouds produce an exact OBB."""
    scene = _make_synthetic_rig_scan(tmp_path, single_ring=True, write_ply=True)
    obb, diag = boxed_raw.compute_platter_aligned_obb(
        scene["rk_poses_path"],
        point_cloud_path=scene["pc_path"],
        frame_aruco_poses=scene["aruco_poses"],
        preset_name="standard",
    )
    assert obb is not None
    assert diag["ok"] is True
    assert diag["summary"]["sim3_rms_mm"] < 0.05
    assert obb["mat_bounds_mm"]["z_min"] == pytest.approx(0.5, abs=1e-3)


def test_sim3_falls_back_to_rig_camera_poses_when_aruco_missing(tmp_path: Path) -> None:
    """When ArUco poses are unavailable, calibrated rig camera poses still solve Sim(3) cleanly."""
    scene = _make_synthetic_rig_scan(tmp_path)
    rig_poses = {
        fname: {"camera_center_mm": (-np.asarray(p["T_mat_to_cam"])[:3, 3]).tolist()}
        for fname, p in scene["aruco_poses"].items()
    }
    obb, diag = boxed_raw.compute_platter_aligned_obb(
        scene["rk_poses_path"],
        point_cloud_path=scene["pc_path"],
        frame_aruco_poses=None,
        rig_camera_poses_mm=rig_poses,
        preset_name="standard",
    )
    assert obb is not None
    assert diag["ok"] is True
    assert diag["summary"]["sim3_source"] == "rig"


def test_safe_fallback_returns_none_on_sim3_or_pointcloud_failure(tmp_path: Path) -> None:
    """Unreliable Sim(3), missing/sparse point clouds, degenerate poses, or symlinks cleanly return None."""
    scene = _make_synthetic_rig_scan(tmp_path)

    # 1. Corrupted/random camera correspondences -> high Sim(3) RMS -> None
    rng = np.random.default_rng(99)
    bad_aruco = {
        fname: {"camera_center_mm": rng.uniform(-300.0, 300.0, size=3).tolist()}
        for fname in scene["fnames"]
    }
    out_bad = tmp_path / "should_not_exist_1.json"
    written1, diag1 = boxed_raw.build_and_write_bbox_json(
        scene["rk_poses_path"],
        out_bad,
        point_cloud_path=scene["pc_path"],
        frame_aruco_poses=bad_aruco,
    )
    assert written1 is None
    assert not out_bad.exists()
    assert diag1["ok"] is False
    assert diag1["reason"].startswith("sim3_failed:")

    # 2. Too few matched poses (< 4) -> None
    few_aruco = {k: scene["aruco_poses"][k] for k in scene["fnames"][:3]}
    obb2, diag2 = boxed_raw.compute_platter_aligned_obb(
        scene["rk_poses_path"],
        point_cloud_path=scene["pc_path"],
        frame_aruco_poses=few_aruco,
    )
    assert obb2 is None
    assert "only_3_matched_poses" in diag2["reason"]

    # 3. Missing point cloud -> None
    obb3, diag3 = boxed_raw.compute_platter_aligned_obb(
        scene["rk_poses_path"],
        point_cloud_path=tmp_path / "missing_pc.json",
        frame_aruco_poses=scene["aruco_poses"],
    )
    assert obb3 is None
    assert diag3["reason"] == "point_cloud_missing_or_sparse"

    # 4. Point cloud containing only platter-level noise (no part above z_platter + 0.5 mm) -> None
    flat_rk = np.zeros((40, 3), dtype=np.float64)
    flat_pc = tmp_path / "flat_pc.json"
    flat_pc.write_text(json.dumps({"points": flat_rk.tolist()}), encoding="utf-8")
    obb4, diag4 = boxed_raw.compute_platter_aligned_obb(
        scene["rk_poses_path"],
        point_cloud_path=flat_pc,
        frame_aruco_poses=scene["aruco_poses"],
        z_platter_mm=500.0,  # everything below platter
    )
    assert obb4 is None
    assert diag4["reason"].startswith("insufficient_part_points")

    # 5. Symlinked output path refused cleanly
    real_target = tmp_path / "real.json"
    link_target = tmp_path / "link_bbox.json"
    link_target.symlink_to(real_target)
    written5, diag5 = boxed_raw.build_and_write_bbox_json(
        scene["rk_poses_path"],
        link_target,
        point_cloud_path=scene["pc_path"],
        frame_aruco_poses=scene["aruco_poses"],
    )
    assert written5 is None
    assert diag5["reason"] == "symlink_bbox_output_refused"


def _seed_session_frames(tmp_path: Path, sid: str, n_frames: int) -> None:
    frames_dir = tmp_path / sid / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    sess_path = tmp_path / sid / "session.json"
    sess = json.loads(sess_path.read_text(encoding="utf-8"))
    sess["frames"] = [
        {
            "id": f"f{i}",
            "filename": f"f{i}.jpg",
            "path": str(frames_dir / f"f{i}.jpg"),
            "analysis": {"verdict": "pass"},
        }
        for i in range(n_frames)
    ]
    sess_path.write_text(json.dumps(sess), encoding="utf-8")


def test_poly_budget_routing_above_and_below_250k_and_cad_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """max_polys > 250k routes to boxed `.raw`; <= 250k or cad_fast=True stays on `.custom`."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *a, **kw: None)
    monkeypatch.setattr(
        server,
        "get_host_resources",
        lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 10240.0},
    )

    async def _caps() -> EngineCapabilities:
        return EngineCapabilities(
            ready=True,
            abi=2,
            custom_detail_supported=True,
            cad_fast_supported=True,
            checkpoint_supported=True,
            export_poses_supported=True,
            vision_masking=False,
        )

    monkeypatch.setattr(server.hub, "probe_swift_engine_capabilities", _caps)

    async def _fake_run_recon(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(server, "_run_reconstruction_pipeline", _fake_run_recon)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Boxed Raw Routing"}).json()["id"]
        _seed_session_frames(tmp_path, sid, 12)

        # 1. <= 250k stays on .custom
        for budget in (150_000, 250_000):
            server.hub.active_jobs.pop(sid, None)
            r = client.post(
                f"/api/sessions/{sid}/reconstruct",
                json={"engine": "realitykit", "detail": "full", "max_polys": budget},
            )
            assert r.status_code == 200
            b = r.json()
            assert b["detail"] == "custom"
            assert b["max_polys"] == budget
            assert b["boxed_raw_requested"] is False

        # 2. > 250k routes to single-pass undecimated .raw by default (boxed opt-in via use_boxed_raw=True)
        for budget in (250_001, 350_000, 1_000_000, 5_000_000):
            server.hub.active_jobs.pop(sid, None)
            r = client.post(
                f"/api/sessions/{sid}/reconstruct",
                json={"engine": "realitykit", "detail": "full", "max_polys": budget},
            )
            assert r.status_code == 200
            b = r.json()
            assert b["detail"] == "raw"
            assert b["max_polys"] == budget
            assert b["high_poly_raw_requested"] is True
            assert b["boxed_raw_requested"] is False
            assert b["cad_fast"] is False
            assert 3024 <= b["max_image_dim"] <= 3600

        # 3. Explicit detail="custom" with > 250k (and cad_fast=False) also upgrades to single-pass .raw
        server.hub.active_jobs.pop(sid, None)
        r_cust = client.post(
            f"/api/sessions/{sid}/reconstruct",
            json={"engine": "realitykit", "detail": "custom", "max_polys": 500_000},
        )
        assert r_cust.status_code == 200
        assert r_cust.json()["detail"] == "raw"
        assert r_cust.json()["high_poly_raw_requested"] is True
        assert r_cust.json()["boxed_raw_requested"] is False

        # 3b. Opt-in use_boxed_raw=True enables 2-pass boxed .raw
        server.hub.active_jobs.pop(sid, None)
        r_opt = client.post(
            f"/api/sessions/{sid}/reconstruct",
            json={"engine": "realitykit", "detail": "full", "max_polys": 500_000, "use_boxed_raw": True},
        )
        assert r_opt.status_code == 200
        assert r_opt.json()["detail"] == "raw"
        assert r_opt.json()["high_poly_raw_requested"] is True
        assert r_opt.json()["boxed_raw_requested"] is True

        # 4. Explicit cad_fast=True stays on .custom even above 250k
        server.hub.active_jobs.pop(sid, None)
        r_cf = client.post(
            f"/api/sessions/{sid}/reconstruct",
            json={"engine": "realitykit", "detail": "full", "max_polys": 500_000, "cad_fast": True},
        )
        assert r_cf.status_code == 200
        assert r_cf.json()["detail"] == "custom"
        assert r_cf.json()["cad_fast"] is True
        assert r_cf.json()["boxed_raw_requested"] is False

        # 5. extreme_multi preset (detail="raw", max_polys=1_000_000) enables single-pass high_poly .raw
        server.hub.active_jobs.pop(sid, None)
        r_pre = client.post(
            f"/api/sessions/{sid}/reconstruct",
            json={"engine": "realitykit", "preset": "extreme_multi"},
        )
        assert r_pre.status_code == 200
        assert r_pre.json()["detail"] == "raw"
        assert r_pre.json()["high_poly_raw_requested"] is True
        assert r_pre.json()["boxed_raw_requested"] is False
        assert 3024 <= r_pre.json()["max_image_dim"] <= 3600


def test_16gb_rackmac_pixel_cap_and_unsafe_raw_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """16 GB RackMac caps boxed .raw to 3024–3600 px while keeping unboxed/unclamped allow_unsafe_raw guard."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *a, **kw: None)

    async def _caps() -> EngineCapabilities:
        return EngineCapabilities(
            ready=True,
            abi=2,
            custom_detail_supported=True,
            export_poses_supported=True,
        )

    monkeypatch.setattr(server.hub, "probe_swift_engine_capabilities", _caps)
    monkeypatch.setattr(server.hub, "broadcast", lambda *_a, **_kw: asyncio.sleep(0))

    class _DummyTask:
        def add_done_callback(self, _cb: Any) -> None:
            return None

    def _fake_submit(**kw: Any) -> _DummyTask:
        coro = kw["coro_factory"]()
        coro.close()
        return _DummyTask()

    monkeypatch.setattr(server.heavy_job_runner, "submit", _fake_submit)

    def _make_data(n: int) -> Dict[str, Any]:
        return {
            "id": "scan_cap",
            "name": "Cap Test",
            "frames": [
                {"id": f"f{i}", "filename": f"f{i}.jpg", "analysis": {"verdict": "pass"}}
                for i in range(n)
            ],
        }

    async def _run() -> None:
        # 1. 16 GB host + 48 frames + max_polys=2M -> single-pass .raw safely capped to 3600 px (allowed)
        monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9000.0})
        server.hub.active_jobs.clear()
        job_48 = await server._launch_reconstruction_job(
            "scan_cap",
            {"engine": "realitykit", "detail": "full", "max_polys": 2_000_000},
            preloaded_data=_make_data(48),
        )
        assert job_48["detail"] == "raw"
        assert job_48["high_poly_raw_requested"] is True
        assert job_48["boxed_raw_requested"] is False
        assert job_48["max_image_dim"] == 3600

        # 2. 16 GB host + 96 frames + max_polys=2M -> single-pass .raw capped tighter to 3024 px
        server.hub.active_jobs.clear()
        job_96 = await server._launch_reconstruction_job(
            "scan_cap",
            {"engine": "realitykit", "detail": "full", "max_polys": 2_000_000},
            preloaded_data=_make_data(96),
        )
        assert job_96["detail"] == "raw"
        assert job_96["high_poly_raw_requested"] is True
        assert job_96["boxed_raw_requested"] is False
        assert job_96["max_image_dim"] == 3024

        # 3. 32 GB host + 48 frames + max_polys=2M -> allows 4032 px
        monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 32768.0, "ram_available_mb": 20000.0})
        server.hub.active_jobs.clear()
        job_32g = await server._launch_reconstruction_job(
            "scan_cap",
            {"engine": "realitykit", "detail": "full", "max_polys": 2_000_000},
            preloaded_data=_make_data(48),
        )
        assert job_32g["detail"] == "raw"
        assert job_32g["high_poly_raw_requested"] is True
        assert job_32g["boxed_raw_requested"] is False
        assert job_32g["max_image_dim"] == 4032

        # 4. 16 GB host + 48 frames + explicit unclamped max_image_dim=0 without allow_unsafe_raw -> HTTP 400
        monkeypatch.setattr(server, "get_host_resources", lambda: {"ram_total_mb": 16384.0, "ram_available_mb": 9000.0})
        server.hub.active_jobs.clear()
        with pytest.raises(HTTPException) as exc_unclamped:
            await server._launch_reconstruction_job(
                "scan_cap",
                {"engine": "realitykit", "detail": "raw", "max_polys": 2_000_000, "max_image_dim": 0},
                preloaded_data=_make_data(48),
            )
        assert exc_unclamped.value.status_code == 400

        # 5. 16 GB host + 48 frames + unboxed detail="raw" without allow_unsafe_raw -> HTTP 400
        server.hub.active_jobs.clear()
        with pytest.raises(HTTPException) as exc_raw:
            await server._launch_reconstruction_job(
                "scan_cap",
                {"engine": "realitykit", "detail": "raw"},
                preloaded_data=_make_data(48),
            )
        assert exc_raw.value.status_code == 400

        # 6. Non-boolean allow_unsafe_raw ("false") must be rejected strictly with HTTP 400
        server.hub.active_jobs.clear()
        with pytest.raises(HTTPException) as exc_nonbool:
            await server._launch_reconstruction_job(
                "scan_cap",
                {"engine": "realitykit", "detail": "raw", "max_image_dim": 0, "allow_unsafe_raw": "false"},
                preloaded_data=_make_data(48),
            )
        assert exc_nonbool.value.status_code == 400
        assert "allow_unsafe_raw must be a boolean" in str(exc_nonbool.value.detail)

    asyncio.run(_run())


def test_two_pass_boxed_raw_pipeline_dispatch_and_fallback_telemetry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Pass-1 -> boxed_raw OBB -> Pass-2 `--bbox-json` dispatch, telemetry, and Sim(3) fallback."""
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    monkeypatch.setattr(server, "verify_swift_engine_binary", lambda *a, **kw: None)
    monkeypatch.setattr(server.hub, "broadcast", lambda *_a, **_kw: asyncio.sleep(0))

    scene = _make_synthetic_rig_scan(tmp_path)
    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Two Pass Boxed Raw"}).json()["id"]

    frames_dir = tmp_path / sid / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    frames: List[Dict[str, Any]] = []
    for i, fname in enumerate(scene["fnames"][:10]):
        fp = frames_dir / fname
        Image.new("RGB", (64, 64), color=(110, 120, 130)).save(fp, format="JPEG")
        frames.append(
            {
                "id": f"f{i}",
                "filename": fname,
                "analysis": {
                    "verdict": "pass",
                    "quality": {"mean_luma": 125.0},
                    "pose": scene["aruco_poses"][fname],
                },
            }
        )
    sdata = server._load_session(sid)
    sdata["frames"] = frames
    server._save_session(sid, sdata)

    # Map Pass-1 RK poses to the staged filenames (`frame_0000_...`) the pipeline creates, or keep matching stems.
    # boxed_raw matches by stem/basename too; let's have the fake engine read staged input dir filenames!
    invocations_log = tmp_path / "invocations.json"
    mode_flag = tmp_path / "fake_mode.txt"
    mode_flag.write_text("good", encoding="utf-8")

    # Map original filename -> RK position from scene
    rk_pos_by_orig = {
        p["filename"]: p["position"]
        for p in json.loads(scene["rk_poses_path"].read_text(encoding="utf-8"))["poses"]
    }
    pc_points = json.loads(scene["pc_path"].read_text(encoding="utf-8"))["points"]
    scene_map_path = tmp_path / "scene_map.json"
    scene_map_path.write_text(
        json.dumps({"rk_pos_by_orig": rk_pos_by_orig, "points": pc_points}),
        encoding="utf-8",
    )

    fake_engine = tmp_path / "orbitscan-engine"
    fake_engine.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
if "--check" in args:
    print(json.dumps({{
        "ready": True, "abi": 2, "custom_detail_supported": True,
        "poses_only_supported": True, "bbox_json_supported": True, "point_cloud_supported": True
    }}))
    sys.exit(0)
log_path = pathlib.Path({str(invocations_log)!r})
prev = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else []
prev.append(args)
log_path.write_text(json.dumps(prev), encoding="utf-8")

in_dir = pathlib.Path(args[args.index("--input-dir") + 1])
out_dir = pathlib.Path(args[args.index("--output-dir") + 1])
scene_map = json.loads(pathlib.Path({str(scene_map_path)!r}).read_text(encoding="utf-8"))
mode = pathlib.Path({str(mode_flag)!r}).read_text(encoding="utf-8").strip()

if "--poses-only" in args:
    poses_out = pathlib.Path(args[args.index("--export-poses") + 1])
    pc_out = pathlib.Path(args[args.index("--point-cloud-out") + 1])
    staged_imgs = sorted(p.name for p in in_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    recs = []
    for idx, name in enumerate(staged_imgs):
        pos = None
        for orig, p_xyz in scene_map["rk_pos_by_orig"].items():
            if name.endswith(orig):
                pos = p_xyz
                break
        if pos is None:
            pos = [float(idx), 0.0, 0.0]
        if mode == "corrupt_sim3":
            pos = [float(idx * 7 % 5), float((idx * 13) % 9), float(idx * 3 % 4)]
        recs.append({{"id": idx, "filename": name, "position": pos, "rotation_quat_xyzw": [0.0, 0.0, 0.0, 1.0]}})
    poses_out.parent.mkdir(parents=True, exist_ok=True)
    poses_out.write_text(json.dumps({{"poses": recs}}), encoding="utf-8")
    pc_out.parent.mkdir(parents=True, exist_ok=True)
    pc_out.write_text(json.dumps({{"point_count": len(scene_map["points"]), "points": scene_map["points"]}}), encoding="utf-8")
    print(json.dumps({{"event": "progress", "fraction": 1.0}}), flush=True)
    print(json.dumps({{"event": "completed", "poses_only": True, "poses_count": len(recs)}}), flush=True)
    sys.exit(0)

(out_dir / "obj").mkdir(parents=True, exist_ok=True)
(out_dir / "obj" / "model.obj").write_text("v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n", encoding="utf-8")
if "--export-poses" in args:
    staged_imgs = sorted(p.name for p in in_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
    p2_recs = []
    for idx, name in enumerate(staged_imgs):
        pos = None
        for orig, p_xyz in scene_map["rk_pos_by_orig"].items():
            if name.endswith(orig):
                pos = list(p_xyz)
                break
        if pos is None:
            pos = [float(idx), 0.0, 0.0]
        if mode == "drift_pass2":
            pos[1] += 0.2405
        p2_recs.append({{"id": idx, "filename": name, "position": pos, "rotation_quat_xyzw": [0.0, 0.0, 0.0, 1.0]}})
    pathlib.Path(args[args.index("--export-poses") + 1]).write_text(json.dumps({{"poses": p2_recs}}), encoding="utf-8")
print(json.dumps({{"event": "progress", "fraction": 0.5}}), flush=True)
print(json.dumps({{"event": "completed", "bbox_applied": "--bbox-json" in args}}), flush=True)
""",
        encoding="utf-8",
    )
    os.chmod(fake_engine, 0o755)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_engine)

    def _fake_calibrate(obj_dir: Path, out_dir: Path, **_kw: Any) -> Dict[str, Any]:
        out_dir.mkdir(parents=True, exist_ok=True)
        stl_fp = out_dir / "calibrated_part_mm.stl"
        stl_fp.write_bytes(b"solid m\nendsolid m\n")
        return {
            "calibrated": True,
            "dimensions_mm": {"x": 65.0, "y": 53.0, "z": 48.0},
            "outputs": {"stl": str(stl_fp)},
        }

    monkeypatch.setattr(server, "calibrate_and_export_mesh", _fake_calibrate)

    caps_v2 = EngineCapabilities(
        ready=True,
        abi=2,
        custom_detail_supported=True,
        cad_fast_supported=True,
        checkpoint_supported=True,
        export_poses_supported=True,
        raw={"poses_only_supported": True, "bbox_json_supported": True},
    )

    async def _run_both() -> None:
        # Case A: Happy path -> Pass 1 (--poses-only + --point-cloud-out) + Pass 2 (--detail raw + --bbox-json)
        server.hub.active_jobs[sid] = {
            "status": "running",
            "stage": "staging",
            "progress": 0.02,
            "boxed_raw_requested": True,
            "boxed_raw_used": False,
            "bbox_summary": None,
            "boxed_raw_fallback_reason": None,
            "log": ["init"],
        }
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="raw",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=3600,
            detect_aruco_mat=True,
            cad_fast=False,
            max_polys=2_000_000,
            engine_capabilities=caps_v2,
        )
        inv = json.loads(invocations_log.read_text(encoding="utf-8"))
        assert len(inv) == 2
        p1_args, p2_args = inv[0], inv[1]
        assert "--poses-only" in p1_args
        assert "--point-cloud-out" in p1_args
        assert "--export-poses" in p1_args
        assert "--bbox-json" not in p1_args
        assert "--detail" in p2_args and p2_args[p2_args.index("--detail") + 1] == "raw"
        assert "--bbox-json" in p2_args
        assert "--cad-fast" not in p2_args
        bbox_file = Path(p2_args[p2_args.index("--bbox-json") + 1])
        assert bbox_file.is_file()
        bbox_json = json.loads(bbox_file.read_text(encoding="utf-8"))
        assert len(bbox_json["center"]) == 3
        assert len(bbox_json["extent"]) == 3
        assert len(bbox_json["rotation_quat_xyzw"]) == 4

        saved = server._load_session(sid)["reconstruction"]
        assert saved["boxed_raw_used"] is True
        assert saved["boxed_raw_fallback_reason"] is None
        assert isinstance(saved["bbox_summary"], dict)
        assert saved["bbox_summary"]["mat_bounds_mm"]["z_min"] == pytest.approx(-10.0, abs=1e-3)

        # Case B: Sim(3) fails in Pass 1 -> safe fallback to unboxed .raw with telemetry reason
        invocations_log.unlink()
        mode_flag.write_text("corrupt_sim3", encoding="utf-8")
        server.hub.active_jobs[sid] = {
            "status": "running",
            "stage": "staging",
            "progress": 0.02,
            "boxed_raw_requested": True,
            "boxed_raw_used": False,
            "bbox_summary": None,
            "boxed_raw_fallback_reason": None,
            "log": ["init"],
        }
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="raw",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=3600,
            detect_aruco_mat=True,
            cad_fast=False,
            max_polys=2_000_000,
            engine_capabilities=caps_v2,
        )
        inv_fb = json.loads(invocations_log.read_text(encoding="utf-8"))
        assert len(inv_fb) == 2
        assert "--poses-only" in inv_fb[0]
        assert "--bbox-json" not in inv_fb[1]
        saved_fb = server._load_session(sid)["reconstruction"]
        assert saved_fb["boxed_raw_used"] is False
        assert saved_fb["bbox_summary"] is None
        assert isinstance(saved_fb["boxed_raw_fallback_reason"], str)
        assert saved_fb["boxed_raw_fallback_reason"].startswith("sim3_failed:")

        # Case C: Pass-2 frame drifts (+103 mm equivalent in Y) -> automatic fallback to unboxed .raw
        invocations_log.unlink()
        mode_flag.write_text("drift_pass2", encoding="utf-8")
        server.hub.active_jobs[sid] = {
            "status": "running",
            "stage": "staging",
            "progress": 0.02,
            "boxed_raw_requested": True,
            "boxed_raw_used": False,
            "bbox_summary": None,
            "boxed_raw_fallback_reason": None,
            "log": ["init"],
        }
        await server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="realitykit",
            detail="raw",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            cpu_mode="max",
            max_image_dim=3600,
            detect_aruco_mat=True,
            cad_fast=False,
            max_polys=2_000_000,
            engine_capabilities=caps_v2,
        )
        inv_drift = json.loads(invocations_log.read_text(encoding="utf-8"))
        assert len(inv_drift) == 3  # Pass 1, Pass 2 boxed (rejected), Pass 3 unboxed fallback
        assert "--poses-only" in inv_drift[0]
        assert "--bbox-json" in inv_drift[1]
        assert "--bbox-json" not in inv_drift[2]
        saved_drift = server._load_session(sid)["reconstruction"]
        assert saved_drift["boxed_raw_used"] is False
        assert str(saved_drift["boxed_raw_fallback_reason"]).startswith("pass2_frame_drift_")

    asyncio.run(_run_both())


def test_swift_cli_boxed_raw_flags_and_validation(tmp_path: Path) -> None:
    """Smoke-test compiled orbitscan-engine CLI flags, --check capabilities, and --bbox-json validation."""
    if sys.platform != "darwin":
        pytest.skip("macOS only")
    candidates = [
        ROOT / "swift-engine" / ".build" / "debug" / "orbitscan-engine",
        ROOT / "swift-engine" / ".build" / "release" / "orbitscan-engine",
    ]
    engine = next((c for c in candidates if c.is_file()), None)
    if engine is None:
        pytest.skip("orbitscan-engine binary not built")

    # 1. --check reports new capability flags while remaining ABI v2
    chk = subprocess.run([str(engine), "--check"], capture_output=True, text=True, timeout=30)
    assert chk.returncode == 0
    ev = json.loads(chk.stdout.strip().splitlines()[0])
    assert ev["abi"] == 2
    assert ev["poses_only_supported"] is True
    assert ev["point_cloud_supported"] is True
    assert ev["bbox_json_supported"] is True

    # 2. Usage message advertises the new Pass-1 and Pass-2 flags
    usage = subprocess.run([str(engine)], capture_output=True, text=True, timeout=30)
    assert usage.returncode == 2
    usage_msg = json.loads(usage.stdout.strip().splitlines()[0])["message"]
    for flag in ("--poses-only", "--point-cloud-out", "--bbox-json"):
        assert flag in usage_msg

    # 3. Invalid --bbox-json fails closed with exit 1
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    bad_bbox = tmp_path / "bad_bbox.json"
    bad_bbox.write_text(json.dumps({"center": [0, 0, 0], "extent": [-1, 1, 1], "rotation_quat_xyzw": [0, 0, 0, 1]}))
    proc_bad = subprocess.run(
        [str(engine), "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--detail", "raw", "--bbox-json", str(bad_bbox)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_bad.returncode == 1
    err_ev = json.loads(proc_bad.stdout.strip().splitlines()[0])
    assert err_ev["event"] == "error"
    assert "bbox" in err_ev["message"].lower()

    # 4. Symlinked --bbox-json rejected before loading
    link_bbox = tmp_path / "link_bbox.json"
    link_bbox.symlink_to(bad_bbox)
    proc_sym = subprocess.run(
        [str(engine), "--input-dir", str(in_dir), "--output-dir", str(out_dir), "--bbox-json", str(link_bbox)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc_sym.returncode == 1
    sym_ev = json.loads(proc_sym.stdout.strip().splitlines()[0])
    assert "symlink" in sym_ev["message"].lower()


def test_swift_obb_preserves_world_space_center() -> None:
    """BoxedRawHelpers.swift must pass world-space `parsed.center` directly to BoundingBox (never pre-rotate)."""
    swift_src = (ROOT / "swift-engine" / "Sources" / "OrbitScanEngine" / "BoxedRawHelpers.swift").read_text(encoding="utf-8")
    assert "BoundingBox(min: parsed.center - half, max: parsed.center + half)" in swift_src
    assert "parsed.rotation.inverse.act(parsed.center)" not in swift_src
    assert "let localCenter" not in swift_src


def test_verify_pass2_boxed_raw_alignment_detects_drift(tmp_path: Path) -> None:
    """Pass-2 median pose shift > 15 mm triggers fallback; aligned Pass-2 passes cleanly."""
    p1 = tmp_path / "p1.json"
    p2_ok = tmp_path / "p2_ok.json"
    p2_drift = tmp_path / "p2_drift.json"

    base_poses = [
        {"id": i, "filename": f"f{i}.jpg", "position": [0.1 * i, 0.2, 0.3], "rotation_quat_xyzw": [0, 0, 0, 1]}
        for i in range(6)
    ]
    drifted_poses = [
        {"id": i, "filename": f"f{i}.jpg", "position": [0.1 * i, 0.2 + 0.2405, 0.3], "rotation_quat_xyzw": [0, 0, 0, 1]}
        for i in range(6)
    ]
    p1.write_text(json.dumps({"poses": base_poses}), encoding="utf-8")
    p2_ok.write_text(json.dumps({"poses": base_poses}), encoding="utf-8")
    p2_drift.write_text(json.dumps({"poses": drifted_poses}), encoding="utf-8")

    summary = {"sim3": {"scale_mm_per_rk": 420.0}}
    ok_res = boxed_raw.verify_pass2_boxed_raw_alignment(p1, p2_ok, summary, max_drift_mm=15.0)
    assert ok_res["ok"] is True
    assert ok_res["drift_mm"] == pytest.approx(0.0, abs=1e-3)

    drift_res = boxed_raw.verify_pass2_boxed_raw_alignment(p1, p2_drift, summary, max_drift_mm=15.0)
    assert drift_res["ok"] is False
    assert drift_res["drift_mm"] == pytest.approx(101.01, abs=0.5)
    assert str(drift_res["reason"]).startswith("pass2_frame_drift_")
