# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for CW-1 Stage-1 RANSAC primitive decomposition and scan confidence/putty masking."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import manifold3d as m3d
import numpy as np
from PIL import Image
import pytest
import trimesh

from backend.cad_primitive_decomp import (
    decompose_scan_primitives as backend_decompose,
    mask_scan_confidence as backend_mask,
)
from meshkit.primitive_decomp import decompose_scan_primitives, mask_scan_confidence


def _manifold_to_trimesh(man: m3d.Manifold) -> trimesh.Trimesh:
    m = man.to_mesh()
    verts = np.asarray(m.vert_properties[:, :3], dtype=np.float64)
    faces = np.asarray(m.tri_verts, dtype=np.int64)
    return trimesh.Trimesh(vertices=verts, faces=faces, process=False)


def _make_headlamp_bucket_solid() -> trimesh.Trimesh:
    """Synthetic NC50-like headlamp bucket: tapered cone along Y trimmed by flat cheeks + front/rear planes."""
    # Frustum cone along Z first: r_low=55 mm (front), r_high=36 mm (rear), height=72 mm
    cone = m3d.Manifold.cylinder(height=72.0, radius_low=55.0, radius_high=36.0, quality=72)
    # Trim left and right side cheeks with crisp flat planes at x = ±46 mm
    cheek_box = m3d.Manifold.cube([92.0, 140.0, 100.0], center=True).translate([0.0, 0.0, 36.0])
    trimmed = cone ^ cheek_box
    # Rotate so cone axis lies along +Y (front rim at y=-36, rear flat at y=+36) and sit Z_min = 0
    mesh = _manifold_to_trimesh(trimmed)
    rx = trimesh.transformations.rotation_matrix(-math.pi / 2.0, [1.0, 0.0, 0.0])
    mesh.apply_transform(rx)
    mesh.apply_translation([0.0, -36.0, -float(mesh.bounds[0, 2])])
    return mesh


def _make_open_concave_bucket_with_putty() -> trimesh.Trimesh:
    """Dark concave open-top cup/bucket with bright blue mounting putty blob near the bottom."""
    outer = m3d.Manifold.cylinder(height=60.0, radius_low=40.0, radius_high=44.0, quality=64)
    inner = m3d.Manifold.cylinder(height=54.0, radius_low=32.0, radius_high=36.0, quality=64).translate(
        [0.0, 0.0, 8.0]
    )
    bucket = _manifold_to_trimesh(outer - inner)
    # Paint dark charcoal albedo across the bucket
    bucket_colors = np.tile(np.array([34, 37, 41, 255], dtype=np.uint8), (len(bucket.vertices), 1))
    bucket.visual = trimesh.visual.ColorVisuals(mesh=bucket, vertex_colors=bucket_colors)

    # Bright blue mounting putty blob stuck near the bottom edge (z in [0, 10])
    putty = trimesh.creation.icosphere(subdivisions=2, radius=9.0)
    putty.apply_translation([38.0, 0.0, 6.0])
    putty_colors = np.tile(np.array([25, 115, 242, 255], dtype=np.uint8), (len(putty.vertices), 1))
    putty.visual = trimesh.visual.ColorVisuals(mesh=putty, vertex_colors=putty_colors)

    return trimesh.util.concatenate([bucket, putty])


# ---------------------------------------------------------------------------
# 1. Backend wrapper parity & symlink security
# ---------------------------------------------------------------------------


def test_backend_wrapper_reexports_and_symlink_refusal(tmp_path: Path) -> None:
    assert backend_decompose is decompose_scan_primitives
    assert backend_mask is mask_scan_confidence

    box = trimesh.creation.box(extents=[40.0, 30.0, 20.0])
    real_stl = tmp_path / "part.stl"
    box.export(str(real_stl))

    sym_stl = tmp_path / "sym_part.stl"
    sym_stl.symlink_to(real_stl)
    with pytest.raises(ValueError, match="symlink"):
        decompose_scan_primitives(sym_stl)
    with pytest.raises(ValueError, match="symlink"):
        mask_scan_confidence(sym_stl)

    victim = tmp_path / "victim.json"
    victim.write_text("{}", encoding="utf-8")
    sym_out = tmp_path / "sym_out.json"
    sym_out.symlink_to(victim)
    with pytest.raises(ValueError, match="symlink"):
        decompose_scan_primitives(real_stl, out_json=sym_out)
    with pytest.raises(ValueError, match="symlink"):
        mask_scan_confidence(real_stl, out_json=sym_out)

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    box.export(str(real_dir / "nested.stl"))
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        decompose_scan_primitives(real_stl, out_json=sym_dir / "out.json")
    with pytest.raises(ValueError, match="symlink"):
        decompose_scan_primitives(sym_dir / "nested.stl")
    with pytest.raises(ValueError, match="symlink"):
        mask_scan_confidence(sym_dir / "nested.stl")
    with pytest.raises(ValueError, match="symlink"):
        mask_scan_confidence(real_stl, session_dir=sym_dir)
    with pytest.raises(ValueError, match="symlink"):
        mask_scan_confidence(real_stl, session_dir=sym_dir / "sub_session")


# ---------------------------------------------------------------------------
# 2. decompose_scan_primitives: Prismatic, Cone/Bucket, Cylinder, Organic
# ---------------------------------------------------------------------------


def test_decompose_prismatic_block_planes_symmetry_creases_and_json(tmp_path: Path) -> None:
    box = trimesh.creation.box(extents=[60.0, 40.0, 24.0]).subdivide().subdivide()
    box.apply_translation([0.0, 0.0, 12.0])
    stl = tmp_path / "prismatic_box.stl"
    box.export(str(stl))
    out_json = tmp_path / "decomp.json"

    res = decompose_scan_primitives(stl, out_json=out_json)

    assert res["ok"] is True
    assert Path(res["out_json"]).is_file()
    disk = json.loads(out_json.read_text(encoding="utf-8"))
    assert disk["recommended_strategy"] == "prismatic_boolean"
    assert res["recommended_strategy"] == "prismatic_boolean"
    assert res["primitive_coverage_fraction"] >= 0.95
    assert len(res["planes"]) == 6
    assert res["symmetry_plane"]["detected"] is True
    assert res["symmetry_plane"]["mirror_median_mm"] < 0.5
    assert len(res["sharp_creases"]) >= 8
    assert all(c["dihedral_deg"] >= 85.0 for c in res["sharp_creases"][:8])
    assert len(res["primitive_intersections"]) >= 8
    assert any(it["kind"] == "plane_plane_line" for it in res["primitive_intersections"])


def test_decompose_tapered_headlamp_bucket_recovers_cone_planes_and_intersections(tmp_path: Path) -> None:
    bucket = _make_headlamp_bucket_solid()
    stl = tmp_path / "nc50_bucket.stl"
    bucket.export(str(stl))

    res = decompose_scan_primitives(stl, max_planes=8, max_cylinders=4)

    assert res["ok"] is True
    assert res["primitive_coverage_fraction"] >= 0.75
    assert res["recommended_strategy"] == "primitive_intersection_shell"

    # Tapered cone recovered accurately (true half-angle = atan((55-36)/72) ~= 14.78 deg)
    cones = [c for c in res["cylinders_and_cones"] if c["kind"] == "cone"]
    assert len(cones) >= 1
    cone = cones[0]
    expected_half_deg = math.degrees(math.atan((55.0 - 36.0) / 72.0))
    assert abs(cone["half_angle_deg"] - expected_half_deg) < 2.5
    assert abs(max(cone["radius_top_mm"], cone["radius_bottom_mm"]) - 55.0) < 2.5
    assert abs(min(cone["radius_top_mm"], cone["radius_bottom_mm"]) - 36.0) < 2.5
    assert abs(cone["axis"][1]) > 0.98

    # Dominant planes (front rim, rear flat, side cheeks) + plane-cone intersections
    assert len(res["planes"]) >= 4
    assert any(it["kind"] in ("plane_cone_circle", "plane_cone_seam") for it in res["primitive_intersections"])
    assert res["symmetry_plane"]["detected"] is True


def test_decompose_cylinder_and_organic_blob_strategies(tmp_path: Path) -> None:
    # A) Pure cylinder with flat end caps
    cyl = trimesh.creation.cylinder(radius=25.0, height=60.0, sections=64)
    cyl.apply_translation([0.0, 0.0, 30.0])
    cyl_stl = tmp_path / "cylinder.stl"
    cyl.export(str(cyl_stl))

    res_cyl = decompose_scan_primitives(cyl_stl)
    assert len(res_cyl["cylinders_and_cones"]) >= 1
    c0 = res_cyl["cylinders_and_cones"][0]
    assert c0["kind"] == "cylinder"
    assert abs(c0["radius_mm"] - 25.0) < 0.8
    assert c0["half_angle_deg"] == 0.0
    assert res_cyl["primitive_coverage_fraction"] >= 0.90
    assert any(it["kind"] == "plane_cylinder_circle" for it in res_cyl["primitive_intersections"])

    # B) Organic sculpted wavy ellipsoid -> organic_nurbs_loft
    blob = trimesh.creation.icosphere(subdivisions=3, radius=30.0)
    v = blob.vertices.copy()
    v[:, 0] *= 1.35 + 0.18 * np.sin(v[:, 1] * 0.14)
    v[:, 1] *= 0.90 + 0.20 * np.cos(v[:, 2] * 0.16)
    v[:, 2] *= 0.80 + 0.16 * np.sin(v[:, 0] * 0.13)
    blob.vertices = v
    blob_stl = tmp_path / "organic_blob.stl"
    blob.export(str(blob_stl))

    res_blob = decompose_scan_primitives(blob_stl)
    assert res_blob["primitive_coverage_fraction"] < 0.30
    assert res_blob["recommended_strategy"] == "organic_nurbs_loft"


# ---------------------------------------------------------------------------
# 3. mask_scan_confidence: Platter, Putty (Mesh Color & Photos), Occluded Cavity
# ---------------------------------------------------------------------------


def test_mask_scan_confidence_detects_platter_putty_and_occluded_cavity(tmp_path: Path) -> None:
    mesh = _make_open_concave_bucket_with_putty()
    ply_path = tmp_path / "dark_bucket_with_blue_putty.ply"
    mesh.export(str(ply_path))
    out_json = tmp_path / "confidence.json"

    res = mask_scan_confidence(ply_path, out_json=out_json, platter_band_mm=3.0)

    assert res["ok"] is True
    assert Path(res["out_json"]).is_file()
    kinds = {z["kind"] for z in res["untrusted_zones"]}
    assert "platter_contact" in kinds
    assert "fixture_putty" in kinds
    assert "occluded_cavity" in kinds
    assert res["fixture_detected"] is True
    assert res["occluded_cavity_detected"] is True
    assert res["wall_thickness_readable"] is False
    assert 0.0 < res["trusted_face_fraction"] < 0.90
    assert len(res["recommended_ignore_boxes_mm"]) == len(res["untrusted_zones"])
    assert all(len(box) == 6 for box in res["recommended_ignore_boxes_mm"])

    # Putty zone bounding box must tightly cover the blue putty blob at (38, 0, 6)
    putty_zone = next(z for z in res["untrusted_zones"] if z["kind"] == "fixture_putty")
    pb = putty_zone["bounds_mm"]
    assert pb[0] <= 38.0 <= pb[3]
    assert pb[1] <= 0.0 <= pb[4]
    assert pb[2] <= 6.0 <= pb[5]


def test_mask_scan_confidence_clean_convex_solid_has_readable_walls(tmp_path: Path) -> None:
    box = trimesh.creation.box(extents=[50.0, 40.0, 30.0]).subdivide().subdivide()
    box.apply_translation([0.0, 0.0, 15.0])
    stl = tmp_path / "clean_box.stl"
    box.export(str(stl))

    res = mask_scan_confidence(stl, platter_band_mm=3.0)
    assert res["ok"] is True
    assert res["fixture_detected"] is False
    assert res["occluded_cavity_detected"] is False
    assert res["wall_thickness_readable"] is True
    assert res["trusted_face_fraction"] >= 0.70


def test_mask_scan_confidence_detects_putty_from_calibrated_session_photos(tmp_path: Path) -> None:
    """When an uncolored STL is paired with calibrated photos showing a blue putty patch, putty is detected."""
    box = trimesh.creation.box(extents=[40.0, 40.0, 40.0]).subdivide().subdivide().subdivide()
    box.apply_translation([0.0, 0.0, 20.0])  # X,Y in [-20, 20], Z in [0, 40]
    stl = tmp_path / "uncolored_part.stl"
    box.export(str(stl))

    # Build a synthetic front camera looking along +Y at the front face (Y = -20):
    # OpenCV cam: X_cam = X_world, Y_cam = -Z_world + 20, Z_cam = Y_world + 120
    # At front face (Y=-20): Z_cam = 100 mm; X in [-20,20] -> u in [60,140]; Z in [0,40] -> Y_cam in [-20,20] -> v in [60,140]
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    img = np.full((200, 200, 3), [42, 44, 48], dtype=np.uint8)
    # Paint bright blue mounting putty patch on lower-right corner of the front face (u in [112..145], v in [115..145])
    img[115:145, 112:145] = [20, 120, 245]
    photo_path = frames_dir / "front.png"
    Image.fromarray(img).save(photo_path)

    R = [[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]
    t = [0.0, 20.0, 120.0]
    K = [[200.0, 0.0, 100.0], [0.0, 200.0, 100.0], [0.0, 0.0, 1.0]]
    session_data: dict[str, Any] = {
        "frames": [
            {
                "filename": "front.png",
                "analysis": {"pose": {"K": K, "R_world_to_cam": R, "t_world_to_cam_mm": t}},
            }
        ]
    }

    res = mask_scan_confidence(stl, session_dir=tmp_path, session_data=session_data, platter_band_mm=2.0)
    assert res["ok"] is True
    assert res["fixture_detected"] is True
    putty_zones = [z for z in res["untrusted_zones"] if z["kind"] == "fixture_putty"]
    assert len(putty_zones) >= 1
    assert "session_photos" in putty_zones[0]["reason"]


def test_mask_scan_confidence_t_mat_to_cam_k_rescaling_and_session_json_autoload(tmp_path: Path) -> None:
    """Supports 4x4 T_mat_to_cam, K rescaling when image_size differs, CLI session.json auto-load, and 16 MiB/symlink guards."""
    box = trimesh.creation.box(extents=[40.0, 40.0, 40.0]).subdivide().subdivide().subdivide()
    box.apply_translation([0.0, 0.0, 20.0])
    stl = tmp_path / "uncolored_part_tmat.stl"
    box.export(str(stl))

    # Decoded image is 200x200, while stored pose K was calibrated for image_size=[400, 400] (2x scale!)
    sdir = tmp_path / "cli_session"
    frames_dir = sdir / "frames"
    frames_dir.mkdir(parents=True)
    img = np.full((200, 200, 3), [42, 44, 48], dtype=np.uint8)
    img[115:145, 112:145] = [20, 120, 245]
    Image.fromarray(img).save(frames_dir / "front_tmat.png")

    T_mat_to_cam = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, -1.0, 20.0],
        [0.0, 1.0, 0.0, 120.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
    K_400 = [[400.0, 0.0, 200.0], [0.0, 400.0, 200.0], [0.0, 0.0, 1.0]]
    session_payload: dict[str, Any] = {
        "frames": [
            {
                "filename": "front_tmat.png",
                "analysis": {
                    "pose": {
                        "K": K_400,
                        "T_mat_to_cam": T_mat_to_cam,
                        "image_size": [400, 400],
                    }
                },
            }
        ]
    }
    (sdir / "session.json").write_text(json.dumps(session_payload), encoding="utf-8")

    # CLI mode: session_data=None -> auto-loads session.json, uses T_mat_to_cam, rescales K from 400->200
    res = mask_scan_confidence(stl, session_dir=sdir, session_data=None, platter_band_mm=2.0)
    assert res["ok"] is True
    assert res["fixture_detected"] is True
    putty_zones = [z for z in res["untrusted_zones"] if z["kind"] == "fixture_putty"]
    assert len(putty_zones) >= 1
    assert "session_photos" in putty_zones[0]["reason"]

    # Symlinked session.json must be refused
    sym_sdir = tmp_path / "sym_sj_session"
    sym_sdir.mkdir()
    (sym_sdir / "session.json").symlink_to(sdir / "session.json")
    with pytest.raises(ValueError, match="symlink"):
        mask_scan_confidence(stl, session_dir=sym_sdir, session_data=None)

    # Oversized session.json (> 16 MiB) must be refused before reading into memory
    big_sdir = tmp_path / "big_sj_session"
    big_sdir.mkdir()
    big_sj = big_sdir / "session.json"
    with big_sj.open("wb") as fh:
        fh.truncate(16 * 1024 * 1024 + 16)
    with pytest.raises(ValueError, match="16 MiB"):
        mask_scan_confidence(stl, session_dir=big_sdir, session_data=None)
