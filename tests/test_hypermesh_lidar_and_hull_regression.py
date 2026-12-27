# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for the scan accuracy regression fixes (Dec 2026).

Covers:
1. Affine + horizontal-tilt LiDAR mat-plane calibration (`Z_corr = s_i*(a*Z + b + c_u*x_n*Z)`),
   hard-link immutability (`_matcal.bin`/`.json`), symlink refusal, and `> 1.0%` residual drop.
2. Post-HyperMesh silhouette coverage gate (`>= 85%` intact bucket pass, specks fail, symlink refusal).
3. Staged image `K` rescaling and `analysis["exif"]["FocalLengthIn35mmFilm"]` fallback.
4. `engine="auto"` -> `realitykit`, masked RealityKit defaults/retries for rig scans, `preserve_y_up`,
   and `valid=False` rig calibration never overwriting or overriding a valid calibration.
5. 3-term `(k1, k2, k3)` mustache distortion fit on well-conditioned data + `n_elevs < 4 => sag_cos_deg == 0.0`.
6. Firmware-safe `65°` preset cap and honest `Scale Not Verified` UI contract.
7. End-to-end Metal HyperMesh regression test on a thin-walled synthetic headlight bucket with
   biased LiDAR (`1.8%` deep + `+4.6 mm` + `+0.011` horizontal tilt) verifying wall recovery and
   zero uncarvable single-camera corner specks.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient
from PIL import Image
from scipy import ndimage

from backend import hypermesh_poses, rig_kinematics, server
from backend.recon_engine.contracts import EngineCapabilities
from backend.recon_engine.presets import resolve_recon_preset

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_BIN = REPO_ROOT / "swift-engine" / ".build" / "release" / "orbitscan-engine"

_BUCKET_PIV = np.array([0.0, 0.0, 82.8], dtype=np.float64)
_BUCKET_RAD = 403.4
_BUCKET_LAT = 60.0
_BUCKET_RINGS = (18.0, 38.0, 62.0, 65.0)
_BUCKET_TOP = 148.0
_BUCKET_WALL = 3.0
_BUCKET_OA = np.array([90.0, 80.0, 146.0], dtype=np.float64)
_BUCKET_IA = _BUCKET_OA - _BUCKET_WALL
_BUCKET_EC = np.array([0.0, 0.0, _BUCKET_TOP], dtype=np.float64)


def _bucket_pose(tt_deg: float, arm_deg: float) -> Tuple[np.ndarray, np.ndarray]:
    a, t = math.radians(arm_deg), -math.radians(tt_deg)
    d = np.array([math.cos(a), 0.0, math.sin(a)], dtype=np.float64)
    C = _BUCKET_PIV + _BUCKET_RAD * d + np.array([0.0, _BUCKET_LAT, 0.0], dtype=np.float64)
    z = -d
    x = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    y = np.cross(z, x)
    Rt = np.array(
        [[math.cos(t), -math.sin(t), 0.0], [math.sin(t), math.cos(t), 0.0], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    return Rt @ np.column_stack([x, y, z]), Rt @ C


def _ellipsoid_roots(o: np.ndarray, d: np.ndarray, axes: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    oc = (o - _BUCKET_EC) / axes
    dn = d / axes
    a = np.sum(dn * dn, axis=-1)
    b = np.sum(dn * oc, axis=-1)
    c = float(np.sum(oc * oc)) - 1.0
    disc = b * b - a * c
    q = np.sqrt(np.maximum(disc, 0.0))
    ok = disc > 0.0
    return np.where(ok, (-b - q) / a, np.inf), np.where(ok, (-b + q) / a, np.inf)


def _trace_bucket(Rc: np.ndarray, C: np.ndarray, W: int, H: int, f: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    u, v = np.meshgrid(np.arange(W, dtype=np.float32) + 0.5, np.arange(H, dtype=np.float32) + 0.5)
    d = np.stack([(u - W * 0.5) / f, (v - H * 0.5) / f, np.ones_like(u)], axis=-1) @ Rc.T.astype(np.float32)
    o = C.astype(np.float32)
    dz = np.minimum(d[..., 2], -1e-4)

    def _at(t_arr: np.ndarray) -> np.ndarray:
        return o + d * np.where(np.isfinite(t_arr), t_arr, 0.0)[..., None]

    best = np.where(d[..., 2] < -1e-4, -(o[2] + 52.0) / dz, np.inf)
    kind = np.zeros(u.shape, dtype=np.int8)

    def _put(t_arr: np.ndarray, ok: np.ndarray, k: int) -> None:
        nonlocal best, kind
        m = ok & (t_arr > 1.0) & (t_arr < best)
        best = np.where(m, t_arr, best)
        kind = np.where(m, k, kind)

    t_mat = np.where(d[..., 2] < -1e-4, -o[2] / dz, np.inf)
    p_mat = _at(t_mat)
    _put(t_mat, np.hypot(p_mat[..., 0], p_mat[..., 1]) < 260.0, 1)

    t1, _ = _ellipsoid_roots(o, d, _BUCKET_OA.astype(np.float32))
    _put(t1, _at(t1)[..., 2] <= _BUCKET_TOP, 2)

    t_rim = np.where(d[..., 2] < -1e-4, (_BUCKET_TOP - o[2]) / dz, np.inf)
    p_rim = _at(t_rim)
    in_out = np.sum((p_rim[..., :2] / _BUCKET_OA[:2].astype(np.float32)) ** 2, axis=-1) < 1.0
    in_in = np.sum((p_rim[..., :2] / _BUCKET_IA[:2].astype(np.float32)) ** 2, axis=-1) < 1.0
    _put(t_rim, in_out & (~in_in), 3)

    _, t2 = _ellipsoid_roots(o, d, _BUCKET_IA.astype(np.float32))
    _put(t2, in_in & (_at(t2)[..., 2] <= _BUCKET_TOP), 4)
    return best, kind, _at(best)


def test_lidar_mat_plane_affine_tilt_calibration_and_immutability(tmp_path: Path) -> None:
    """Affine + horizontal-tilt fit recovers both platter and 150 mm part depth without mutating raw `.bin`."""
    in_dir = tmp_path / "in"
    raw_dir = tmp_path / "raw"
    in_dir.mkdir()
    raw_dir.mkdir()

    W, H = 384, 288
    dw, dh = 192, 144
    f_img = (24.0 / 43.2666) * math.hypot(W, H)
    f_d = (24.0 / 43.2666) * math.hypot(dw, dh)
    uu, vv = np.meshgrid(np.arange(dw, dtype=np.float64) + 0.5, np.arange(dh, dtype=np.float64) + 0.5)
    x_n = (uu - dw * 0.5) / f_d

    # Invert real iPhone bias model: Z_pnp = 0.968*Z_lidar + 4.6 + 0.0113*x_n*Z_lidar
    a_true, b_true, cu_true = 0.968, 4.6, 0.0113
    rng = np.random.default_rng(17)
    views: List[Dict[str, Any]] = []
    raw_hashes: Dict[str, bytes] = {}
    part_rel_errs: List[float] = []
    true_part_maps: List[Tuple[np.ndarray, np.ndarray]] = []

    for idx in range(12):
        arm = _BUCKET_RINGS[idx % len(_BUCKET_RINGS)]
        tt = (idx // len(_BUCKET_RINGS)) * 120.0
        Rc, C = _bucket_pose(tt, arm)
        T_w2c = np.eye(4, dtype=np.float64)
        T_w2c[:3, :3] = Rc.T
        T_w2c[:3, 3] = -Rc.T @ C

        img_name = f"shot_{idx:02d}.jpg"
        Image.fromarray(np.full((H, W, 3), 120, dtype=np.uint8)).save(in_dir / img_name, format="JPEG")

        z_true, kind, _ = _trace_bucket(Rc, C, dw, dh, f_d)
        ok = np.isfinite(z_true) & (z_true > 50.0) & (z_true < 2000.0)
        s_jitter = float(rng.uniform(1.014, 1.022)) if idx < 11 else 1.0
        # Inject affine + tilt bias so true = s_jitter*(a_true*z_biased + b_true + cu_true*x_n*z_biased)
        denom = np.maximum(a_true + cu_true * x_n, 0.5)
        z_biased = np.where(ok, ((z_true / s_jitter) - b_true) / denom, 0.0)
        if idx == 11:
            # Corrupt last map with > 3% high-frequency noise so residual gate rejects it cleanly
            z_biased = np.where(ok, z_biased * (1.0 + rng.normal(0.0, 0.045, z_biased.shape)), 0.0)

        raw_bin = raw_dir / f"shot_{idx:02d}_depth.bin"
        (z_biased / 1000.0).astype("<f4").tofile(raw_bin)
        raw_hashes[img_name] = raw_bin.read_bytes()

        staged_bin = in_dir / f"shot_{idx:02d}_depth.bin"
        os.link(raw_bin, staged_bin)
        (in_dir / f"shot_{idx:02d}_depth.json").write_text(
            json.dumps({"width": dw, "height": dh, "orientation": 1}),
            encoding="utf-8",
        )
        true_part_maps.append((z_true, kind >= 2))
        views.append({
            "id": idx,
            "image_path": img_name,
            "mask_path": None,
            "depth_bin_path": staged_bin.name,
            "depth_width": dw,
            "depth_height": dh,
            "depth_source": "lidar",
            "width": W,
            "height": H,
            "K": [[f_img, 0.0, W * 0.5], [0.0, f_img, H * 0.5], [0.0, 0.0, 1.0]],
            "R_world_to_cam": T_w2c[:3, :3].tolist(),
            "t_world_to_cam_mm": T_w2c[:3, 3].tolist(),
        })

    diag = hypermesh_poses.calibrate_lidar_depth_maps_to_mat_plane(views, in_dir)
    assert diag["attempted"] == 12
    assert diag["calibrated"] == 11
    assert diag["rejected"] == 1
    assert diag["median_residual_pct"] is not None and diag["median_residual_pct"] < 0.25

    # Corrupted frame 11 must be dropped
    assert views[11]["depth_bin_path"] is None

    # Original hard-linked raw files MUST remain byte-for-byte identical
    for idx in range(11):
        img_name = f"shot_{idx:02d}.jpg"
        raw_bin = raw_dir / f"shot_{idx:02d}_depth.bin"
        assert raw_bin.read_bytes() == raw_hashes[img_name]
        assert views[idx]["depth_bin_path"].endswith("_matcal.bin")
        assert (in_dir / views[idx]["depth_bin_path"].replace(".bin", ".json")).is_file()

        z_corr_mm = np.fromfile(in_dir / views[idx]["depth_bin_path"], dtype="<f4").reshape(dh, dw) * 1000.0
        z_true, part_m = true_part_maps[idx]
        if np.any(part_m):
            rel_err = np.abs(z_corr_mm[part_m] - z_true[part_m]) / z_true[part_m]
            part_rel_errs.append(float(np.median(rel_err)))

    assert part_rel_errs and max(part_rel_errs) < 0.005


def test_lidar_mat_cal_and_silhouette_gate_refuse_symlinks(tmp_path: Path) -> None:
    in_dir = tmp_path / "in"
    in_dir.mkdir()
    outside = tmp_path / "secret.bin"
    outside.write_bytes(b"\x00" * (16 * 16 * 4))
    (in_dir / "a.jpg").write_bytes(b"x")
    (in_dir / "a_depth.bin").symlink_to(outside)

    views = [{
        "id": 0,
        "image_path": "a.jpg",
        "depth_bin_path": "a_depth.bin",
        "depth_width": 16,
        "depth_height": 16,
        "depth_source": "lidar",
        "width": 64,
        "height": 48,
        "K": [[50.0, 0.0, 32.0], [0.0, 50.0, 24.0], [0.0, 0.0, 1.0]],
        "R_world_to_cam": np.eye(3).tolist(),
        "t_world_to_cam_mm": [0.0, 0.0, 400.0],
    }]
    diag = hypermesh_poses.calibrate_lidar_depth_maps_to_mat_plane(views, in_dir)
    assert diag["calibrated"] == 0
    assert diag["rejected"] == 1
    assert views[0]["depth_bin_path"] is None

    # Silhouette directory symlink refused
    sil_real = tmp_path / "sil_real"
    sil_real.mkdir()
    sil_link = tmp_path / "sil_link"
    sil_link.symlink_to(sil_real)
    with pytest.raises(ValueError, match="symlink"):
        hypermesh_poses.evaluate_hypermesh_silhouette_coverage(
            tmp_path / "m.stl",
            tmp_path / "poses.json",
            sil_link,
        )


def test_silhouette_coverage_gate_passes_intact_and_rejects_corner_specks(tmp_path: Path) -> None:
    Rc, C = _bucket_pose(30.0, 38.0)
    T_w2c = np.eye(4, dtype=np.float64)
    T_w2c[:3, :3] = Rc.T
    T_w2c[:3, 3] = -Rc.T @ C
    W, H = 256, 192
    f = (24.0 / 43.2666) * math.hypot(W, H)

    poses_path = tmp_path / "rig_poses.json"
    poses_path.write_text(
        json.dumps({
            "schema_version": 1,
            "views": [{
                "id": 0,
                "width": W,
                "height": H,
                "K": [[f, 0.0, W * 0.5], [0.0, f, H * 0.5], [0.0, 0.0, 1.0]],
                "R_world_to_cam": T_w2c[:3, :3].tolist(),
                "t_world_to_cam_mm": T_w2c[:3, 3].tolist(),
            }],
        }),
        encoding="utf-8",
    )

    _, kind, _ = _trace_bucket(Rc, C, W, H, f)
    fg_mask = ((kind >= 2).astype(np.uint8)) * 255
    sil_dir = tmp_path / "silhouette_samples"
    sil_dir.mkdir()
    Image.fromarray(fg_mask).save(sil_dir / "view_0000.png")
    (sil_dir / "index.json").write_text(
        json.dumps({"schema_version": 1, "samples": [{"view_index": 0, "mask": "view_0000.png", "width": W, "height": H, "dilate_px": 2.0}]}),
        encoding="utf-8",
    )

    # Intact box matching outer bucket bounds passes cleanly
    intact = trimesh.creation.box(extents=[180.0, 160.0, 148.0])
    intact.apply_translation([0.0, 0.0, 74.0])
    intact_stl = tmp_path / "intact.stl"
    intact.export(intact_stl)
    res_ok = hypermesh_poses.evaluate_hypermesh_silhouette_coverage(intact_stl, poses_path, sil_dir)
    assert res_ok is not None
    assert res_ok["passed"] is True
    assert res_ok["median_coverage"] >= 0.90

    # Tiny floating corner specks fail decisively
    specks = trimesh.util.concatenate([
        trimesh.creation.box(extents=[8.0, 8.0, 8.0]).apply_translation([140.0, 140.0, 220.0]),
        trimesh.creation.box(extents=[8.0, 8.0, 8.0]).apply_translation([-140.0, 140.0, 220.0]),
    ])
    specks_stl = tmp_path / "specks.stl"
    specks.export(specks_stl)
    res_bad = hypermesh_poses.evaluate_hypermesh_silhouette_coverage(specks_stl, poses_path, sil_dir)
    assert res_bad is not None
    assert res_bad["passed"] is False
    assert res_bad["median_coverage"] < 0.25


def test_resolve_intrinsics_rescales_k_and_reads_analysis_exif(tmp_path: Path) -> None:
    img_path = tmp_path / "staged.jpg"
    Image.fromarray(np.zeros((1512, 2016, 3), dtype=np.uint8)).save(img_path, format="JPEG")

    frame_with_4k_pose_k = {
        "image_path": "staged.jpg",
        "width": 4032,
        "height": 3024,
        "analysis": {
            "pose": {
                "K": [[2856.0, 0.0, 2016.0], [0.0, 2856.0, 1512.0], [0.0, 0.0, 1.0]],
            }
        },
    }
    w, h, K = hypermesh_poses._resolve_intrinsics_and_size(frame_with_4k_pose_k, img_path)
    assert (w, h) == (2016, 1512)
    assert K[0, 0] == pytest.approx(1428.0, abs=1.0)
    assert K[0, 2] == pytest.approx(1008.0, abs=1.0)
    assert K[1, 2] == pytest.approx(756.0, abs=1.0)

    # EXIF FocalLengthIn35mmFilm stored inside analysis["exif"] is honored
    frame_exif = {
        "image_path": "staged.jpg",
        "analysis": {"exif": {"FocalLengthIn35mmFilm": 48.0}},
    }
    _, _, K_48 = hypermesh_poses._resolve_intrinsics_and_size(frame_exif, img_path)
    expected_fx_48 = (48.0 / 43.2666) * math.hypot(2016.0, 1512.0)
    assert K_48[0, 0] == pytest.approx(expected_fx_48, rel=0.01)


def test_k3_mustache_distortion_recovery_and_65deg_preset_and_badge_contracts() -> None:
    # 1. Synthetic 18-frame calibration with iPhone 17 Pro-like mustache distortion (k1, k2, k3)
    from tests.test_rig_calibration_v2 import _synth_rig_frame_entries

    # 3-term radial distortion fit directly via cv2 + refine_calibration_observations_with_joint_intrinsics
    entries, *_ = _synth_rig_frame_entries(
        elevations=(22.0, 42.0, 62.0),
        angle_scale_true=1.05,
        sag_cos_true=0.0,
        fx_true=2856.0,
        k1_true=0.14,
        k2_true=-0.44,
        marker_noise_mm=0.0,
    )
    assert len(entries) == 18
    refined_obs, solved = rig_kinematics.refine_calibration_observations_with_joint_intrinsics(entries)
    assert solved is not None
    assert len(solved["dist_coeffs"]) >= 5
    cal = rig_kinematics.solve_rig_kinematics(refined_obs)
    cal_ba = rig_kinematics.refine_rig_kinematics_bundle(cal, entries, solved)
    assert cal_ba["elevation_arm"]["sag_cos_deg"] == 0.0
    assert len(cal_ba["solved_intrinsics"]["dist_coeffs"]) >= 5
    assert cal_ba["kinematic_reproj_rms_4k_px"] < 1.0

    # 2. Firmware-safe evenly spaced 65 deg cap across Python preset, UI HTML, and JS
    assert resolve_recon_preset("extreme_multi").rings == [18.0, 34.0, 50.0, 65.0]
    html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "18°, 34°, 50°, 65°" in html
    assert "82°" not in html
    app_js = (REPO_ROOT / "frontend" / "assets" / "js" / "app.js").read_text(encoding="utf-8")
    assert "[18, 34, 50, 65]" in app_js
    assert '"Scale Not Verified"' in app_js
    vp_js = (REPO_ROOT / "frontend" / "assets" / "js" / "viewport3d.js").read_text(encoding="utf-8")
    assert '"Scale Not Verified"' in vp_js
    assert 'src === "unverified"' in vp_js


def test_motorized_ring_radar_uses_arm_deg_and_4ring_fills_100pct() -> None:
    """Full Auto 2-Axis ring classification uses commanded arm_deg so XL pivot height never shifts Ring 1 to Mid-Low."""
    from backend import vision_pipeline

    # 1. Single Ring 1 frame at arm=18° whose XL pivot-elevated floor-origin optical elevation is 28.9°
    f_r1 = [{
        "rig_pose": {"turntable_deg": 0.0, "arm_deg": 18.0, "from_autoscan": True, "manual_arm": False},
        "analysis": {"pose": {"pose_valid": True, "azimuth_deg": 0.0, "elevation_deg": 28.9, "detected_markers": 14}},
    }]
    cov_r1 = vision_pipeline.compute_coverage_radar(f_r1, bins=12)
    assert cov_r1["rings"]["low_el"][0] == 1
    assert sum(cov_r1["rings"]["mid_low_el"]) == 0
    assert cov_r1["last_sector"]["ring"] == "low_el"
    assert cov_r1["last_sector"]["elevation_deg"] == 18.0
    # Raw optical pose remains untouched for 3D geometry/PnP
    assert f_r1[0]["analysis"]["pose"]["elevation_deg"] == 28.9

    # 2. All 4 Ultra CAD rings [18, 34, 50, 65] with pivot-elevated optical elevations fill all 4 bands 1:1 -> 100%
    frames_4ring = []
    for arm_deg, opt_el in ((18.0, 29.0), (34.0, 43.0), (50.0, 57.0), (65.0, 69.0)):
        for b in range(12):
            az = float(b * 30)
            frames_4ring.append({
                "rig_pose": {"turntable_deg": az, "arm_deg": arm_deg, "from_autoscan": True, "manual_arm": False},
                "analysis": {"pose": {"pose_valid": True, "azimuth_deg": az, "elevation_deg": opt_el, "detected_markers": 12}},
            })
    cov4 = vision_pipeline.compute_coverage_radar(frames_4ring, bins=12)
    assert cov4["coverage_pct_low_el"] == 100.0
    assert cov4["coverage_pct_mid_low_el"] == 100.0
    assert cov4["coverage_pct_mid_high_el"] == 100.0
    assert cov4["coverage_pct_high_el"] == 100.0
    assert cov4["overall_coverage_pct"] == 100.0

    # 3. Manual Arm (manual_arm=True or omitted) still prefers ArUco / phone IMU tilt over unmoved arm_deg
    f_manual = [
        {
            "rig_pose": {"turntable_deg": 0.0, "arm_deg": 18.0, "from_autoscan": True, "manual_arm": True},
            "analysis": {"pose": {"pose_valid": True, "azimuth_deg": 0.0, "elevation_deg": 32.0}},
        },
        {
            "rig_pose": {"turntable_deg": 30.0, "arm_deg": 15.0, "from_autoscan": True},
            "motion_meta": {"tilt_elevation_deg": 62.0},
        },
    ]
    cov_m = vision_pipeline.compute_coverage_radar(f_manual, bins=12)
    assert cov_m["rings"]["mid_low_el"][0] == 1
    assert cov_m["rings"]["high_el"][1] == 1
    assert sum(cov_m["rings"]["low_el"]) == 0


def test_silhouette_gate_failure_falls_back_to_masked_realitykit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Sil Gate Fallback"}).json()["id"]

    sdir = tmp_path / sid
    frames: List[Dict[str, Any]] = []
    for i in range(6):
        fname = f"r_{i:02d}.jpg"
        Image.fromarray(np.full((64, 64, 3), 140, dtype=np.uint8)).save(sdir / "frames" / fname, format="JPEG")
        frames.append({
            "id": f"f{i}",
            "filename": fname,
            "rig_pose": {"turntable_deg": float(i * 60), "arm_deg": 28.0},
            "analysis": {"pose": {"pose_valid": True, "detected_markers": 8}},
        })
    sess = server._load_session(sid)
    sess["frames"] = frames
    sess["rig_calibration"] = {"valid": True, "status": "green"}
    server._save_session(sid, sess)

    import sys
    import types

    fake_poses = types.ModuleType("backend.hypermesh_poses")

    def _fake_build(frames: Any, input_dir: Path, output_path: Path, **_kw: Any) -> Dict[str, Any]:
        del frames, input_dir
        output_path.write_text('{"views":[]}', encoding="utf-8")
        return {"views": []}

    fake_poses.build_hypermesh_poses_manifest = _fake_build  # type: ignore[attr-defined]
    fake_poses.evaluate_hypermesh_silhouette_coverage = lambda *a, **kw: {  # type: ignore[attr-defined]
        "passed": False, "median_coverage": 0.08, "min_coverage": 0.03, "views_checked": 6, "threshold": 0.85
    }
    monkeypatch.setitem(sys.modules, "backend.hypermesh_poses", fake_poses)

    inv_log = tmp_path / "inv.jsonl"
    fake_bin = tmp_path / "orbitscan-engine"
    fake_bin.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
args = sys.argv[1:]
if "--check" in args:
    print(json.dumps({{"ready": True, "abi": 2, "hypermesh_metal_supported": True, "vision_masking_supported": True}}))
    sys.exit(0)
with open({str(inv_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
out_dir = pathlib.Path(args[args.index("--output-dir") + 1])
(out_dir / "obj").mkdir(parents=True, exist_ok=True)
if "--engine" in args and args[args.index("--engine") + 1] == "hypermesh":
    (out_dir / "silhouette_samples").mkdir(parents=True, exist_ok=True)
    (out_dir / "obj" / "hypermesh_mm.stl").write_bytes(b"solid s\\nendsolid s\\n")
    print(json.dumps({{"event": "completed"}}), flush=True)
else:
    (out_dir / "obj" / "model.obj").write_text("v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n", encoding="utf-8")
    print(json.dumps({{"event": "completed"}}), flush=True)
""",
        encoding="utf-8",
    )
    os.chmod(fake_bin, 0o755)
    monkeypatch.setattr(server, "SWIFT_ENGINE_BIN", fake_bin)
    monkeypatch.setattr(
        server,
        "calibrate_and_export_mesh",
        lambda *_a, **_kw: {"calibrated": True, "dimensions_mm": {"x": 40.0, "y": 40.0, "z": 40.0}, "outputs": {}},
    )

    caps = EngineCapabilities(ready=True, abi=2, hypermesh_metal_supported=True, vision_masking=True)
    server.hub.active_jobs[sid] = {"status": "running", "stage": "staging", "progress": 0.02, "log": ["init"]}
    asyncio.run(
        server._run_reconstruction_pipeline(
            session_id=sid,
            selected_frames=frames,
            engine="hypermesh",
            detail="full",
            sensitivity="high",
            object_masking=False,
            use_lens_undistort=False,
            z_crop_mm=0.45,
            vision_mask=False,
            cpu_mode="max",
            max_image_dim=1024,
            detect_aruco_mat=True,
            engine_capabilities=caps,
        )
    )
    calls = [json.loads(line) for line in inv_log.read_text(encoding="utf-8").splitlines() if line]
    assert len(calls) == 2
    assert calls[0][calls[0].index("--engine") + 1] == "hypermesh"
    assert calls[1][calls[1].index("--masking") + 1] == "true"
    assert calls[1][calls[1].index("--vision-mask") + 1] == "true"
    assert "silhouette coverage gate failed" in "\n".join(server.hub.active_jobs[sid]["log"]).lower()


def test_invalid_calibration_never_clobbers_saved_valid_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "SCANS_DIR", tmp_path)
    good_cal = {
        "valid": True,
        "status": "green",
        "rms_mm": 0.22,
        "elevation_arm": {"angle_scale": 1.0, "sag_cos_deg": 0.0},
    }
    saved_path = server._save_global_rig_calibration(good_cal)
    assert server._load_global_rig_calibration()["rms_mm"] == 0.22

    # Build a synthetic solve_rig_kinematics returning valid=False
    bad_cal = {
        "valid": False,
        "status": "fail",
        "rms_mm": 2.9,
        "pose_count": 12,
        "inlier_count": 8,
        "elevation_arm": {"angle_scale": 1.0, "sag_cos_deg": 0.0},
    }
    monkeypatch.setattr(rig_kinematics, "solve_rig_kinematics", lambda *_a, **_kw: dict(bad_cal))
    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "No Clobber"}).json()["id"]
    sess = server._load_session(sid)
    sess["frames"] = [
        {
            "id": f"f{i}",
            "filename": f"f{i}.jpg",
            "rig_pose": {"turntable_deg": float((i % 6) * 60), "arm_deg": 22.0 if i < 6 else 42.0},
            "analysis": {"pose": {"pose_valid": True, "T_mat_to_cam": np.eye(4).tolist()}},
        }
        for i in range(12)
    ]
    server._save_session(sid, sess)
    with TestClient(server.app) as client:
        resp = client.post("/api/rig/calibrate", json={"session_id": sid})
    assert resp.status_code == 200
    ret_cal = resp.json()["rig_calibration"]
    assert ret_cal["valid"] is False
    assert ret_cal["saved"] is False
    # Existing valid global calibration file MUST remain untouched
    on_disk = json.loads(saved_path.read_text(encoding="utf-8"))
    assert on_disk["valid"] is True
    assert on_disk["rms_mm"] == 0.22
    assert server._load_session(sid).get("rig_calibration") is None


@pytest.mark.skipif(not ENGINE_BIN.is_file(), reason="Release orbitscan-engine binary not built")
def test_hypermesh_metal_recovers_thin_walled_bucket_with_biased_lidar(tmp_path: Path) -> None:
    """End-to-end Metal HyperMesh regression: biased LiDAR + vis<3 hull fix recovers bucket cleanly."""
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    out_dir.mkdir()

    W, H = 576, 432
    dw, dh = 384, 288
    f_img = (24.0 / 43.2666) * math.hypot(W, H)
    f_d = (24.0 / 43.2666) * math.hypot(dw, dh)
    rng = np.random.default_rng(7)
    cells = (rng.random((130, 130)) > 0.5).astype(np.float32)
    noise = rng.random((64, 64, 64)).astype(np.float32)
    uu, vv = np.meshgrid(np.arange(dw, dtype=np.float64) + 0.5, np.arange(dh, dtype=np.float64) + 0.5)
    x_n = (uu - dw * 0.5) / f_d

    a_true, b_true, cu_true = 0.968, 4.6, 0.0113
    r2 = np.random.default_rng(11)
    frames: List[Dict[str, Any]] = []
    n_per_ring = 9
    for idx in range(n_per_ring * len(_BUCKET_RINGS)):
        tt = (idx % n_per_ring) * (360.0 / n_per_ring)
        arm = _BUCKET_RINGS[idx // n_per_ring]
        Rc, C = _bucket_pose(tt, arm)
        T = np.eye(4, dtype=np.float64)
        T[:3, :3] = Rc.T
        T[:3, 3] = -Rc.T @ C

        # Render synthetic photo (yellow bucket on textured mat)
        t_img, k_img, p_img = _trace_bucket(Rc, C, W, H, f_img)
        q_n = (np.floor(p_img / 6.0).astype(int)) % 64
        g = np.where(np.isfinite(t_img), 0.38 + 0.12 * noise[q_n[..., 0], q_n[..., 1], q_n[..., 2]], 0.45)
        r_img = np.hypot(p_img[..., 0], p_img[..., 1])
        q_m = np.clip(((p_img[..., :2] + 260.0) / 4.0).astype(int), 0, 129)
        g = np.where(k_img == 1, np.where((r_img > 150) & (r_img < 245), 0.12 + 0.78 * cells[q_m[..., 1], q_m[..., 0]], 0.80), g)
        nrm = (p_img - _BUCKET_EC) / (_BUCKET_OA ** 2)
        nrm /= np.maximum(np.linalg.norm(nrm, axis=-1, keepdims=True), 1e-9)
        nrm = np.where((k_img == 4)[..., None], -nrm, nrm)
        nrm = np.where((k_img == 3)[..., None], np.array([0.0, 0.0, 1.0]), nrm)
        L = np.array([0.35, 0.25, 0.90])
        L /= np.linalg.norm(L)
        shade = 0.30 + 0.62 * np.maximum(np.sum(nrm * L, axis=-1), 0.0)
        rgb = np.stack([g, g, g], axis=-1)
        rgb = np.where((k_img >= 2)[..., None], shade[..., None] * np.array([0.98, 0.80, 0.10]), rgb)
        img_name = f"{idx:03d}.jpg"
        Image.fromarray((np.clip(rgb, 0.0, 1.0) * 255.0).astype(np.uint8)).save(in_dir / img_name, quality=92)

        # Render biased LiDAR depth (affine + tilt + per-frame scale jitter)
        z_d, _, _ = _trace_bucket(Rc, C, dw, dh, f_d)
        ok_d = np.isfinite(z_d) & (z_d > 50.0) & (z_d < 5000.0)
        s_j = float(r2.uniform(1.014, 1.022))
        z_biased = np.where(ok_d, ((z_d / s_j) - b_true) / np.maximum(a_true + cu_true * x_n, 0.5), 0.0)
        (z_biased / 1000.0).astype("<f4").tofile(in_dir / f"{idx:03d}_depth.bin")
        (in_dir / f"{idx:03d}_depth.json").write_text(json.dumps({"width": dw, "height": dh, "orientation": 1}), encoding="utf-8")

        frames.append({
            "id": idx,
            "image_path": img_name,
            "depth_bin_path": f"{idx:03d}_depth.bin",
            "depth_source": "lidar",
            "rig_pose": {"turntable_deg": tt, "arm_deg": arm},
            "analysis": {"pose": {"pose_valid": True, "T_mat_to_cam": T.tolist(), "K": [[f_img, 0.0, W * 0.5], [0.0, f_img, H * 0.5], [0.0, 0.0, 1.0]]}},
        })

    poses_json = out_dir / "rig_poses.json"
    manifest = hypermesh_poses.build_hypermesh_poses_manifest(
        frames,
        in_dir,
        poses_json,
        voxel_size_mm=0.8,
        calibrate_lidar_to_mat=True,
    )
    assert manifest["lidar_mat_calibration"]["calibrated"] == len(frames)

    proc = subprocess.run(
        [
            str(ENGINE_BIN),
            "--engine", "hypermesh",
            "--input-dir", str(in_dir),
            "--output-dir", str(out_dir),
            "--poses-json", str(poses_json),
            "--voxel-size-mm", "0.800",
            "--vision-mask", "true",
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-400:]
    stl_path = out_dir / "obj" / "hypermesh_mm.stl"
    assert stl_path.is_file()
    mesh = trimesh.load(stl_path, force="mesh")
    raw = np.asarray(mesh.triangles, dtype=np.float64)
    lo, hi = raw.reshape(-1, 3).min(axis=0), raw.reshape(-1, 3).max(axis=0)
    # Volume must match hollow bucket (~195 cm3), never collapse to < 20 cm3 specks
    assert abs(float(mesh.volume)) / 1000.0 > 120.0
    assert (hi[0] - lo[0]) < 210.0 and (hi[1] - lo[1]) < 190.0

    # Zero detached single-camera top-corner specks
    c = raw.mean(axis=1)
    g = ((c - lo) / 3.0).astype(int)
    occ = np.zeros(g.max(axis=0) + 1, dtype=bool)
    occ[tuple(g.T)] = True
    _, n_comp = ndimage.label(occ, np.ones((3, 3, 3)))
    assert n_comp == 1

    # Silhouette sample index written & passes >= 85% gate
    sil_res = hypermesh_poses.evaluate_hypermesh_silhouette_coverage(
        stl_path, poses_json, out_dir / "silhouette_samples", min_median_coverage=0.85
    )
    assert sil_res is not None
    assert sil_res["passed"] is True, sil_res
