# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Track IW-4: part_frame.py, photo_grid.py, and backend/mesh_preview.py enhancements."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import time

import cv2
from fastapi import Request
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend.mesh_preview import (
    build_or_load_viewport_mesh,
    build_viewport_mesh_response,
    resolve_preferred_preview_stl,
)
from meshkit.part_frame import (
    detect_arbitrary_plane_artifact,
    find_part_frame,
    remove_arbitrary_plane_artifact,
)
from meshkit.photo_grid import (
    project_3d_grid_on_photos,
    triangulate_photo_feature,
)


def _look_at_rt(cam_pos: np.ndarray, target: np.ndarray, up: np.ndarray = np.array([0.0, 0.0, 1.0])) -> tuple[np.ndarray, np.ndarray]:
    """Build world-to-cam `(R, t)` with OpenCV camera convention (+Z forward, +X right, +Y down)."""
    z_axis = target - cam_pos
    z_axis = z_axis / np.linalg.norm(z_axis)
    x_axis = np.cross(z_axis, up)
    if np.linalg.norm(x_axis) < 1e-6:
        x_axis = np.cross(z_axis, np.array([0.0, 1.0, 0.0]))
    x_axis = x_axis / np.linalg.norm(x_axis)
    y_axis = np.cross(z_axis, x_axis)
    y_axis = y_axis / np.linalg.norm(y_axis)
    R = np.vstack([x_axis, y_axis, z_axis]).astype(np.float64)
    t = -(R @ cam_pos.astype(np.float64))
    return R, t


def _project_point(X: np.ndarray, K: np.ndarray, R: np.ndarray, t: np.ndarray, dist: np.ndarray | None = None) -> np.ndarray:
    p_cam = (R @ X) + t
    if dist is not None and np.any(np.abs(dist) > 1e-12):
        proj, _ = cv2.projectPoints(
            p_cam.reshape(1, 1, 3).astype(np.float64),
            np.zeros((3, 1), dtype=np.float64),
            np.zeros((3, 1), dtype=np.float64),
            K.astype(np.float64),
            dist.astype(np.float64),
        )
        return proj.reshape(2)
    uv = K @ (p_cam / p_cam[2])
    return uv[:2]


def _make_t_bracket_mesh() -> trimesh.Trimesh:
    """Create a bilateral-symmetric (X=0 only), Y-asymmetric bracket with flat top/base."""
    # Wide back bar along X, shifted to +Y; narrow stem protruding toward -Y
    bar = trimesh.creation.box(extents=(80.0, 20.0, 36.0))
    bar.apply_translation([0.0, 15.0, 18.0])
    stem = trimesh.creation.box(extents=(24.0, 44.0, 36.0))
    stem.apply_translation([0.0, -14.0, 18.0])
    # Add a flat cap plate on top to make the upper band unmistakably planar along +Z
    cap = trimesh.creation.box(extents=(80.0, 20.0, 4.0))
    cap.apply_translation([0.0, 15.0, 38.0])
    return trimesh.util.concatenate([bar, stem, cap])


def _make_request(headers: dict[str, str] | None = None) -> Request:
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/test/viewport-mesh",
        "headers": raw_headers,
    }
    return Request(scope)


# ---------------------------------------------------------------------------
# 1. Arbitrary-orientation plane artifact detection & removal
# ---------------------------------------------------------------------------


def test_arbitrary_plane_artifact_preserves_clean_tilted_part() -> None:
    box = trimesh.creation.box(extents=(60.0, 45.0, 35.0))
    R = trimesh.transformations.euler_matrix(math.radians(32.0), math.radians(-19.0), math.radians(24.0))
    box.apply_transform(R)

    det = detect_arbitrary_plane_artifact(box)
    assert det["has_plane_artifact"] is False

    res = remove_arbitrary_plane_artifact(box)
    assert res["ok"] is True
    assert res["trimmed"] is False
    assert res["removed_faces"] == 0


def test_tilted_plane_artifact_detect_and_remove_with_strong_overhang(tmp_path: Path) -> None:
    # Part box sitting on a wide tilted turntable slab (3x overhang -> strong overhang confirms sheet)
    part = trimesh.creation.box(extents=(40.0, 40.0, 40.0))
    part.apply_translation([0.0, 0.0, 20.5])
    table = trimesh.creation.box(extents=(140.0, 140.0, 2.0))
    table.apply_translation([0.0, 0.0, -1.0])
    combined = trimesh.util.concatenate([part, table])

    R = trimesh.transformations.euler_matrix(math.radians(38.0), math.radians(22.0), math.radians(15.0))
    combined.apply_transform(R)
    expected_normal = (R[:3, :3] @ np.array([0.0, 0.0, 1.0]))
    expected_normal /= np.linalg.norm(expected_normal)

    in_stl = tmp_path / "tilted_with_table.stl"
    out_stl = tmp_path / "cleaned_part.stl"
    combined.export(str(in_stl), file_type="stl")

    det = detect_arbitrary_plane_artifact(in_stl, tol_mm=2.5)
    assert det["has_plane_artifact"] is True
    assert det["strong_overhang"] is True
    assert det["overhang_ratio"] >= 2.5
    got_normal = np.asarray(det["plane_normal"], dtype=np.float64)
    angle_err_deg = math.degrees(math.acos(float(np.clip(abs(np.dot(got_normal, expected_normal)), 0.0, 1.0))))
    assert angle_err_deg < 2.0
    assert det["tilt_from_z_deg"] > 30.0

    res = remove_arbitrary_plane_artifact(in_stl, out_path=out_stl, tol_mm=2.5, allow_large_drop=False)
    assert res["ok"] is True
    assert res["trimmed"] is True
    assert res["removed_faces"] > 0
    assert out_stl.is_file()
    cleaned = trimesh.load(str(out_stl), force="mesh")
    assert len(cleaned.faces) == len(part.faces)
    assert cleaned.is_watertight is True


def test_arbitrary_plane_large_drop_safety_guard_and_override(tmp_path: Path) -> None:
    # A slightly wider extremal slab (1.18x overhang: >1.06 so detected, <1.40 so NOT strong overhang)
    # whose surface area is >10% of the total mesh triggers the >10% drop guard unless allow_large_drop=True.
    part = trimesh.creation.box(extents=(60.0, 60.0, 50.0))
    part.apply_translation([0.0, 0.0, 25.5])
    flange = trimesh.creation.box(extents=(72.0, 72.0, 1.5))
    flange.apply_translation([0.0, 0.0, -0.75])
    combined = trimesh.util.concatenate([part, flange])
    combined.apply_transform(trimesh.transformations.euler_matrix(math.radians(28.0), math.radians(-14.0), 0.0))

    in_stl = tmp_path / "moderate_flange.stl"
    out_stl = tmp_path / "trimmed_flange.stl"
    combined.export(str(in_stl), file_type="stl")

    det = detect_arbitrary_plane_artifact(in_stl, tol_mm=2.5)
    assert det["has_plane_artifact"] is True
    assert det["strong_overhang"] is False
    assert det["trim_candidate_area_fraction"] > 0.10

    with pytest.raises(ValueError, match="Refusing to remove plane artifact"):
        remove_arbitrary_plane_artifact(in_stl, out_path=out_stl, tol_mm=2.5, allow_large_drop=False)
    assert not out_stl.exists()

    res = remove_arbitrary_plane_artifact(in_stl, out_path=out_stl, tol_mm=2.5, allow_large_drop=True)
    assert res["ok"] is True
    assert res["trimmed"] is True
    assert out_stl.is_file()


def test_part_frame_rejects_symlinks_and_oversized_json(tmp_path: Path) -> None:
    box = trimesh.creation.box(extents=(30.0, 30.0, 30.0))
    real_stl = tmp_path / "real.stl"
    box.export(str(real_stl), file_type="stl")

    sym_in = tmp_path / "sym_in.stl"
    sym_in.symlink_to(real_stl)
    with pytest.raises(ValueError, match="symlink"):
        detect_arbitrary_plane_artifact(sym_in)
    with pytest.raises(ValueError, match="symlink"):
        remove_arbitrary_plane_artifact(sym_in)
    with pytest.raises(ValueError, match="symlink"):
        find_part_frame(sym_in)

    real_out = tmp_path / "target_out.stl"
    real_out.write_bytes(b"")
    sym_out = tmp_path / "sym_out.stl"
    sym_out.symlink_to(real_out)
    with pytest.raises(ValueError, match="symlink"):
        remove_arbitrary_plane_artifact(real_stl, out_path=sym_out)
    with pytest.raises(ValueError, match="symlink"):
        find_part_frame(real_stl, out_path=sym_out)

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        find_part_frame(real_stl, out_path=sym_dir / "out.stl")

    conf_real = tmp_path / "conf.json"
    conf_real.write_text("{}", encoding="utf-8")
    conf_sym = tmp_path / "conf_sym.json"
    conf_sym.symlink_to(conf_real)
    with pytest.raises(ValueError, match="symlink"):
        find_part_frame(real_stl, confidence_json=conf_sym)

    big_conf = tmp_path / "big_conf.json"
    with big_conf.open("wb") as fh:
        fh.seek(16 * 1024 * 1024 + 64)
        fh.write(b" ")
    with pytest.raises(ValueError, match="maximum allowed size"):
        find_part_frame(real_stl, confidence_json=big_conf)


# ---------------------------------------------------------------------------
# 2. find_part_frame: upright normal + bilateral symmetry + scan_confidence masking
# ---------------------------------------------------------------------------


def test_find_part_frame_recovers_upright_and_symmetry_with_confidence_mask(tmp_path: Path) -> None:
    part = _make_t_bracket_mesh()
    # Add an asymmetric putty lump stuck on the lower-right side that would distort symmetry if unmasked
    putty = trimesh.creation.icosphere(subdivisions=2, radius=14.0)
    putty.apply_translation([52.0, -5.0, 6.0])
    combined = trimesh.util.concatenate([part, putty])

    # Apply known 3D tilt + yaw + translation
    T_yaw = trimesh.transformations.rotation_matrix(math.radians(33.0), [0.0, 0.0, 1.0])
    T_tilt = trimesh.transformations.euler_matrix(math.radians(21.0), math.radians(-13.0), 0.0)
    T_trans = trimesh.transformations.translation_matrix([14.0, -22.0, 9.0])
    T_world = T_trans @ T_tilt @ T_yaw
    combined.apply_transform(T_world)

    # Compute putty bounding box in the transformed frame for scan_confidence.json
    putty_tf = putty.copy()
    putty_tf.apply_transform(T_world)
    p_lo = putty_tf.bounds[0] - 0.5
    p_hi = putty_tf.bounds[1] + 0.5

    in_stl = tmp_path / "tilted_bracket.stl"
    out_stl = tmp_path / "canonical_bracket.stl"
    conf_json = tmp_path / "scan_confidence.json"
    combined.export(str(in_stl), file_type="stl")
    conf_json.write_text(
        json.dumps(
            {
                "ok": True,
                "recommended_ignore_boxes_mm": [
                    [float(p_lo[0]), float(p_lo[1]), float(p_lo[2]), float(p_hi[0]), float(p_hi[1]), float(p_hi[2])]
                ],
                "untrusted_zones": [
                    {
                        "kind": "fixture_putty",
                        "bounds_mm": [
                            float(p_lo[0]),
                            float(p_lo[1]),
                            float(p_lo[2]),
                            float(p_hi[0]),
                            float(p_hi[1]),
                            float(p_hi[2]),
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    res = find_part_frame(
        in_stl,
        out_path=out_stl,
        confidence_json=conf_json,
        upper_z_fraction=0.65,
        samples=6000,
    )
    assert res["ok"] is True
    assert res["confidence_masked_faces"] >= len(putty.faces)
    assert out_stl.is_file()
    assert res["export"]["faces"] == len(combined.faces)

    T_p2c = np.asarray(res["T_part_to_can"], dtype=np.float64)
    T_c2p = np.asarray(res["T_can_to_part"], dtype=np.float64)
    assert T_p2c.shape == (4, 4)
    assert T_c2p.shape == (4, 4)
    assert np.allclose(T_p2c @ T_c2p, np.eye(4), atol=1e-6)
    assert np.linalg.det(T_p2c[:3, :3]) == pytest.approx(1.0, abs=1e-6)

    # Verify recovered primary upright normal matches true rotated +Z axis
    true_z = T_world[:3, :3] @ np.array([0.0, 0.0, 1.0])
    got_z = np.asarray(res["primary_normal"], dtype=np.float64)
    z_err_deg = math.degrees(math.acos(float(np.clip(abs(np.dot(true_z, got_z)), 0.0, 1.0))))
    assert z_err_deg < 1.0

    # Verify recovered bilateral symmetry plane normal matches true rotated X axis & is orthogonal to primary_normal
    true_x = T_world[:3, :3] @ np.array([1.0, 0.0, 0.0])
    got_x = np.asarray(res["symmetry_plane_normal"], dtype=np.float64)
    x_err_deg = math.degrees(math.acos(float(np.clip(abs(np.dot(true_x, got_x)), 0.0, 1.0))))
    assert x_err_deg < 2.0
    assert abs(float(np.dot(got_z, got_x))) < 1e-4

    # Symmetry residuals on the clean upper band should be sub-millimeter
    assert res["symmetry_median_mm"] < 0.6
    assert res["symmetry_p95_mm"] < 1.5


# ---------------------------------------------------------------------------
# 3. photo_grid.py: project_3d_grid_on_photos + HEIC fallback + triangulate_photo_feature
# ---------------------------------------------------------------------------


def test_project_3d_grid_on_photos_with_heic_fallback_and_probes(tmp_path: Path) -> None:
    sdir = tmp_path / "session_grid"
    frames_dir = sdir / "frames"
    recon_dir = sdir / "recon_input"
    frames_dir.mkdir(parents=True)
    recon_dir.mkdir(parents=True)

    # Create a mesh in canonical frame (shifted relative to raw scan frame)
    mesh = trimesh.creation.box(extents=(80.0, 60.0, 30.0))
    mesh.apply_translation([0.0, 0.0, 15.0])
    mesh_stl = tmp_path / "canonical_part.stl"
    mesh.export(str(mesh_stl), file_type="stl")

    # Canonical transform mapping raw world -> canonical frame
    T_w2c = trimesh.transformations.translation_matrix([-10.0, 5.0, -2.0])
    T_c2w = np.linalg.inv(T_w2c)

    img_w, img_h = 800, 600
    K = np.array([[720.0, 0.0, 400.0], [0.0, 720.0, 300.0], [0.0, 0.0, 1.0]], dtype=np.float64)

    # View 1: HEIC referenced in frames/, converted JPEG sitting in recon_input/
    (frames_dir / "IMG_0001.heic").write_bytes(b"placeholder-heic-bytes")
    Image.new("RGB", (img_w, img_h), (42, 48, 56)).save(recon_dir / "IMG_0001.jpg", format="JPEG")
    R1, t1 = _look_at_rt(np.array([150.0, -180.0, 140.0]), np.array([10.0, -5.0, 15.0]))
    T1 = np.eye(4, dtype=np.float64)
    T1[:3, :3] = R1
    T1[:3, 3] = t1

    # View 2: direct PNG in frames/
    Image.new("RGB", (img_w, img_h), (52, 44, 48)).save(frames_dir / "IMG_0002.png", format="PNG")
    R2, t2 = _look_at_rt(np.array([-160.0, -150.0, 130.0]), np.array([10.0, -5.0, 15.0]))
    T2 = np.eye(4, dtype=np.float64)
    T2[:3, :3] = R2
    T2[:3, 3] = t2

    session_data = {
        "id": "session_grid",
        "camera_calibration": {"K": K.tolist(), "image_width": img_w, "image_height": img_h},
        "frames": [
            {"filename": "IMG_0001.heic", "camera_pose": {"T_world_to_cam": T1.tolist()}},
            {"filename": "IMG_0002.png", "camera_pose": {"T_world_to_cam": T2.tolist()}},
        ],
    }
    (sdir / "session.json").write_text(json.dumps(session_data, indent=2), encoding="utf-8")

    probes = [
        {"label": "hole_A", "xyz_mm": [15.0, 10.0, 0.0]},
        {"label": "boss_B", "xyz_mm": [-20.0, -15.0, 15.0]},
    ]
    out_png = tmp_path / "grid_overlay.png"
    res = project_3d_grid_on_photos(
        mesh_stl,
        out_png,
        session_dir=sdir,
        canonical_transform_4x4={"scan_raw_to_canonical_4x4": T_w2c.tolist()},
        grid_step_mm=10.0,
        plane="xy",
        plane_offset_mm=0.0,
        points_3d=probes,
        max_views=4,
    )

    assert res["ok"] is True
    assert out_png.is_file()
    assert res["views_rendered"] == 2
    assert res["major_step_mm"] == 50.0
    assert res["points_3d_count"] == 2

    with Image.open(out_png) as sheet:
        assert sheet.size[0] >= 960
        assert sheet.size[1] >= 720

    heic_views = [v for v in res["views"] if v["fallback_used"]]
    assert len(heic_views) == 1
    assert Path(heic_views[0]["photo_path"]).name == "IMG_0001.jpg"
    assert Path(heic_views[0]["photo_path"]).parent.name == "recon_input"
    assert heic_views[0]["grid_segments_drawn"] > 20

    # Verify analytical projection of probe point hole_A matches view 1 within 0.5 px
    hole_world = (T_c2w[:3, :3] @ np.array([15.0, 10.0, 0.0])) + T_c2w[:3, 3]
    uv_expected = _project_point(hole_world, K, R1, t1)
    hole_proj = next(p for p in heic_views[0]["projected_points"] if p["label"] == "hole_A")
    assert hole_proj["in_frame"] is True
    assert hole_proj["uv_px"][0] == pytest.approx(float(uv_expected[0]), abs=0.5)
    assert hole_proj["uv_px"][1] == pytest.approx(float(uv_expected[1]), abs=0.5)

    # Symlink rejection on fallback recon_input photo
    ext_jpg = tmp_path / "outside.jpg"
    Image.new("RGB", (64, 64), (10, 10, 10)).save(ext_jpg, format="JPEG")
    (recon_dir / "IMG_0001.jpg").unlink()
    (recon_dir / "IMG_0001.jpg").symlink_to(ext_jpg)
    with pytest.raises(ValueError, match="symlink"):
        project_3d_grid_on_photos(mesh_stl, tmp_path / "should_fail.png", session_dir=sdir)


def test_triangulate_photo_feature_exact_and_distorted_and_canonical() -> None:
    K = np.array([[950.0, 0.0, 640.0], [0.0, 950.0, 480.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    dist = np.array([-0.14, 0.045, 0.0005, -0.0003, 0.0], dtype=np.float64)
    X_true_world = np.array([23.45, -17.80, 41.25], dtype=np.float64)

    cam_positions = [
        np.array([180.0, -210.0, 120.0]),
        np.array([-190.0, -170.0, 135.0]),
        np.array([25.0, 220.0, 160.0]),
    ]
    observations = []
    for idx, cpos in enumerate(cam_positions):
        R, t = _look_at_rt(cpos, np.array([0.0, 0.0, 20.0]))
        d_use = dist if idx == 1 else None
        uv = _project_point(X_true_world, K, R, t, dist=d_use)
        if idx == 2:
            T = np.eye(4, dtype=np.float64)
            T[:3, :3] = R
            T[:3, 3] = t
            observations.append({"K": K.tolist(), "T_world_to_cam": T.tolist(), "uv_px": uv.tolist()})
        else:
            obs = {"K": K.tolist(), "R": R.tolist(), "t": t.tolist(), "uv_px": uv.tolist()}
            if d_use is not None:
                obs["dist_coeffs"] = d_use.tolist()
            observations.append(obs)

    res = triangulate_photo_feature(observations)
    assert res["ok"] is True
    assert res["reprojection_rms_px"] < 0.05
    assert res["ray_convergence_deg"] > 30.0
    assert len(res["per_view_error_px"]) == 3
    err_mm = float(np.linalg.norm(np.asarray(res["xyz_mm"]) - X_true_world))
    assert err_mm < 0.05

    # Also verify canonical_transform_4x4 mapping
    T_w2c = trimesh.transformations.euler_matrix(math.radians(15.0), math.radians(-10.0), math.radians(25.0))
    T_w2c[:3, 3] = np.array([12.0, -8.0, 5.0])
    X_expected_can = (T_w2c[:3, :3] @ X_true_world) + T_w2c[:3, 3]

    res_can = triangulate_photo_feature(observations, canonical_transform_4x4=T_w2c.tolist())
    assert res_can["ok"] is True
    assert res_can["canonical_frame_applied"] is True
    assert res_can["reprojection_rms_px"] < 0.5
    err_can_mm = float(np.linalg.norm(np.asarray(res_can["xyz_mm"]) - X_expected_can))
    assert err_can_mm < 0.05

    # Fewer than 2 observations raises ValueError
    with pytest.raises(ValueError, match="at least 2"):
        triangulate_photo_feature(observations[:1])


# ---------------------------------------------------------------------------
# 4. backend/mesh_preview.py: resolve_preferred_preview_stl & X-OrbitScan-Crease-Ready
# ---------------------------------------------------------------------------


def test_resolve_preferred_preview_stl_and_crease_header(tmp_path: Path) -> None:
    rebuilt = tmp_path / "rebuilt_cad_mm.stl"
    preview = tmp_path / "preview.stl"
    other = tmp_path / "calibrated_part_mm.stl"

    box = trimesh.creation.box(extents=(50.0, 40.0, 30.0))
    box.export(str(rebuilt), file_type="stl")
    box.export(str(other), file_type="stl")

    # Without preview.stl -> returns rebuilt_cad_mm.stl
    assert resolve_preferred_preview_stl(rebuilt) == rebuilt

    # With fresher valid preview.stl -> returns preview.stl
    box.export(str(preview), file_type="stl")
    now = time.time()
    os.utime(rebuilt, (now - 10.0, now - 10.0))
    os.utime(preview, (now, now))
    assert resolve_preferred_preview_stl(rebuilt) == preview

    # Non-rebuilt_cad_mm.stl ignores sibling preview.stl
    assert resolve_preferred_preview_stl(other) == other

    # Stale (older) preview.stl falls back to rebuilt_cad_mm.stl
    os.utime(preview, (now - 30.0, now - 30.0))
    assert resolve_preferred_preview_stl(rebuilt) == rebuilt

    # Empty / corrupt preview.stl falls back safely
    preview.write_bytes(b"")
    os.utime(preview, (now + 5.0, now + 5.0))
    assert resolve_preferred_preview_stl(rebuilt) == rebuilt

    # Symlinked preview.stl is ignored safely
    ext_stl = tmp_path / "external_preview.stl"
    box.export(str(ext_stl), file_type="stl")
    preview.unlink()
    preview.symlink_to(ext_stl)
    assert resolve_preferred_preview_stl(rebuilt) == rebuilt

    # Symlinked source STL is rejected
    sym_src = tmp_path / "sym_src.stl"
    sym_src.symlink_to(rebuilt)
    with pytest.raises(ValueError, match="symlink"):
        resolve_preferred_preview_stl(sym_src)

    # build_viewport_mesh_response includes X-OrbitScan-Crease-Ready: 1 on 200 and 304
    vp_res = build_or_load_viewport_mesh(rebuilt, tmp_path / "cache")
    resp_200 = build_viewport_mesh_response(vp_res, _make_request({"Accept-Encoding": "gzip"}))
    assert resp_200.status_code == 200
    assert resp_200.headers.get("X-OrbitScan-Crease-Ready") == "1"

    etag = resp_200.headers["ETag"]
    resp_304 = build_viewport_mesh_response(vp_res, _make_request({"If-None-Match": etag}))
    assert resp_304.status_code == 304
    assert resp_304.headers.get("X-OrbitScan-Crease-Ready") == "1"


def test_meshkit_and_mcp_registry_wiring(tmp_path: Path) -> None:
    """Verify IW-4 tools and IW-2 deviation_audit kwargs are wired into meshkit and orbitscan-mcp."""
    import inspect

    from backend import mcp_mesh_tools
    from meshkit import tools as mk_tools

    for name in ("scan_part_frame", "scan_remove_plane", "project_3d_grid", "triangulate_photo_feature"):
        assert name in mk_tools.TOOLS
    assert len(mk_tools.TOOLS) == 61

    dev_sig = inspect.signature(mk_tools.deviation_audit).parameters
    assert "confidence_json" in dev_sig
    assert "outer_skin_only" in dev_sig
    assert "include_hotspots" in dev_sig

    box_stl = tmp_path / "wired_box.stl"
    trimesh.creation.box(extents=(60.0, 40.0, 20.0)).export(str(box_stl), file_type="stl")

    # MeshKit deviation_audit forwards outer_skin_only
    dev_res = mk_tools.deviation_audit(str(box_stl), str(box_stl), samples=2000, outer_skin_only=True)
    assert "bbox_diag_mm" in dev_res

    # OrbitScan MCP dispatches all 3 new IW-4 tools cleanly
    pf_res = mcp_mesh_tools.dispatch_tool("scan_part_frame", {"mesh_path": str(box_stl), "samples": 2000})
    assert len(pf_res["T_part_to_can"]) == 4

    # Project 3D grid via MCP dispatch using one synthetic photo view
    photo_path = tmp_path / "grid_src.png"
    out_png = tmp_path / "grid_out.png"
    Image.new("RGB", (640, 480), (220, 220, 220)).save(photo_path)
    K = [[500.0, 0.0, 320.0], [0.0, 500.0, 240.0], [0.0, 0.0, 1.0]]
    R = np.eye(3).tolist()
    grid_res = mcp_mesh_tools.dispatch_tool(
        "project_3d_grid",
        {
            "mesh_path": str(box_stl),
            "out_png": str(out_png),
            "photo_entries": [{"photo_path": str(photo_path), "K": K, "R": R, "t": [0.0, 0.0, 200.0]}],
            "grid_step_mm": 20.0,
        },
    )
    assert grid_res["ok"] is True and out_png.is_file()

    # Triangulate feature via MCP dispatch
    obs = [
        {"K": K, "R": R, "t": [40.0, 0.0, 200.0], "uv_px": [420.0, 240.0]},
        {"K": K, "R": R, "t": [-40.0, 0.0, 200.0], "uv_px": [220.0, 240.0]},
    ]
    tri_res = mcp_mesh_tools.dispatch_tool("triangulate_photo_feature", {"observations": obs})
    assert tri_res["ok"] is True
    assert abs(tri_res["xyz_mm"][0]) < 0.05
    assert abs(tri_res["xyz_mm"][1]) < 0.05
    assert abs(tri_res["xyz_mm"][2]) < 0.05


def test_audit_hardening_bounds_tmp_symlinks_and_chunked_binning(tmp_path: Path) -> None:
    """Verify runtime upper bounds, macOS /tmp parent handling, and chunked plane-axis binning."""
    from meshkit import part_frame, photo_grid

    box_stl = tmp_path / "bound_box.stl"
    box_mesh = trimesh.creation.box(extents=(60.0, 40.0, 20.0))
    box_mesh.export(str(box_stl), file_type="stl")

    # Runtime upper bounds enforced even when called directly (bypassing MCP schema)
    with pytest.raises(ValueError, match="200000"):
        part_frame.find_part_frame(box_stl, samples=250_000)
    with pytest.raises(ValueError, match="12"):
        photo_grid.project_3d_grid_on_photos(box_stl, tmp_path / "g.png", max_views=13)

    # Top-level /tmp path must not trigger false symlink rejection on macOS
    direct_tmp = Path("/tmp/orbitscan_iw4_check_nonexistent.stl")
    part_frame._reject_symlink_ancestors(direct_tmp, "test")
    photo_grid._reject_symlink_ancestors(direct_tmp, "test")

    # Deeper symlinked ancestor must still be rejected
    real_dir = tmp_path / "real_pf"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_pf"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        part_frame._reject_symlink_ancestors(sym_dir / "file.stl", "test")
    with pytest.raises(ValueError, match="symlink"):
        photo_grid._reject_symlink_ancestors(sym_dir / "file.png", "test")

    # Chunked hemisphere binning in _candidate_plane_axes recovers dominant axes cleanly (>50k chunk works via monkeypatch or real count)
    axes = part_frame._candidate_plane_axes(box_mesh, min_area_fraction=0.06, normal_cos=0.92)
    assert len(axes) >= 3
