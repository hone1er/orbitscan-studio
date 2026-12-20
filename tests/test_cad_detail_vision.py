# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and integration tests for canonical build frame, detail feature extraction, 6x3 renders, and per-face QA."""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Tuple

import numpy as np
import pytest
import trimesh
from PIL import Image

from backend import cad_detail_vision, cad_vision
from backend.mcp_mesh_tools import compare_cad_to_scan


def _make_milwaukee_like_housing(
    *,
    body_size: Tuple[float, float, float] = (61.0, 47.5, 46.0),
    pocket_size: Tuple[float, float, float] = (22.0, 18.0, 3.5),
    boss_size: Tuple[float, float, float] = (14.0, 4.0, 10.0),
    include_pocket: bool = True,
    include_boss: bool = True,
) -> trimesh.Trimesh:
    """Build a canonical housing (61 x 51.5 x 46 mm total with front boss) centered on XY with Z_min = 0."""
    bx, by, bz = body_size
    mesh = trimesh.creation.box((bx, by, bz))
    mesh.apply_translation((0.0, 0.0, bz / 2.0))

    if include_boss:
        sx, sy, sz = boss_size
        boss = trimesh.creation.box((sx, sy, sz))
        # Protrude forward from the -Y face so total Y span is by + sy = 51.5 mm
        boss.apply_translation((0.0, -by / 2.0 - sy / 2.0, bz * 0.5))
        mesh = trimesh.boolean.union([mesh, boss], engine="manifold")

    if include_pocket:
        px, py, pz = pocket_size
        # Slight overshoot above Z=bz to ensure a clean manifold Boolean cut of exact depth pz
        cutter = trimesh.creation.box((px, py, pz + 2.0))
        cutter.apply_translation((0.0, 0.0, bz - pz + (pz + 2.0) / 2.0))
        mesh = trimesh.boolean.difference([mesh, cutter], engine="manifold")

    return mesh


def _make_tapered_rectangular_frustum(
    bottom_xy: Tuple[float, float] = (60.0, 40.0),
    top_xy: Tuple[float, float] = (36.0, 16.0),
    height: float = 20.0,
) -> trimesh.Trimesh:
    """Watertight frustum with all 4 side walls sloped (|nz| > 0.3) so vertical-wall yaw returns None."""
    bx, by = bottom_xy[0] / 2.0, bottom_xy[1] / 2.0
    tx, ty = top_xy[0] / 2.0, top_xy[1] / 2.0
    verts = np.array([
        [-bx, -by, 0.0],
        [bx, -by, 0.0],
        [bx, by, 0.0],
        [-bx, by, 0.0],
        [-tx, -ty, height],
        [tx, -ty, height],
        [tx, ty, height],
        [-tx, ty, height],
    ], dtype=np.float64)
    faces = np.array([
        # Bottom (-Z)
        [0, 2, 1], [0, 3, 2],
        # Top (+Z)
        [4, 5, 6], [4, 6, 7],
        # Front (-Y)
        [0, 1, 5], [0, 5, 4],
        # Right (+X)
        [1, 2, 6], [1, 6, 5],
        # Back (+Y)
        [2, 3, 7], [2, 7, 6],
        # Left (-X)
        [3, 0, 4], [3, 4, 7],
    ], dtype=np.int64)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    mesh.fix_normals()
    return mesh


def _make_slanted_stepped_housing() -> trimesh.Trimesh:
    """Housing with a ~12° slanted top, stepped narrower upper tier, front pocket, and back boss."""
    # Base tier: 60 x 44 x 26 mm (front face at Y = -22, back face at Y = +22)
    base = trimesh.creation.box((60.0, 44.0, 26.0))
    base.apply_translation((0.0, 0.0, 13.0))

    # Narrower upper tier: 46 x 34 x 28 mm starting at Z = 26 (slight overlap for clean manifold union)
    upper = trimesh.creation.box((46.0, 34.0, 28.0))
    upper.apply_translation((0.0, 0.0, 25.0 + 14.0))
    mesh = trimesh.boolean.union([base, upper], engine="manifold")

    # Slice top at ~12° tilt around X (top normal has tilt_from_z_deg ≈ 12°)
    slope_cutter = trimesh.creation.box((120.0, 120.0, 40.0))
    slope_cutter.apply_translation((0.0, 0.0, 20.0))
    slope_cutter.apply_transform(trimesh.transformations.rotation_matrix(math.radians(12.0), [1.0, 0.0, 0.0]))
    slope_cutter.apply_translation((0.0, 0.0, 44.0))
    mesh = trimesh.boolean.difference([mesh, slope_cutter], engine="manifold")

    # Front pocket on -Y face (Y = -22): 16 mm wide x 10 mm tall x 3.0 mm deep (area = 160 mm2)
    pocket = trimesh.creation.box((16.0, 5.0, 10.0))
    pocket.apply_translation((0.0, -22.0 + 3.0 - 2.5, 12.0))
    mesh = trimesh.boolean.difference([mesh, pocket], engine="manifold")

    # Back boss on +Y face (Y = +22): 14 mm wide x 10 mm tall x 3.5 mm proud (area = 140 mm2)
    boss = trimesh.creation.box((14.0, 3.5, 10.0))
    boss.apply_translation((6.0, 22.0 + 3.5 / 2.0, 12.0))
    mesh = trimesh.boolean.union([mesh, boss], engine="manifold")

    return mesh


def _rotate_and_translate(mesh: trimesh.Trimesh, yaw_deg: float, offset: Tuple[float, float, float]) -> trimesh.Trimesh:
    out = mesh.copy()
    out.apply_transform(trimesh.transformations.rotation_matrix(math.radians(yaw_deg), [0.0, 0.0, 1.0]))
    out.apply_translation(offset)
    return out


# ---------------------------------------------------------------------------
# 1. Canonical Build Transform Tests
# ---------------------------------------------------------------------------

def test_canonical_build_transform_recovers_27deg_yaw_and_icp_passes(tmp_path: Path) -> None:
    canonical_src = _make_milwaukee_like_housing()
    # Rotate by +27° around Z and translate far from origin
    raw_scan = _rotate_and_translate(canonical_src, 27.0, (45.0, -30.0, 15.0))

    # Sanity-check the raw scan bbox is indeed strongly inflated by the 27° yaw
    assert raw_scan.extents[0] > 70.0
    assert raw_scan.extents[1] > 65.0

    tf, yaw_deg = cad_detail_vision.compute_canonical_build_transform(raw_scan)
    assert abs(yaw_deg) == pytest.approx(27.0, abs=1.0)
    assert np.allclose(tf, cad_vision.build_frame_transform(raw_scan))

    scan_path = tmp_path / "raw_scan_27deg.stl"
    cad_path = tmp_path / "canonical_cad.stl"
    raw_scan.export(scan_path)

    canonical_cad = cad_vision.load_in_build_frame(scan_path)
    canonical_cad.export(cad_path)

    # Canonical dimensions restored, XY centered at 0, Z_min == 0, longest XY axis along X
    assert canonical_cad.extents[0] == pytest.approx(61.0, abs=0.2)
    assert canonical_cad.extents[1] == pytest.approx(51.5, abs=0.2)
    assert canonical_cad.extents[2] == pytest.approx(46.0, abs=0.2)
    assert canonical_cad.extents[0] >= canonical_cad.extents[1]

    lo, hi = canonical_cad.bounds
    assert (lo[0] + hi[0]) / 2.0 == pytest.approx(0.0, abs=1e-4)
    assert (lo[1] + hi[1]) / 2.0 == pytest.approx(0.0, abs=1e-4)
    assert lo[2] == pytest.approx(0.0, abs=1e-4)

    # Raw 27° scan vs canonical CAD passes tightly under ICP
    dev = compare_cad_to_scan(str(scan_path), str(cad_path), align_icp=True)
    assert dev["grade"] == "PASS", dev
    assert dev["p95_mm"] < 0.35, dev


def test_canonical_build_transform_snaps_small_yaw_within_1_5_deg() -> None:
    box = trimesh.creation.box((60.0, 40.0, 20.0))
    slightly_rotated = _rotate_and_translate(box, 1.0, (12.0, -8.0, 5.0))

    tf, yaw_deg = cad_detail_vision.compute_canonical_build_transform(slightly_rotated)
    assert yaw_deg == 0.0
    assert np.allclose(tf[:3, :3], np.eye(3))


def test_canonical_build_transform_obb_fallback_without_vertical_walls() -> None:
    frustum = _make_tapered_rectangular_frustum()
    # Ensure no face qualifies as vertical wall (|nz| < 0.25)
    assert np.all(np.abs(frustum.face_normals[:, 2]) > 0.3)
    assert cad_detail_vision._wall_normal_yaw_deg(frustum) is None

    rotated = _rotate_and_translate(frustum, 23.0, (18.0, -14.0, 7.0))
    assert cad_detail_vision._wall_normal_yaw_deg(rotated) is None

    tf, yaw_deg = cad_detail_vision.compute_canonical_build_transform(rotated)
    assert abs(yaw_deg) == pytest.approx(23.0, abs=1.0)

    aligned = rotated.copy()
    aligned.apply_transform(tf)
    assert aligned.extents[0] == pytest.approx(60.0, abs=0.5)
    assert aligned.extents[1] == pytest.approx(40.0, abs=0.5)
    assert aligned.bounds[0][2] == pytest.approx(0.0, abs=1e-4)


def test_build_frame_offset_is_backwards_compatible() -> None:
    box = trimesh.creation.box((30.0, 20.0, 10.0))
    box.apply_translation((15.0, -5.0, 12.0))
    # Bounds: X [0, 30], Y [-15, 5], Z [7, 17] -> center XY (15, -5), Z_min 7
    off = cad_vision.build_frame_offset(box)
    assert np.allclose(off, np.array([15.0, -5.0, 7.0]))


# ---------------------------------------------------------------------------
# 2. Detail Feature Extraction Tests
# ---------------------------------------------------------------------------

def test_extract_detail_features_and_describe_geometry(tmp_path: Path) -> None:
    part = _make_slanted_stepped_housing()
    details = cad_detail_vision.extract_detail_features(part)

    # Slanted top plane detected with 5 < tilt_from_z_deg < 85 (≈ 12°)
    slanted = [
        p for p in details["dominant_planes"]
        if 5.0 < p["tilt_from_z_deg"] < 85.0
    ]
    assert slanted, f"Expected slanted plane in {details['dominant_planes']}"
    assert any(p["tilt_from_z_deg"] == pytest.approx(12.0, abs=1.5) for p in slanted)

    # Stepped Z-profile narrowing detected
    narrowing = [t for t in details["z_transitions"] if t["kind"] == "step_narrowing"]
    assert narrowing, f"Expected step_narrowing in {details['z_transitions']}"

    # Front pocket extracted with accurate bounds (X -8..8, Z 7..17, depth ≈ -3.0 mm)
    front_pockets = details["face_reliefs"]["front"]["pockets"]
    assert front_pockets, f"Expected front pocket in {details['face_reliefs']['front']}"
    pocket = next(
        (p for p in front_pockets if p["v0"] < 15.0 and p["v1"] > 10.0),
        None,
    )
    assert pocket is not None, front_pockets
    assert pocket["depth_mm"] < -0.8
    assert pocket["area_mm2"] >= 6.0
    assert pocket["u0"] == pytest.approx(-8.0, abs=1.5)
    assert pocket["u1"] == pytest.approx(8.0, abs=1.5)
    assert pocket["v0"] == pytest.approx(7.0, abs=1.5)
    assert pocket["v1"] == pytest.approx(17.0, abs=1.5)

    # Back boss extracted with accurate bounds (X -1..13, Z 7..17, depth ≈ +3.5 mm)
    back_bosses = details["face_reliefs"]["back"]["bosses"]
    assert back_bosses, f"Expected back boss in {details['face_reliefs']['back']}"
    boss = back_bosses[0]
    assert boss["depth_mm"] > 0.8
    assert boss["area_mm2"] >= 6.0
    assert boss["u0"] == pytest.approx(-1.0, abs=1.5)
    assert boss["u1"] == pytest.approx(13.0, abs=1.5)
    assert boss["v0"] == pytest.approx(7.0, abs=1.5)
    assert boss["v1"] == pytest.approx(17.0, abs=1.5)

    # format_detail_features & describe_geometry expose all three feature classes
    formatted = cad_detail_vision.format_detail_features(details)
    assert "Dominant planar faces" in formatted
    assert "Stepped Z-profile transitions" in formatted
    assert "pocket:" in formatted and "boss:" in formatted

    scan_path = tmp_path / "slanted_stepped.stl"
    part.export(scan_path)
    desc = cad_vision.describe_geometry(scan_path)
    assert "Dominant planar faces" in desc
    assert "Stepped Z-profile transitions" in desc
    assert "pocket:" in desc
    assert "boss:" in desc


# ---------------------------------------------------------------------------
# 3. 6-View x 3-Row Signed-Error Render Test
# ---------------------------------------------------------------------------

def test_render_scan_vs_cad_6x3_dimensions_and_signed_error_colors(tmp_path: Path) -> None:
    # Scan has both a recessed top pocket AND a protruding front boss.
    # Plain CAD box omits the boss (Blue: CAD missing) and fills in the pocket (Red: CAD excess).
    scan = _make_milwaukee_like_housing(
        body_size=(61.0, 47.5, 46.0),
        pocket_size=(24.0, 20.0, 3.5),
        boss_size=(18.0, 4.0, 14.0),
        include_pocket=True,
        include_boss=True,
    )
    plain_cad = _make_milwaukee_like_housing(
        body_size=(61.0, 47.5, 46.0),
        include_pocket=False,
        include_boss=False,
    )

    scan_path = tmp_path / "scan.stl"
    cad_path = tmp_path / "cad.stl"
    out_png = tmp_path / "compare_6x3.png"
    scan.export(scan_path)
    plain_cad.export(cad_path)

    result = cad_vision.render_scan_vs_cad(scan_path, cad_path, out_png)
    assert result == out_png and out_png.is_file()

    with Image.open(out_png) as img:
        assert img.size == (340 * 6, 340 * 3 + 48)
        assert img.size == (2040, 1068)
        arr = np.asarray(img, dtype=np.int16)

    # Row 2 (SIGNED ERROR) panel interiors (exclude header text and legend strip)
    row2 = arr[340 * 2 + 28 : 340 * 3 - 10, :, :]
    r, g, b = row2[:, :, 0], row2[:, :, 1], row2[:, :, 2]

    green_px = int(np.sum((g > r + 40) & (g > b + 20)))
    blue_px = int(np.sum((b > r + 40) & (b > g + 15)))
    red_px = int(np.sum((r > g + 40) & (r > b + 40)))

    assert green_px > 500, f"Expected green matching-wall pixels, got {green_px}"
    assert blue_px > 50, f"Expected blue missing-boss pixels, got {blue_px}"
    assert red_px > 50, f"Expected red filled-pocket excess pixels, got {red_px}"


# ---------------------------------------------------------------------------
# 4. Per-Face Deviation & 6x6x6 describe_mismatch Tests
# ---------------------------------------------------------------------------

def test_per_face_deviation_and_describe_mismatch(tmp_path: Path) -> None:
    # Plain CAD box centered on XY with Z in [0, 40]
    cad = trimesh.creation.box((60.0, 40.0, 40.0))
    cad.apply_translation((0.0, 0.0, 20.0))

    # Scan matches box except for a localized 1.5 mm pocket on front (-Y) and a 2.0 mm boss on top (+Z)
    scan = cad.copy()
    front_pocket = trimesh.creation.box((16.0, 3.0, 12.0))
    front_pocket.apply_translation((0.0, -20.0 + 1.5 - 1.5, 20.0))
    scan = trimesh.boolean.difference([scan, front_pocket], engine="manifold")

    top_boss = trimesh.creation.box((16.0, 14.0, 2.0))
    top_boss.apply_translation((0.0, 0.0, 40.0 + 1.0))
    scan = trimesh.boolean.union([scan, top_boss], engine="manifold")

    per_face = cad_detail_vision.compute_per_face_deviation(scan, cad, sample_count=12000)
    assert set(per_face.keys()) == {"front", "back", "left", "right", "top", "bottom"}

    # Front pocket -> CAD fills it in -> excess on front
    assert per_face["front"]["p95_mm"] >= 1.0
    assert per_face["front"]["worst_excess_boxes"], per_face["front"]

    # Top boss -> CAD omits it -> missing on top
    assert per_face["top"]["p95_mm"] >= 1.0
    assert per_face["top"]["worst_missing_boxes"], per_face["top"]

    # Unaffected faces stay near 0.0 mm
    for face in ("back", "left", "right", "bottom"):
        assert per_face[face]["p95_mm"] < 0.25, (face, per_face[face])

    # describe_mismatch includes the per-face deviation breakdown
    scan_path = tmp_path / "scan_pf.stl"
    cad_path = tmp_path / "cad_pf.stl"
    scan.export(scan_path)
    cad.export(cad_path)
    msg = cad_vision.describe_mismatch(scan_path, cad_path, {"p95_mm": 1.6, "max_mm": 2.0})
    assert "Per-face deviation breakdown (all 6 faces):" in msg
    assert "front (-Y):" in msg and "excess" in msg
    assert "top (+Z):" in msg and "missing" in msg

    # Verify sub-1 mm (0.6 mm) offset is caught by the 0.4 mm mismatch threshold
    base_box = trimesh.creation.box((40.0, 30.0, 20.0))
    base_box.apply_translation((0.0, 0.0, 10.0))
    shifted_cad = base_box.copy()
    shifted_cad.apply_translation((0.6, 0.0, 0.0))
    box_scan_path = tmp_path / "box_scan.stl"
    box_cad_path = tmp_path / "box_cad.stl"
    base_box.export(box_scan_path)
    shifted_cad.export(box_cad_path)

    sub_mm_msg = cad_vision.describe_mismatch(box_scan_path, box_cad_path, {"p95_mm": 0.6, "max_mm": 0.6})
    assert "about 0.6 mm off" in sub_mm_msg


# ---------------------------------------------------------------------------
# 5. Photo Sheet Resolution Bump Tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(("count", "expected_size"), [(8, (1920, 1440)), (4, (1280, 960))])
def test_render_scan_photo_sheet_resolution_bump(tmp_path: Path, count: int, expected_size: Tuple[int, int]) -> None:
    photo_path = tmp_path / "sample.jpg"
    Image.new("RGB", (64, 48), (120, 140, 160)).save(photo_path)
    selected = [{"path": photo_path, "label": f"#{i + 1} Front"} for i in range(count)]
    out_png = tmp_path / f"sheet_{count}.png"

    res = cad_vision.render_scan_photo_sheet(selected, out_png)
    assert res == out_png and out_png.is_file()
    with Image.open(out_png) as img:
        assert img.size == expected_size


def test_compare_cad_to_scan_returns_rigid_transform_for_rotated_part(tmp_path: Path) -> None:
    from backend.mcp_mesh_tools import compare_cad_to_scan

    body = trimesh.creation.box(extents=(64.0, 62.0, 56.0))
    body.apply_translation((0.0, 0.0, 28.0))
    boss = trimesh.creation.box(extents=(18.0, 14.0, 12.0))
    boss.apply_translation((16.0, -14.0, 60.0))
    notch_tab = trimesh.creation.box(extents=(10.0, 22.0, 16.0))
    notch_tab.apply_translation((-34.0, 10.0, 18.0))
    cad_mesh = trimesh.boolean.union([body, boss, notch_tab], engine="manifold")

    # Simulate a scan rotated by +25° yaw and translated off-origin relative to the canonical CAD
    angle = math.radians(25.0)
    c, s = math.cos(angle), math.sin(angle)
    expected_tf = np.array(
        [
            [c, -s, 0.0, 7.5],
            [s, c, 0.0, -4.2],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    scan_mesh = cad_mesh.copy()
    scan_mesh.apply_transform(expected_tf)

    cad_path = tmp_path / "cad.stl"
    scan_path = tmp_path / "scan.stl"
    cad_mesh.export(cad_path)
    scan_mesh.export(scan_path)

    res = compare_cad_to_scan(str(scan_path), str(cad_path))
    raw_tf = res.get("cad_to_scan_transform")
    assert isinstance(raw_tf, list) and len(raw_tf) == 4 and all(len(r) == 4 for r in raw_tf)
    tf = np.asarray(raw_tf, dtype=np.float64)
    rot = tf[:3, :3]
    assert np.allclose(rot.T @ rot, np.eye(3), atol=1e-3)
    assert np.isclose(np.linalg.det(rot), 1.0, atol=1e-3)
    assert np.allclose(tf[3, :], [0.0, 0.0, 0.0, 1.0], atol=1e-6)

    verts = np.asarray(cad_mesh.vertices, dtype=np.float64)
    actual_pts = (verts @ tf[:3, :3].T) + tf[:3, 3]
    expected_pts = (verts @ expected_tf[:3, :3].T) + expected_tf[:3, 3]
    max_err = float(np.max(np.linalg.norm(actual_pts - expected_pts, axis=1)))
    assert max_err < 1.5, f"Expected recovered transform max vertex err < 1.5 mm, got {max_err:.3f} mm"


# ---------------------------------------------------------------------------
# 6. Two-Tier Fine-Detail Relief, Relief Heatmap Sheet & 640px Reference Views
# ---------------------------------------------------------------------------

def _make_fine_detail_test_housing() -> trimesh.Trimesh:
    """Housing (60 x 44 x 30 mm) with structural pocket, shallow 0.45 mm emboss, narrow 0.60 mm slot, and 10 front ribs."""
    mesh = trimesh.creation.box((60.0, 44.0, 30.0))
    mesh.apply_translation((0.0, 0.0, 15.0))

    # Structural top (+Z) pocket: 14 x 10 x 2.5 mm (area 140 mm2, depth -2.5 mm) at X -22..-8, Y -5..5
    struct_pocket = trimesh.creation.box((14.0, 10.0, 4.5))
    struct_pocket.apply_translation((-15.0, 0.0, 30.0 - 2.5 + 2.25))
    mesh = trimesh.boolean.difference([mesh, struct_pocket], engine="manifold")

    # Shallow 0.45 mm embossed bar/text proxy on top (+Z): 8.0 x 1.4 x 0.45 mm (area ~11.2 mm2) at X 8..16, Y 8..9.4
    emboss_bar = trimesh.creation.box((8.0, 1.4, 0.45))
    emboss_bar.apply_translation((12.0, 8.7, 30.0 + 0.45 / 2.0))
    mesh = trimesh.boolean.union([mesh, emboss_bar], engine="manifold")

    # Narrow 0.60 mm recessed slot on top (+Z): 4.0 x 1.1 x 0.60 mm (area ~4.4 mm2 < 5.0 mm2) at X 10..14, Y -10..-8.9
    narrow_slot = trimesh.creation.box((4.0, 1.1, 2.6))
    narrow_slot.apply_translation((12.0, -9.45, 30.0 - 0.60 + 1.3))
    mesh = trimesh.boolean.difference([mesh, narrow_slot], engine="manifold")

    # 10 distinct shallow fine features on front (-Y, Y = -22) to verify the 8-per-face cap:
    # 5 embossed ribs (+0.45 mm) on upper row (Z = 20..24), 5 recessed slots (-0.50 mm) on lower row (Z = 6..10)
    xs = (-20.0, -10.0, 0.0, 10.0, 20.0)
    for i, cx in enumerate(xs):
        rib = trimesh.creation.box((2.4 + 0.3 * i, 0.45, 4.0))
        rib.apply_translation((cx, -22.0 - 0.45 / 2.0, 22.0))
        mesh = trimesh.boolean.union([mesh, rib], engine="manifold")

        slot = trimesh.creation.box((2.4 + 0.3 * i, 2.5, 4.0))
        slot.apply_translation((cx, -22.0 + 0.50 - 1.25, 8.0))
        mesh = trimesh.boolean.difference([mesh, slot], engine="manifold")

    return mesh


def test_fine_detail_tier_detects_shallow_emboss_and_narrow_slot_and_caps_at_8() -> None:
    part = _make_fine_detail_test_housing()
    details = cad_detail_vision.extract_detail_features(part)

    top_relief = details["face_reliefs"]["top"]
    # Structural pocket is in structural tier, while shallow emboss & narrow slot are NOT in structural tier
    assert len(top_relief["pockets"]) == 1
    assert top_relief["pockets"][0]["depth_mm"] < -1.5
    assert top_relief["bosses"] == []

    top_fine = top_relief["fine_details"]
    assert top_fine, f"Expected fine details on top face, got {top_relief}"

    # Shallow 0.45 mm embossed bar/text proxy caught as fine_emboss
    embosses = [f for f in top_fine if f["kind"] == "fine_emboss"]
    assert embosses, f"Expected fine_emboss in {top_fine}"
    bar = embosses[0]
    assert bar["depth_mm"] == pytest.approx(0.45, abs=0.12)
    assert bar["area_mm2"] >= 1.5
    assert bar["u0"] == pytest.approx(8.0, abs=1.5)
    assert bar["u1"] == pytest.approx(16.0, abs=1.5)
    assert bar["v0"] == pytest.approx(8.0, abs=1.5)
    assert bar["v1"] == pytest.approx(9.4, abs=1.5)

    # Narrow 0.60 mm recessed slot caught as fine_recess (missed by structural 0.8 mm / 5.0 mm2)
    recesses = [f for f in top_fine if f["kind"] == "fine_recess"]
    assert recesses, f"Expected fine_recess in {top_fine}"
    slot = next((r for r in recesses if r["u0"] > 5.0 and r["v1"] < -5.0), None)
    assert slot is not None, f"Expected narrow slot around X 10..14, Y -10..-8.9 in {recesses}"
    assert slot["depth_mm"] == pytest.approx(-0.60, abs=0.15)
    assert slot["area_mm2"] >= 1.5
    # Structural pocket at X -22..-8 must NOT be duplicated in fine_details
    assert not any(r["u1"] < -2.0 for r in recesses), f"Structural pocket leaked into fine_recess: {recesses}"

    # Front face has 10 fine features -> capped to top 8
    front_fine = details["face_reliefs"]["front"]["fine_details"]
    assert len(front_fine) == 8, f"Expected 8 capped fine features on front face, got {len(front_fine)}"
    assert all(f["kind"] in {"fine_recess", "fine_emboss"} for f in front_fine)

    # format_detail_features concisely exposes both structural and fine-detail tags
    formatted = cad_detail_vision.format_detail_features(details)
    assert "pocket:" in formatted
    assert "fine_emboss:" in formatted
    assert "fine_recess:" in formatted


def test_render_face_relief_sheet_outputs_valid_png_fast_and_shows_relief_colors(tmp_path: Path) -> None:
    part = _make_fine_detail_test_housing()
    stl_path = tmp_path / "fine_housing.stl"
    part.export(stl_path)

    out_png = tmp_path / "nested" / "face_relief_sheet.png"
    t0 = time.perf_counter()
    res = cad_detail_vision.render_face_relief_sheet(stl_path, out_png)
    elapsed = time.perf_counter() - t0

    assert res == out_png and out_png.is_file()
    assert out_png.stat().st_size > 10_000
    assert elapsed < 1.5, f"render_face_relief_sheet took {elapsed:.3f}s (target < 1.5s)"

    with Image.open(out_png) as img:
        assert img.format == "PNG"
        assert img.mode in ("RGB", "RGBA")
        assert img.size == (500 * 3, 500 * 2 + 56)
        arr = np.asarray(img.convert("RGB"), dtype=np.int16)

    # Inspect Top +Z panel (row 0, col 0) interior for blue recess, warm emboss, flush grey, and dark background
    top_panel = arr[30:490, 10:490, :]
    r, g, b = top_panel[:, :, 0], top_panel[:, :, 1], top_panel[:, :, 2]
    blue_px = int(np.sum((b > r + 25) & (b > 120)))
    warm_px = int(np.sum((r > b + 25) & (r > 150)))
    flush_px = int(np.sum((r > 190) & (g > 190) & (b > 190) & (np.abs(r - b) < 25)))
    assert blue_px > 200, f"Expected blue recess pixels in Top +Z panel, got {blue_px}"
    assert warm_px > 40, f"Expected warm orange/red emboss pixels in Top +Z panel, got {warm_px}"
    assert flush_px > 5_000, f"Expected neutral light grey flush pixels in Top +Z panel, got {flush_px}"

    # Direct Trimesh input works identically
    out_png_mesh = tmp_path / "face_relief_from_mesh.png"
    res2 = cad_detail_vision.render_face_relief_sheet(part, out_png_mesh)
    assert res2 == out_png_mesh and out_png_mesh.is_file()
    with Image.open(out_png_mesh) as img2:
        assert img2.size == (1500, 1056)


def test_render_reference_views_uses_640px_cells(tmp_path: Path) -> None:
    box = trimesh.creation.box((50.0, 30.0, 20.0))
    stl_path = tmp_path / "box.stl"
    box.export(stl_path)

    out_png = tmp_path / "ref_views.png"
    res = cad_vision.render_reference_views(stl_path, out_png)
    assert res == out_png and out_png.is_file()
    with Image.open(out_png) as img:
        assert img.size == (640 * 3, 640 * 2)
        assert img.size == (1920, 1280)
