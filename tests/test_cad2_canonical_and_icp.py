# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & integration tests for Wave 4A-Geom: canonical scan pre-pass, normal-gated ICP,
single-sided hollow grading, RDP cross-sections, raycast profile, camera sidecars, and canonical photo labels.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict

import cv2
import numpy as np
import pytest
import trimesh
from PIL import Image

from backend.cad_canonical import prepare_canonical_scan
from backend.cad_detail_vision import render_scan_vs_cad_6x3
from backend.cad_vision import render_scan_vs_cad, select_representative_scan_photos
from backend.mcp_mesh_tools import (
    MCP_TOOLS_SPEC,
    TOOL_FUNCTIONS,
    _trimmed_svd_icp,
    compare_cad_to_scan,
    raycast_surface_profile,
    render_comparison_views,
    slice_cross_sections,
)


def _rotation_x(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    m = np.eye(4, dtype=np.float64)
    m[1, 1], m[1, 2] = c, -s
    m[2, 1], m[2, 2] = s, c
    return m


def _rotation_z(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    m = np.eye(4, dtype=np.float64)
    m[0, 0], m[0, 1] = c, -s
    m[1, 0], m[1, 1] = s, c
    return m


def _make_hollow_box_mesh(
    outer: tuple[float, float, float] = (60.0, 40.0, 24.0),
    wall: float = 3.0,
) -> trimesh.Trimesh:
    """Create a watertight hollow box (outer shell minus inner cavity) via exact manifold/trimesh construction."""
    ox, oy, oz = outer
    ix, iy, iz = ox - 2.0 * wall, oy - 2.0 * wall, oz - 2.0 * wall
    outer_box = trimesh.creation.box(extents=[ox, oy, oz])
    outer_box.apply_translation([0.0, 0.0, oz / 2.0])
    inner_box = trimesh.creation.box(extents=[ix, iy, iz])
    inner_box.apply_translation([0.0, 0.0, oz / 2.0])
    # Flip inner box normals inward so combined mesh has true inward-facing cavity walls
    inner_box.invert()
    hollow = trimesh.util.concatenate([outer_box, inner_box])
    return hollow


def _make_outer_only_open_shell(outer: tuple[float, float, float] = (60.0, 40.0, 24.0)) -> trimesh.Trimesh:
    """Create a non-watertight single-sided outer shell (top + 4 sides, open bottom) matching outer box."""
    ox, oy, oz = outer
    box = trimesh.creation.box(extents=[ox, oy, oz])
    box.apply_translation([0.0, 0.0, oz / 2.0])
    # Subdivide for dense surface sampling and strip bottom downward faces
    box = box.subdivide().subdivide()
    keep = box.face_normals[:, 2] > -0.75
    return box.submesh([np.flatnonzero(keep)], append=True, repair=False)


# ---------------------------------------------------------------------------
# 1. Canonical Pre-Pass 3-Tier Leveling Guard
# ---------------------------------------------------------------------------


def test_canonical_tier1_calibrated_bypass_preserves_domed_part(tmp_path: Path) -> None:
    """Tier 1 calibrated turntable scans skip floor trim & 3D pitch/roll leveling."""
    # Asymmetric ellipsoid dome (no flat base) rotated 20 deg in yaw
    dome = trimesh.creation.icosphere(subdivisions=3, radius=1.0)
    dome.apply_scale([40.0, 24.0, 18.0])
    dome.apply_transform(_rotation_z(20.0))
    dome.apply_translation([12.0, -7.0, 25.0])
    raw_stl = tmp_path / "calibrated_dome.stl"
    dome.export(str(raw_stl))

    work_dir = tmp_path / "work"
    session_data = {
        "metrology": {
            "calibrated": True,
            "calibration_method": "pose_direct_rig_kinematics_sim3",
        }
    }
    res = prepare_canonical_scan(raw_stl, work_dir, session_data=session_data)

    assert res["tier"] == "tier1_calibrated_bypass"
    assert res["leveling_applied"] is False
    assert res["floor_trim_z_mm"] is None
    assert Path(res["canonical_stl_path"]).is_file()
    assert Path(res["transform_json_path"]).is_file()

    tf = np.asarray(res["scan_raw_to_canonical_4x4"], dtype=np.float64)
    tf_inv = np.asarray(res["canonical_to_scan_raw_4x4"], dtype=np.float64)
    assert np.allclose(tf_inv @ tf, np.eye(4), atol=1e-5)
    # Z axis was not tilted (pure Z-yaw)
    assert abs(tf[2, 2] - 1.0) < 1e-6

    canon = trimesh.load(res["canonical_stl_path"], force="mesh")
    assert abs(float(canon.bounds[0, 2])) < 0.05
    # Longest XY axis aligned to X (~80 mm) and shorter to Y (~48 mm)
    assert canon.extents[0] > canon.extents[1]


def test_canonical_tier2_and_tier3_trims_floor_and_levels_tilted_handheld(tmp_path: Path) -> None:
    """Uncalibrated tilted handheld scan with an overhanging floor sheet is trimmed and leveled."""
    # Part: 60 x 36 x 28 mm box tilted 11 deg around X, sitting above a large flat floor sheet at Z=0
    part = trimesh.creation.box(extents=[60.0, 36.0, 28.0]).subdivide().subdivide()
    part.apply_translation([0.0, 0.0, 14.0])
    part.apply_transform(_rotation_x(11.0))
    # Lift cleanly above floor sheet
    part.apply_translation([0.0, 0.0, 4.0 - float(part.bounds[0, 2])])

    # Wide thin floor disk at Z = 0..0.8 mm (overhangs XY well beyond the part)
    floor = trimesh.creation.cylinder(radius=75.0, height=0.8, sections=48)
    floor.apply_translation([0.0, 0.0, 0.4])

    combined = trimesh.util.concatenate([part, floor])
    raw_stl = tmp_path / "tilted_handheld_floor.stl"
    combined.export(str(raw_stl))

    res = prepare_canonical_scan(raw_stl, tmp_path / "work", session_data={"metrology": {"calibrated": False}})

    assert res["floor_trim_z_mm"] is not None
    assert res["leveling_applied"] is True
    assert res["tier"] == "tier3_leveled"
    assert 8.0 <= res["tilt_deg_removed"] <= 14.0

    canon = trimesh.load(res["canonical_stl_path"], force="mesh")
    # Extents should match the 60 x 36 x 28 mm block closely after floor trim + leveling
    assert abs(float(canon.extents[0]) - 60.0) < 1.5
    assert abs(float(canon.extents[1]) - 36.0) < 1.5
    assert abs(float(canon.extents[2]) - 28.0) < 1.5
    assert abs(float(canon.bounds[0, 2])) < 0.05


def test_canonical_tier2_preserves_watertight_l_bracket_flange(tmp_path: Path) -> None:
    """Watertight L-bracket horizontal base flange must NEVER be chopped off as a floor sheet."""
    import manifold3d as m3d

    base = m3d.Manifold.cube([60.0, 30.0, 8.0], center=False).translate([-30.0, -15.0, 0.0])
    wall = m3d.Manifold.cube([8.0, 30.0, 48.0], center=False).translate([-30.0, -15.0, 0.0])
    geo = (base + wall).to_mesh()
    bracket = trimesh.Trimesh(vertices=geo.vert_properties[:, :3], faces=geo.tri_verts, process=True)
    assert bracket.is_watertight

    raw_stl = tmp_path / "watertight_l_bracket.stl"
    bracket.export(str(raw_stl))

    res = prepare_canonical_scan(
        raw_stl,
        tmp_path / "work",
        session_data={"metrology": {"calibrated": True, "calibration_method": "handheld_known_dimension"}},
    )
    assert res["floor_trim_z_mm"] is None
    canon = trimesh.load(res["canonical_stl_path"], force="mesh")
    assert sorted(round(float(e), 1) for e in canon.extents) == [30.0, 48.0, 60.0]


def test_canonical_tier3_rejects_leveling_on_curved_domed_part(tmp_path: Path) -> None:
    """Curved uncalibrated scan without a flat supporting base must NOT be tilted by Tier 3."""
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=30.0)
    sphere.apply_scale([1.4, 0.85, 0.7])
    raw_stl = tmp_path / "curved_domed.stl"
    sphere.export(str(raw_stl))

    res = prepare_canonical_scan(raw_stl, tmp_path / "work", session_data=None)
    assert res["leveling_applied"] is False
    assert res["floor_trim_z_mm"] is None
    assert res["tier"] == "tier3_level_rejected_z_yaw_only"


def test_canonical_rejects_symlinks_and_scales_meters_to_mm(tmp_path: Path) -> None:
    """Refuses symlinked inputs/work_dir and auto-scales meter scans to millimeters."""
    box_m = trimesh.creation.box(extents=[0.08, 0.04, 0.02])
    real_stl = tmp_path / "meter_box.stl"
    box_m.export(str(real_stl))

    sym_stl = tmp_path / "sym_box.stl"
    sym_stl.symlink_to(real_stl)
    with pytest.raises(ValueError, match="symlink"):
        prepare_canonical_scan(sym_stl, tmp_path / "work_ok")

    real_work = tmp_path / "real_work"
    real_work.mkdir()
    sym_work = tmp_path / "sym_work"
    sym_work.symlink_to(real_work)
    with pytest.raises(ValueError, match="symlink"):
        prepare_canonical_scan(real_stl, sym_work)

    res = prepare_canonical_scan(real_stl, tmp_path / "work_m", session_data={"metrology": {"calibrated": True}})
    assert res["scale_to_mm"] == pytest.approx(1000.0)
    assert abs(res["extents_mm"][0] - 80.0) < 0.2
    tf = np.asarray(res["scan_raw_to_canonical_4x4"], dtype=np.float64)
    tf_inv = np.asarray(res["canonical_to_scan_raw_4x4"], dtype=np.float64)
    assert np.allclose(tf_inv @ tf, np.eye(4), atol=1e-5)


# ---------------------------------------------------------------------------
# 2. .camera.json Sidecar Round-Trip Unprojection via photo_markups
# ---------------------------------------------------------------------------


def test_camera_sidecar_roundtrip_unprojection_4view_and_6x3(tmp_path: Path) -> None:
    """Drawing a red callout circle on rendered comparison sheets unprojects to exact 3D surface coords."""
    from meshkit.tools import photo_markups

    box = trimesh.creation.box(extents=[60.0, 40.0, 20.0])
    box.apply_translation([0.0, 0.0, 10.0])  # Canonical: X in [-30,30], Y in [-20,20], Z in [0,20]
    scan_stl = tmp_path / "scan_canonical.stl"
    cad_stl = tmp_path / "rebuilt_cad_mm.stl"
    box.export(str(scan_stl))
    box.export(str(cad_stl))

    # A) 4-view render_comparison_views sidecar
    out_4v = tmp_path / "comparison_views.png"
    res_4v = render_comparison_views(str(scan_stl), str(cad_stl), str(out_4v))
    sidecar_4v = Path(res_4v["camera_sidecar_path"])
    assert sidecar_4v.is_file()
    cam_data = json.loads(sidecar_4v.read_text(encoding="utf-8"))
    assert len(cam_data["panels"]) == 4

    # Draw a red circle centered on the Top (XY) panel center -> should unproject to ~(0, 0, 20) mm!
    top_panel = cam_data["panels"][0]
    x0, y0, x1, y1 = top_panel["box"]
    cx, cy = int(round((x0 + x1) * 0.5)), int(round((y0 + y1) * 0.5))
    img_bgr = cv2.imread(str(out_4v))
    assert img_bgr is not None
    cv2.circle(img_bgr, (cx, cy), 14, (0, 0, 255), thickness=4)
    marked_4v = tmp_path / "comparison_views_marked.png"
    cv2.imwrite(str(marked_4v), img_bgr)

    mk_4v = photo_markups(str(marked_4v), sheet_png=str(out_4v), base_image_path=str(out_4v))
    assert len(mk_4v["callouts"]) >= 1
    loc_4v = mk_4v["callouts"][0].get("location")
    assert loc_4v is not None and "point" in loc_4v
    assert loc_4v["panel"] == "Top (XY)"
    pt = np.asarray(loc_4v["point"], dtype=np.float64)
    assert abs(pt[0] - 0.0) < 1.5
    assert abs(pt[1] - 0.0) < 1.5
    assert abs(pt[2] - 20.0) < 0.5

    # B) 6x3 render_scan_vs_cad_6x3 sidecar
    from meshkit.sheet_camera import sidecar_path

    out_6x3 = tmp_path / "scan_vs_cad_6x3.png"
    render_scan_vs_cad(scan_stl, cad_stl, out_6x3)
    sidecar_6x3 = sidecar_path(out_6x3)
    assert sidecar_6x3.is_file()
    cam_6x3 = json.loads(sidecar_6x3.read_text(encoding="utf-8"))
    assert len(cam_6x3["panels"]) == 18

    # Draw a red circle centered on `scan_front` (row 0, col 0) -> hits front face Y = -20, X = 0, Z = 10
    front_panel = next(p for p in cam_6x3["panels"] if p["name"] == "scan_front")
    fx0, fy0, fx1, fy1 = front_panel["box"]
    fcx, fcy = int(round((fx0 + fx1) * 0.5)), int(round((fy0 + fy1) * 0.5))
    img6 = cv2.imread(str(out_6x3))
    assert img6 is not None
    cv2.circle(img6, (fcx, fcy), 14, (0, 0, 255), thickness=4)
    marked_6x3 = tmp_path / "scan_vs_cad_6x3_marked.png"
    cv2.imwrite(str(marked_6x3), img6)

    mk_6x3 = photo_markups(str(marked_6x3), sheet_png=str(out_6x3), base_image_path=str(out_6x3))
    assert len(mk_6x3["callouts"]) >= 1
    loc_6x3 = mk_6x3["callouts"][0].get("location")
    assert loc_6x3 is not None and "point" in loc_6x3
    assert loc_6x3["panel"] == "scan_front"
    pt_f = np.asarray(loc_6x3["point"], dtype=np.float64)
    assert abs(pt_f[0] - 0.0) < 1.5
    assert abs(pt_f[1] - (-20.0)) < 0.5
    assert abs(pt_f[2] - 10.0) < 1.5

    # Direct render_scan_vs_cad_6x3 with write_camera_sidecar=False skips writing sidecar
    out_noside = tmp_path / "noside.png"
    render_scan_vs_cad_6x3(box, box, out_noside, scan_path=scan_stl, cad_path=cad_stl, write_camera_sidecar=False)
    assert not sidecar_path(out_noside).exists()

    # C) Off-center Isometric 3D unprojection (verifies zero 180 deg axis flip!)
    from meshkit.render_judge import _camera_basis

    iso_panel = next(p for p in cam_data["panels"] if p["name"] == "Isometric 3D")
    ix0, iy0, ix1, iy1 = iso_panel["box"]
    iw, ih = ix1 - ix0, iy1 - iy0
    g_center = np.array([0.0, 0.0, 10.0], dtype=np.float64)
    g_scale = float(np.linalg.norm([60.0, 40.0, 20.0]))
    px_scale_iso = min(iw, ih) * 0.80 / g_scale
    _, iso_right, iso_up, _ = _camera_basis(iso_panel["eye"], iso_panel["target"])
    target_iso_3d = np.array([15.0, -8.0, 20.0], dtype=np.float64)
    rel_iso = target_iso_3d - g_center
    iso_px = int(round((ix0 + ix1) * 0.5 + float(rel_iso @ iso_right) * px_scale_iso))
    iso_py = int(round((iy0 + iy1) * 0.5 - float(rel_iso @ iso_up) * px_scale_iso))

    img_iso = cv2.imread(str(out_4v))
    assert img_iso is not None
    cv2.circle(img_iso, (iso_px, iso_py), 12, (0, 0, 255), thickness=4)
    marked_iso = tmp_path / "comparison_views_iso_marked.png"
    cv2.imwrite(str(marked_iso), img_iso)
    mk_iso = photo_markups(str(marked_iso), sheet_png=str(out_4v), base_image_path=str(out_4v))
    assert len(mk_iso["callouts"]) >= 1
    loc_iso = mk_iso["callouts"][0].get("location")
    assert loc_iso is not None and loc_iso["panel"] == "Isometric 3D"
    pt_iso = np.asarray(loc_iso["point"], dtype=np.float64)
    assert float(np.linalg.norm(pt_iso - target_iso_3d)) < 1.5

    # D) Off-center Bottom view unprojection in 6x3 sheet (verifies zero 180 deg axis flip!)
    bot_panel = next(p for p in cam_6x3["panels"] if p["name"] == "scan_bottom")
    bx0, by0, bx1, by1 = bot_panel["box"]
    bw, bh = bx1 - bx0, by1 - by0
    size_6x3 = 60.0 * 1.05
    px_scale_bot = min(bw, bh) * 0.80 / size_6x3
    _, bot_right, bot_up, _ = _camera_basis(bot_panel["eye"], bot_panel["target"])
    target_bot_3d = np.array([-14.0, 9.0, 0.0], dtype=np.float64)
    rel_bot = target_bot_3d - g_center
    bot_px = int(round((bx0 + bx1) * 0.5 + float(rel_bot @ bot_right) * px_scale_bot))
    bot_py = int(round((by0 + by1) * 0.5 - float(rel_bot @ bot_up) * px_scale_bot))

    img_bot = cv2.imread(str(out_6x3))
    assert img_bot is not None
    cv2.circle(img_bot, (bot_px, bot_py), 12, (0, 0, 255), thickness=4)
    marked_bot = tmp_path / "scan_vs_cad_bot_marked.png"
    cv2.imwrite(str(marked_bot), img_bot)
    mk_bot = photo_markups(str(marked_bot), sheet_png=str(out_6x3), base_image_path=str(out_6x3))
    assert len(mk_bot["callouts"]) >= 1
    loc_bot = mk_bot["callouts"][0].get("location")
    assert loc_bot is not None and loc_bot["panel"] == "scan_bottom"
    pt_bot = np.asarray(loc_bot["point"], dtype=np.float64)
    assert float(np.linalg.norm(pt_bot - target_bot_3d)) < 1.5

    # E) Raw un-canonicalized scan (rotated/shifted) omits raw scan from .camera.json meshes
    raw_shifted = box.copy()
    raw_shifted.apply_transform(_rotation_z(33.0))
    raw_shifted.apply_translation([45.0, -22.0, 12.0])
    raw_scan_stl = tmp_path / "raw_unaligned.stl"
    raw_shifted.export(str(raw_scan_stl))
    out_raw = tmp_path / "raw_6x3.png"
    render_scan_vs_cad(raw_scan_stl, cad_stl, out_raw)
    raw_cam = json.loads(sidecar_path(out_raw).read_text(encoding="utf-8"))
    assert "scan" not in raw_cam["meshes"]
    assert "cad" in raw_cam["meshes"]


def test_camera_sidecar_and_render_reject_symlinks(tmp_path: Path) -> None:
    """render_comparison_views, render_scan_vs_cad_6x3, and render_scan_vs_cad refuse symlinked outputs/sidecars."""
    from meshkit.sheet_camera import sidecar_path

    box = trimesh.creation.box(extents=[40.0, 30.0, 20.0])
    box.apply_translation([0.0, 0.0, 10.0])
    scan_stl = tmp_path / "scan.stl"
    cad_stl = tmp_path / "cad.stl"
    box.export(str(scan_stl))
    box.export(str(cad_stl))

    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")

    # Symlinked output PNG
    sym_png = tmp_path / "sym_out.png"
    sym_png.symlink_to(victim)
    with pytest.raises(ValueError, match="symlink"):
        render_comparison_views(str(scan_stl), str(cad_stl), str(sym_png))
    with pytest.raises(ValueError, match="symlink"):
        render_scan_vs_cad_6x3(box, box, sym_png, scan_path=scan_stl, cad_path=cad_stl)
    with pytest.raises(ValueError):
        render_scan_vs_cad(scan_stl, cad_stl, sym_png)

    # Symlinked camera sidecar path
    ok_png = tmp_path / "ok_out.png"
    sym_sidecar = sidecar_path(ok_png)
    sym_sidecar.symlink_to(victim)
    with pytest.raises(ValueError, match="symlink"):
        render_comparison_views(str(scan_stl), str(cad_stl), str(ok_png))
    with pytest.raises(ValueError, match="symlink"):
        render_scan_vs_cad_6x3(box, box, ok_png, scan_path=scan_stl, cad_path=cad_stl)
    assert victim.read_text(encoding="utf-8") == "keep"


# ---------------------------------------------------------------------------
# 3. Single-Sided / Hollow-Shell Grading Split
# ---------------------------------------------------------------------------


def test_compare_cad_to_scan_single_sided_hollow_shell_passes_without_hiding_defects(tmp_path: Path) -> None:
    """Watertight thin-wall CAD on an outer-only scan grades PASS on observed faces, yet catches outer defects."""
    scan_open = _make_outer_only_open_shell((60.0, 40.0, 24.0))
    cad_hollow = _make_hollow_box_mesh((60.0, 40.0, 24.0), wall=3.0)

    scan_path = tmp_path / "outer_only_scan.stl"
    cad_path = tmp_path / "hollow_cad.stl"
    scan_open.export(str(scan_path))
    cad_hollow.export(str(cad_path))

    res = compare_cad_to_scan(str(scan_path), str(cad_path), align_icp=False, sample_count=6000)
    assert res["single_sided_scan_detected"] is True
    assert res["unobserved_interior_fraction"] >= 0.25
    assert res["grade"] == "PASS"
    assert res["p95_mm"] <= 0.5
    assert res["observed_surface_fidelity"]["single_sided_scan_detected"] is True

    # Now add a genuine 6 mm protruding boss on the OBSERVED outer top surface -> must NOT false-PASS!
    boss = trimesh.creation.box(extents=[14.0, 14.0, 6.0])
    boss.apply_translation([0.0, 0.0, 24.0 + 3.0])
    bad_cad = trimesh.util.concatenate([cad_hollow, boss])
    bad_cad_path = tmp_path / "bad_hollow_cad.stl"
    bad_cad.export(str(bad_cad_path))

    bad_res = compare_cad_to_scan(str(scan_path), str(bad_cad_path), align_icp=False, sample_count=6000)
    assert bad_res["grade"] == "FAIL"
    assert bad_res["max_mm"] >= 5.0

    # Also verify a tall perpendicular vertical fin (faces orthogonal to top +Z scan) is STILL graded and caught!
    fin = trimesh.creation.box(extents=[2.0, 24.0, 10.0])
    fin.apply_translation([0.0, 0.0, 24.0 + 5.0])
    fin_cad = trimesh.util.concatenate([cad_hollow, fin])
    fin_cad_path = tmp_path / "fin_hollow_cad.stl"
    fin_cad.export(str(fin_cad_path))

    fin_res = compare_cad_to_scan(str(scan_path), str(fin_cad_path), align_icp=False, sample_count=6000)
    assert fin_res["grade"] == "FAIL"
    assert fin_res["max_mm"] >= 8.0


# ---------------------------------------------------------------------------
# 4. Normal-Gated Thin-Wall ICP
# ---------------------------------------------------------------------------


def test_normal_gated_icp_prevents_opposite_wall_snapping() -> None:
    """On a 2 mm thin double-sided sheet shifted by 1.4 mm, normal-gated ICP recovers exact -1.4 mm shift."""
    rng = np.random.default_rng(7)
    n_side = 600
    xy_top = rng.uniform(-25.0, 25.0, size=(n_side, 2))
    xy_bot = rng.uniform(-25.0, 25.0, size=(n_side, 2))

    dst_pts = np.vstack([
        np.column_stack([xy_top, np.full(n_side, 2.0)]),
        np.column_stack([xy_bot, np.full(n_side, 0.0)]),
    ])
    dst_normals = np.vstack([
        np.tile([0.0, 0.0, 1.0], (n_side, 1)),
        np.tile([0.0, 0.0, -1.0], (n_side, 1)),
    ])

    # Shift src by +1.4 mm along Z so src bottom (z=1.4) is closer to dst top (z=2.0) than dst bottom (z=0.0)!
    shift = np.array([0.0, 0.0, 1.4], dtype=np.float64)
    src_pts = dst_pts + shift
    src_normals = dst_normals.copy()

    tf, aligned = _trimmed_svd_icp(
        src_pts,
        dst_pts,
        src_normals=src_normals,
        dst_normals=dst_normals,
        normal_cos_min=0.65,
    )
    # Must recover the true -1.4 mm Z translation, NOT collapse walls onto the wrong side
    assert abs(float(tf[2, 3]) - (-1.4)) < 0.1
    assert float(np.median(np.abs(aligned[:, 2] - dst_pts[:, 2]))) < 0.1


# ---------------------------------------------------------------------------
# 5. RDP Polygon Cross-Sections & Wall Thickness / Slot Detection
# ---------------------------------------------------------------------------


def test_slice_cross_sections_rdp_polygons_wall_thickness_and_slots(tmp_path: Path) -> None:
    """slice_cross_sections emits bounded RDP polygons, wall thickness, and non-circular slot bounds."""
    hollow = _make_hollow_box_mesh((60.0, 40.0, 24.0), wall=3.5)
    # Subdivide heavily so raw slice contours have dozens of vertices
    hollow = hollow.subdivide().subdivide()
    stl_path = tmp_path / "hollow_tube.stl"
    hollow.export(str(stl_path))

    res = slice_cross_sections(
        str(stl_path),
        axis="z",
        positions_mm=[12.0],
        include_polygons=True,
        max_polygon_vertices=12,
    )
    assert res["slice_count"] == 1
    sl = res["slices"][0]
    assert sl["contour_count"] == 2

    outer = sl["contours"][0]
    inner = sl["contours"][1]
    assert outer["is_inner"] is False
    assert inner["is_inner"] is True
    assert "vertices_uv_mm" in outer and 4 <= len(outer["vertices_uv_mm"]) <= 12
    assert "vertices_uv_mm" in inner and 4 <= len(inner["vertices_uv_mm"]) <= 12
    # Wall thickness should accurately recover ~3.5 mm
    assert inner["wall_thickness_est_mm"] is not None
    assert abs(inner["wall_thickness_est_mm"] - 3.5) < 0.6
    assert outer["wall_thickness_est_mm"] is not None
    assert abs(outer["wall_thickness_est_mm"] - 3.5) < 0.6
    # Rectangular inner cavity is a non-circular slot
    assert inner["slot_bounds_uv_mm"] is not None
    assert len(sl["slots_uv_mm"]) == 1


# ---------------------------------------------------------------------------
# 6. raycast_surface_profile Tool & Registry
# ---------------------------------------------------------------------------


def test_raycast_surface_profile_registered_and_measures_steps(tmp_path: Path) -> None:
    """raycast_surface_profile is registered in MCP tools and measures stepped Z heights accurately."""
    assert "raycast_surface_profile" in TOOL_FUNCTIONS
    spec_names = {t["name"] for t in MCP_TOOLS_SPEC}
    assert "raycast_surface_profile" in spec_names

    # Two-step block: x in [-30, 0] height 10 mm; x in [0, 30] height 25 mm
    step_lo = trimesh.creation.box(extents=[30.0, 20.0, 10.0])
    step_lo.apply_translation([-15.0, 0.0, 5.0])
    step_hi = trimesh.creation.box(extents=[30.0, 20.0, 25.0])
    step_hi.apply_translation([15.0, 0.0, 12.5])
    stepped = trimesh.util.concatenate([step_lo, step_hi])
    stl_path = tmp_path / "stepped_block.stl"
    stepped.export(str(stl_path))

    prof = raycast_surface_profile(str(stl_path), axis="z", v_mm=0.0, num_samples=11)
    assert prof["axis"] == "z"
    assert prof["uv_axes"] == ["x", "y"]
    assert prof["hit_samples"] == 11
    assert prof["profile_min_mm"] == pytest.approx(0.0, abs=0.05)
    assert prof["profile_max_mm"] == pytest.approx(25.0, abs=0.05)

    lo_hits = [s["max_mm"] for s in prof["samples"] if s["u_mm"] < -2.0]
    hi_hits = [s["max_mm"] for s in prof["samples"] if s["u_mm"] > 2.0]
    assert lo_hits and all(abs(h - 10.0) < 0.1 for h in lo_hits)
    assert hi_hits and all(abs(h - 25.0) < 0.1 for h in hi_hits)


# ---------------------------------------------------------------------------
# 7. edit_zones Outside-Zone Preservation Metrics
# ---------------------------------------------------------------------------


def test_compare_cad_to_scan_edit_zones_measures_outside_preservation(tmp_path: Path) -> None:
    """Surgical localized edit inside edit_zones leaves outside_edit_zones_p99_mm near zero."""
    base = trimesh.creation.box(extents=[60.0, 40.0, 20.0])
    base.apply_translation([0.0, 0.0, 10.0])

    boss = trimesh.creation.box(extents=[10.0, 10.0, 6.0])
    boss.apply_translation([20.0, 0.0, 23.0])
    edited = trimesh.util.concatenate([base, boss])

    scan_path = tmp_path / "base_scan.stl"
    cad_path = tmp_path / "edited_cad.stl"
    base.export(str(scan_path))
    edited.export(str(cad_path))

    res = compare_cad_to_scan(
        str(scan_path),
        str(cad_path),
        align_icp=False,
        sample_count=6000,
        edit_zones=[{"min_xyz": [14.0, -7.0, 19.0], "max_xyz": [26.0, 7.0, 27.0]}],
    )
    assert res["max_mm"] >= 5.0
    assert res["outside_edit_zones_sample_count"] is not None
    assert res["outside_edit_zones_sample_count"] > 1000
    assert res["outside_edit_zones_p99_mm"] is not None
    assert res["outside_edit_zones_p99_mm"] < 0.25
    assert res["outside_edit_zones_max_mm"] is not None
    assert res["outside_edit_zones_max_mm"] < 0.5

    # Malformed edit_zones (booleans / strings) are ignored safely without crashing
    res_malformed = compare_cad_to_scan(
        str(scan_path),
        str(cad_path),
        align_icp=False,
        sample_count=2000,
        edit_zones=[
            {"min_xyz": [True, 0.0, 0.0], "max_xyz": [10.0, 10.0, 10.0]},
            {"min_xyz": ["bad", 0.0, 0.0], "max_xyz": [10.0, 10.0, 10.0]},
        ],
    )
    assert res_malformed["outside_edit_zones_sample_count"] is not None
    assert res_malformed["outside_edit_zones_max_mm"] >= 5.0


# ---------------------------------------------------------------------------
# 8. Canonical Photo-Label Transform & px_per_mm
# ---------------------------------------------------------------------------


def test_select_representative_scan_photos_canonical_transform_and_px_per_mm(tmp_path: Path) -> None:
    """Passing canonical_transform_4x4 maps turntable photo views to exact canonical face labels + px_per_mm."""
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()

    specs = [
        ("f0.png", 0.0, 20.0),    # Raw Front (-Y) -> +90 deg Z -> Right +X
        ("f1.png", 90.0, 20.0),   # Raw Right (+X) -> +90 deg Z -> Back +Y
        ("f2.png", 180.0, 20.0),  # Raw Back (+Y)  -> +90 deg Z -> Left -X
        ("f3.png", 270.0, 20.0),  # Raw Left (-X)  -> +90 deg Z -> Front -Y
        ("f4.png", 0.0, 75.0),    # High elevation -> Top +Z
    ]
    frames_meta = []
    for fname, az, el in specs:
        Image.new("RGB", (64, 48), (120, 130, 140)).save(frames_dir / fname)
        frames_meta.append({
            "filename": fname,
            "analysis": {
                "verdict": "ok",
                "quality_score": 90.0,
                "quality": {"sharpness_center": 100.0, "specular_clip_pct": 0.0},
                "pose": {
                    "pose_valid": True,
                    "azimuth_deg": az,
                    "elevation_deg": el,
                    "distance_mm": 250.0,
                    "K": [[2000.0, 0.0, 32.0], [0.0, 2000.0, 24.0], [0.0, 0.0, 1.0]],
                },
            },
        })

    session_data: Dict[str, Any] = {"frames": frames_meta}

    # Backward compatibility when canonical_transform_4x4 is None
    legacy = select_representative_scan_photos(tmp_path, session_data, max_photos=5)
    assert len(legacy) == 5
    assert all(item["canonical_aligned"] is False for item in legacy)

    # With +90 deg canonical Z rotation
    rot90 = _rotation_z(90.0).tolist()
    aligned = select_representative_scan_photos(
        tmp_path,
        session_data,
        max_photos=5,
        canonical_transform_4x4=rot90,
    )
    by_name = {item["filename"]: item for item in aligned}
    assert by_name["f0.png"]["canonical_face"] == "Right +X"
    assert by_name["f1.png"]["canonical_face"] == "Back +Y"
    assert by_name["f2.png"]["canonical_face"] == "Left -X"
    assert by_name["f3.png"]["canonical_face"] == "Front -Y"
    assert by_name["f4.png"]["canonical_face"] == "Top +Z"
    assert all(item["canonical_aligned"] is True for item in aligned)
    assert by_name["f0.png"]["px_per_mm"] == pytest.approx(8.0, abs=1e-3)
    assert "Right +X" in by_name["f0.png"]["label"]
    assert "8.0 px/mm" in by_name["f0.png"]["label"]
