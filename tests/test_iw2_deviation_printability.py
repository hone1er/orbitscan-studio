# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic unit tests for Track IW-2:
- Confidence-masked, exclude-box, false-floor, outer-skin, signed hotspot, and scale-aware `compare_cad_to_scan`
- 6-orientation stability-ranked `qa_printability`
- Confidence-masked, outer-skin, and hotspot-enriched `meshkit.align_compare.surface_deviation_audit`
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import manifold3d as m3d
import numpy as np
import pytest
import trimesh

from backend.mcp_mesh_tools import MCP_TOOLS_SPEC, compare_cad_to_scan, qa_printability
from meshkit.align_compare import surface_deviation_audit


def _manifold_to_trimesh(man: m3d.Manifold) -> trimesh.Trimesh:
    mm = man.to_mesh()
    mesh = trimesh.Trimesh(
        vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
        faces=np.asarray(mm.tri_verts, dtype=np.int64),
        process=True,
    )
    if mesh.is_watertight and float(mesh.volume) < 0.0:
        mesh.invert()
    return mesh


def _make_box(extents: tuple[float, float, float], z_min: float = 0.0) -> trimesh.Trimesh:
    ox, oy, oz = extents
    box = trimesh.creation.box(extents=[ox, oy, oz])
    box.apply_translation([0.0, 0.0, z_min + 0.5 * oz])
    return box


def _make_open_bottom_hollow_shell(
    outer: tuple[float, float, float] = (60.0, 40.0, 24.0),
    wall: float = 3.0,
) -> trimesh.Trimesh:
    """Watertight hollow shell with open bottom cavity (bottom rim width = `wall`, cavity from z=0..oz-wall)."""
    ox, oy, oz = outer
    outer_m = m3d.Manifold.cube([ox, oy, oz], center=False).translate([-0.5 * ox, -0.5 * oy, 0.0])
    ix, iy, iz = ox - 2.0 * wall, oy - 2.0 * wall, oz - wall
    cavity = m3d.Manifold.cube([ix, iy, iz + 2.0], center=False).translate([-0.5 * ix, -0.5 * iy, -2.0])
    return _manifold_to_trimesh(outer_m - cavity)


def _make_closed_hollow_box(
    outer: tuple[float, float, float] = (60.0, 40.0, 24.0),
    wall: float = 3.0,
) -> trimesh.Trimesh:
    """Watertight closed hollow box (outer shell + fully enclosed inner cavity)."""
    ox, oy, oz = outer
    outer_m = m3d.Manifold.cube([ox, oy, oz], center=False).translate([-0.5 * ox, -0.5 * oy, 0.0])
    ix, iy, iz = ox - 2.0 * wall, oy - 2.0 * wall, oz - 2.0 * wall
    cavity = m3d.Manifold.cube([ix, iy, iz], center=False).translate([-0.5 * ix, -0.5 * iy, wall])
    return _manifold_to_trimesh(outer_m - cavity)


# ---------------------------------------------------------------------------
# 1. compare_cad_to_scan: confidence_json_path & exclude_boxes + security guards
# ---------------------------------------------------------------------------


def test_compare_cad_to_scan_confidence_json_security_and_masking(tmp_path: Path) -> None:
    """Rejects symlinks and >16 MiB confidence JSON; cleanly masks untrusted boxes."""
    base_m = m3d.Manifold.cube([60.0, 40.0, 20.0], center=False).translate([-30.0, -20.0, 0.0])
    # Putty/fixture artifact protruding +8 mm on the +X end of the scan
    putty_m = m3d.Manifold.cube([8.0, 12.0, 12.0], center=False).translate([30.0, -6.0, 4.0])
    scan_mesh = _manifold_to_trimesh(base_m + putty_m)
    cad_mesh = _manifold_to_trimesh(base_m)

    scan_stl = tmp_path / "scan_putty.stl"
    cad_stl = tmp_path / "cad_clean.stl"
    scan_mesh.export(str(scan_stl))
    cad_mesh.export(str(cad_stl))

    # Unmasked comparison catches the 8 mm putty artifact as FAIL
    unmasked = compare_cad_to_scan(str(scan_stl), str(cad_stl), align_icp=False, sample_count=4000)
    assert unmasked["grade"] == "FAIL"
    assert unmasked["max_mm"] >= 7.0
    assert unmasked["confidence_excluded_points"] == 0
    assert unmasked["confidence_masked_points"] == 0

    # A) Symlinked confidence_json_path MUST be rejected before resolve/open
    real_conf = tmp_path / "scan_confidence.json"
    real_conf.write_text(
        json.dumps(
            {
                "ignore_boxes": [[29.0, -8.0, 2.0, 40.0, 8.0, 18.0]],
                "untrusted_zones": [
                    {"kind": "fixture_putty", "bbox": {"min_xyz": [29.0, -8.0, 2.0], "max_xyz": [40.0, 8.0, 18.0]}},
                    {"kind": "extra_format", "box": [29.0, -8.0, 2.0, 40.0, 8.0, 18.0]},
                ],
            }
        ),
        encoding="utf-8",
    )
    sym_conf = tmp_path / "sym_confidence.json"
    sym_conf.symlink_to(real_conf)
    with pytest.raises(ValueError, match="symlink"):
        compare_cad_to_scan(
            str(scan_stl), str(cad_stl), align_icp=False, sample_count=1000, confidence_json_path=str(sym_conf)
        )

    # B) Oversized (>16 MiB) confidence_json_path MUST be rejected
    big_conf = tmp_path / "huge_confidence.json"
    with big_conf.open("wb") as fh:
        fh.truncate(16 * 1024 * 1024 + 128)
    with pytest.raises(ValueError, match="16 MiB"):
        compare_cad_to_scan(
            str(scan_stl), str(cad_stl), align_icp=False, sample_count=1000, confidence_json_path=str(big_conf)
        )

    # C) Valid confidence_json_path masks out the putty artifact cleanly while preserving raw_unmasked_metrics
    masked = compare_cad_to_scan(
        str(scan_stl), str(cad_stl), align_icp=False, sample_count=4000, confidence_json_path=str(real_conf)
    )
    assert masked["grade"] == "PASS"
    assert masked["p95_mm"] < 0.25
    assert masked["confidence_excluded_points"] > 0
    assert masked["confidence_masked_points"] == masked["confidence_excluded_points"]
    assert masked["raw_unmasked_metrics"]["max_mm"] >= 7.0

    # D) Direct exclude_boxes (both list and dict formats) also masks cleanly
    for box_arg in (
        [[29.0, -8.0, 2.0, 40.0, 8.0, 18.0]],
        [{"min_xyz": [29.0, -8.0, 2.0], "max_xyz": [40.0, 8.0, 18.0]}],
    ):
        ex_res = compare_cad_to_scan(
            str(scan_stl), str(cad_stl), align_icp=False, sample_count=4000, exclude_boxes=box_arg
        )
        assert ex_res["grade"] == "PASS"
        assert ex_res["p95_mm"] < 0.25
        assert ex_res["confidence_excluded_points"] > 0


# ---------------------------------------------------------------------------
# 2. compare_cad_to_scan: automatic false-floor detection on watertight scan
# ---------------------------------------------------------------------------


def test_compare_cad_to_scan_automatic_false_floor_detection(tmp_path: Path) -> None:
    """Watertight capped solid scan vs open-bottom hollow CAD shell triggers false-floor masking without hiding outer defects."""
    scan_capped = _make_box((60.0, 40.0, 24.0), z_min=0.0)
    cad_hollow = _make_open_bottom_hollow_shell((60.0, 40.0, 24.0), wall=3.0)
    assert scan_capped.is_watertight
    assert cad_hollow.is_watertight

    scan_stl = tmp_path / "capped_scan.stl"
    cad_stl = tmp_path / "open_bottom_cad.stl"
    scan_capped.export(str(scan_stl))
    cad_hollow.export(str(cad_stl))

    res = compare_cad_to_scan(str(scan_stl), str(cad_stl), align_icp=False, sample_count=6000)
    assert res["false_floor_detected"] is True
    assert res["false_floor_excluded_points"] > 100
    assert res["raw_unmasked_metrics"]["p95_mm"] > 2.5
    assert res["raw_unmasked_metrics"]["max_mm"] > 8.0
    assert res["outer_skin_fidelity"]["outer_p95_mm"] < 0.35
    assert res["outer_skin_fidelity"]["outer_median_mm"] < 0.1
    assert res["outer_skin_fidelity"]["outer_within_1mm_pct"] >= 98.0
    assert res["grade"] == "PASS"
    assert res["p95_mm"] < 0.35

    # Genuine outer bump (+7 mm on top) MUST still FAIL even when false floor is detected
    outer_m = m3d.Manifold.cube([60.0, 40.0, 24.0], center=False).translate([-30.0, -20.0, 0.0])
    cavity = m3d.Manifold.cube([54.0, 34.0, 23.0], center=False).translate([-27.0, -17.0, -2.0])
    bump = m3d.Manifold.cube([14.0, 14.0, 7.0], center=False).translate([-7.0, -7.0, 24.0])
    bad_cad = _manifold_to_trimesh((outer_m - cavity) + bump)
    bad_cad_stl = tmp_path / "bad_open_bottom_cad.stl"
    bad_cad.export(str(bad_cad_stl))

    bad_res = compare_cad_to_scan(str(scan_stl), str(bad_cad_stl), align_icp=False, sample_count=6000)
    assert bad_res["grade"] == "FAIL"
    assert bad_res["max_mm"] >= 6.0


# ---------------------------------------------------------------------------
# 3. compare_cad_to_scan: outer_skin_only, signed regions/hotspots, scale-aware
# ---------------------------------------------------------------------------


def test_compare_cad_to_scan_outer_skin_only_on_closed_hollow_cad(tmp_path: Path) -> None:
    """`outer_skin_only=True` filters interior cavity walls on a watertight solid scan vs closed hollow CAD."""
    scan_solid = _make_box((60.0, 40.0, 24.0), z_min=0.0)
    cad_hollow_closed = _make_closed_hollow_box((60.0, 40.0, 24.0), wall=3.0)

    scan_stl = tmp_path / "solid_scan.stl"
    cad_stl = tmp_path / "closed_hollow_cad.stl"
    scan_solid.export(str(scan_stl))
    cad_hollow_closed.export(str(cad_stl))

    default_res = compare_cad_to_scan(str(scan_stl), str(cad_stl), align_icp=False, sample_count=6000)
    assert default_res["false_floor_detected"] is False
    assert default_res["grade"] == "FAIL"
    assert default_res["p95_mm"] >= 2.5

    outer_res = compare_cad_to_scan(
        str(scan_stl), str(cad_stl), align_icp=False, sample_count=6000, outer_skin_only=True
    )
    assert outer_res["outer_skin_only"] is True
    assert outer_res["grade"] == "PASS"
    assert outer_res["p95_mm"] < 0.35
    assert outer_res["raw_unmasked_metrics"]["p95_mm"] >= 2.5


def test_compare_cad_to_scan_signed_regions_hotspots_and_scale_aware_grading(tmp_path: Path) -> None:
    """Verifies signed per-region summary, top-<=5 proud/recessed hotspots, scale-aware tol_scale, and MCP spec."""
    # Scan: 40 x 40 x 40 mm; CAD: 44 x 36 x 40 mm (+2 mm proud on left/right ±X, -2 mm recessed on front/back ±Y)
    scan_box = _make_box((40.0, 40.0, 40.0), z_min=0.0)
    cad_box = _make_box((44.0, 36.0, 40.0), z_min=0.0)
    scan_stl = tmp_path / "cube_scan.stl"
    cad_stl = tmp_path / "cube_cad.stl"
    scan_box.export(str(scan_stl))
    cad_box.export(str(cad_stl))

    res = compare_cad_to_scan(str(scan_stl), str(cad_stl), align_icp=False, sample_count=6000)
    reg = res["region_signed_summary"]
    assert set(reg.keys()) == {"top", "bottom", "front", "back", "left", "right"}
    assert reg["right"]["signed_median_mm"] == pytest.approx(2.0, abs=0.25)
    assert reg["right"]["direction"] == "proud"
    assert reg["left"]["signed_median_mm"] == pytest.approx(2.0, abs=0.25)
    assert reg["left"]["direction"] == "proud"
    assert reg["front"]["signed_median_mm"] == pytest.approx(-2.0, abs=0.25)
    assert reg["front"]["direction"] == "recessed"
    assert reg["back"]["signed_median_mm"] == pytest.approx(-2.0, abs=0.25)
    assert reg["back"]["direction"] == "recessed"
    assert abs(reg["top"]["signed_median_mm"]) < 0.25
    assert abs(reg["bottom"]["signed_median_mm"]) < 0.25

    hotspots = res["hotspots"]
    assert 1 <= len(hotspots) <= 5
    for hs in hotspots:
        assert len(hs["center_xyz_mm"]) == 3
        assert hs["direction"] in ("proud", "recessed")
        assert hs["region"] in ("top", "bottom", "front", "back", "left", "right")
        assert hs["sample_count"] > 0
        assert hs["abs_mm"] == pytest.approx(abs(hs["signed_mm"]), abs=1e-3)
    dirs = {hs["direction"] for hs in hotspots}
    assert "proud" in dirs and "recessed" in dirs

    # Small part (diag ~= 69.28 <= 200 mm): tol_scale stays 1.0 identically
    expected_diag = math.sqrt(40.0**2 + 40.0**2 + 40.0**2)
    assert res["part_diag_mm"] == pytest.approx(expected_diag, abs=0.1)
    assert res["effective_tol_scale"] == pytest.approx(1.0, abs=1e-4)
    assert res["normalized_p95_pct"] == pytest.approx(round(res["p95_mm"] / expected_diag * 100.0, 3), abs=0.01)

    # Large part (220 x 160 x 120 mm, diag ~= 297.32 mm -> tol_scale ~= 1.4866)
    # Uniform 0.65 mm X expansion: p95 = 0.65 mm -> PASS because 0.65 <= 0.50 * 1.4866 (= 0.743 mm)
    big_scan = _make_box((220.0, 160.0, 120.0), z_min=0.0)
    big_cad = _make_box((221.3, 160.0, 120.0), z_min=0.0)
    big_scan_stl = tmp_path / "big_scan.stl"
    big_cad_stl = tmp_path / "big_cad.stl"
    big_scan.export(str(big_scan_stl))
    big_cad.export(str(big_cad_stl))

    big_res = compare_cad_to_scan(str(big_scan_stl), str(big_cad_stl), align_icp=False, sample_count=6000)
    big_diag = math.sqrt(220.0**2 + 160.0**2 + 120.0**2)
    assert big_res["part_diag_mm"] == pytest.approx(big_diag, abs=0.2)
    assert big_res["effective_tol_scale"] == pytest.approx(big_diag / 200.0, abs=0.01)
    assert big_res["grade"] == "PASS"

    # Huge part (400 x 300 x 200 mm, diag ~= 538.5 mm): tol_scale capped at 2.0
    huge_scan = _make_box((400.0, 300.0, 200.0), z_min=0.0)
    huge_stl = tmp_path / "huge.stl"
    huge_scan.export(str(huge_stl))
    huge_res = compare_cad_to_scan(str(huge_stl), str(huge_stl), align_icp=False, sample_count=2000)
    assert huge_res["effective_tol_scale"] == pytest.approx(2.0, abs=1e-4)

    # Verify MCP_TOOLS_SPEC exposes new compare_cad_to_scan properties
    spec = next(t for t in MCP_TOOLS_SPEC if t["name"] == "compare_cad_to_scan")
    props = spec["inputSchema"]["properties"]
    assert "confidence_json_path" in props
    assert "exclude_boxes" in props
    assert "outer_skin_only" in props


# ---------------------------------------------------------------------------
# 4. qa_printability: 6-orientation stability ranking rejects knife-edge pose
# ---------------------------------------------------------------------------


def test_qa_printability_rejects_unstable_knife_edge_for_stable_flat_orientation(tmp_path: Path) -> None:
    """Thin wide cover with recessed bottom lip: side edges have 0% overhang but stability_ratio >> 5.0; flat pose wins."""
    # Wide thin plate 100 x 80 x 4 mm with a stepped overhang flange on BOTH +Z and -Z faces:
    # Actually make a thin T-rib plate (100 x 80 x 4 mm plate + 100 x 16 x 6 mm rib on +Z + small 100 x 8 x 4 mm lip on -Z)
    # Standing on its thin X or Y side edge gives height=80..100 mm over a 4 mm bed width (ratio 20..25 -> UNSTABLE!)
    # while lying flat on -Z or +Z gives height=10 mm over an 80 mm bed width (ratio 0.125 -> STABLE!).
    plate = m3d.Manifold.cube([100.0, 80.0, 4.0], center=False).translate([-50.0, -40.0, 4.0])
    # Pedestal on bottom (-Z) so upright_+Z has overhang under the wide plate, AND flange on top (+Z)
    pedestal = m3d.Manifold.cube([100.0, 26.0, 4.0], center=False).translate([-50.0, -13.0, 0.0])
    top_cap = m3d.Manifold.cube([100.0, 30.0, 3.0], center=False).translate([-50.0, -15.0, 8.0])
    mesh = _manifold_to_trimesh(plate + pedestal + top_cap)
    stl_path = tmp_path / "thin_plate_overhang.stl"
    mesh.export(str(stl_path))

    qa = qa_printability(str(stl_path), printer_id="bambu_h2d_h2c")
    assert qa["watertight"] is True
    assert qa["printable"] is True

    cands = qa["orientation_candidates"]
    assert len(cands) == 6
    assert {c["orientation"] for c in cands} == {
        "upright_+Z",
        "flipped_-Z",
        "side_+X",
        "side_-X",
        "side_+Y",
        "side_-Y",
    }

    by_name = {c["orientation"]: c for c in cands}
    # Standing on the narrow side_+X / side_-X / side_+Y / side_-Y edges has ratio > 5.0 (unstable)
    assert by_name["side_+Y"]["stable"] is False
    assert by_name["side_+Y"]["stability_ratio"] > 5.0
    assert by_name["side_-Y"]["stable"] is False
    assert by_name["side_-Y"]["stability_ratio"] > 5.0
    # Side_+X / side_-X have 0% overhang (extruded along X!) yet height=100 / width<=11 => stability_ratio > 9 -> UNSTABLE!
    assert by_name["side_+X"]["overhang_gt45_pct"] == 0.0
    assert by_name["side_+X"]["stable"] is False
    assert by_name["side_+X"]["stability_ratio"] > 5.0

    # Recommended orientation MUST be a stable flat pose (upright_+Z or flipped_-Z), NOT the unstable 0%-overhang side_+X!
    assert qa["recommended_orientation"] in ("upright_+Z", "flipped_-Z")
    assert qa["recommended_orientation_stability_ratio"] <= 5.0
    assert qa["recommended_orientation_bed_contact_mm2"] >= 2000.0
    assert cands[0]["orientation"] == qa["recommended_orientation"]
    assert cands[0]["rank"] == 1
    assert cands[0]["stable"] is True


# ---------------------------------------------------------------------------
# 5. meshkit.align_compare.surface_deviation_audit
# ---------------------------------------------------------------------------


def test_surface_deviation_audit_confidence_outer_skin_and_hotspots(tmp_path: Path) -> None:
    """surface_deviation_audit supports confidence_json (with symlink/size guards), outer_skin_only, hotspots & diag."""
    base_m = m3d.Manifold.cube([60.0, 40.0, 24.0], center=False).translate([-30.0, -20.0, 0.0])
    putty_m = m3d.Manifold.cube([8.0, 12.0, 12.0], center=False).translate([30.0, -6.0, 4.0])
    scan_with_putty = _manifold_to_trimesh(base_m + putty_m)
    cad_clean = _manifold_to_trimesh(base_m)

    conf_path = tmp_path / "scan_confidence.json"
    conf_path.write_text(
        json.dumps({"untrusted_zones": [{"bounds_mm": [29.0, -8.0, 2.0, 40.0, 8.0, 18.0]}]}),
        encoding="utf-8",
    )

    # Reject symlinked confidence_json
    sym_conf = tmp_path / "sym_conf.json"
    sym_conf.symlink_to(conf_path)
    with pytest.raises(ValueError, match="symlink"):
        surface_deviation_audit(cad_clean, scan_with_putty, samples=2000, confidence_json=sym_conf)

    # Reject >16 MiB confidence_json
    big_conf = tmp_path / "big_conf.json"
    with big_conf.open("wb") as fh:
        fh.truncate(16 * 1024 * 1024 + 64)
    with pytest.raises(ValueError, match="16 MiB"):
        surface_deviation_audit(cad_clean, scan_with_putty, samples=2000, confidence_json=big_conf)

    # Unmasked audit sees putty bump as a recessed hotspot on right (+X) face
    raw_audit = surface_deviation_audit(cad_clean, scan_with_putty, samples=4000, include_hotspots=True)
    assert raw_audit["confidence_excluded_count"] == 0
    assert raw_audit["b_to_a"]["max"] >= 7.0
    assert raw_audit["bbox_diag_mm"] > 70.0
    assert raw_audit["normalized_p95_pct"] >= 0.0
    assert len(raw_audit["signed_hotspots"]) >= 1
    assert raw_audit["signed_hotspots"][0]["direction"] == "recessed"
    assert raw_audit["signed_hotspots"][0]["abs_mm"] >= 4.0

    # Confidence-masked audit excludes putty cleanly
    masked_audit = surface_deviation_audit(
        cad_clean, scan_with_putty, samples=4000, confidence_json=conf_path, include_hotspots=True
    )
    assert masked_audit["confidence_excluded_count"] > 0
    assert masked_audit["b_to_a"]["p95"] < 0.25
    assert masked_audit["a_to_b"]["p95"] < 0.25

    # include_hotspots=False suppresses hotspot list
    no_hs = surface_deviation_audit(cad_clean, scan_with_putty, samples=2000, include_hotspots=False)
    assert no_hs["signed_hotspots"] == []

    # outer_skin_only=True on open-bottom hollow CAD (mesh_a) vs watertight capped scan (mesh_b)
    scan_capped = _make_box((60.0, 40.0, 24.0), z_min=0.0)
    cad_hollow = _make_open_bottom_hollow_shell((60.0, 40.0, 24.0), wall=3.0)

    outer_audit = surface_deviation_audit(cad_hollow, scan_capped, samples=6000, outer_skin_only=True)
    assert outer_audit["outer_skin_only"] is True
    assert outer_audit["false_floor_detected"] is True
    assert outer_audit["false_floor_excluded_count"] > 100
    assert outer_audit["outer_skin_excluded_a_count"] > 100
    assert outer_audit["a_to_b"]["p95"] < 0.35
    assert outer_audit["b_to_a"]["p95"] < 0.35
    expected_diag = math.sqrt(60.0**2 + 40.0**2 + 24.0**2)
    assert outer_audit["bbox_diag_mm"] == pytest.approx(expected_diag, abs=0.2)
    assert outer_audit["normalized_p95_pct"] < 1.0
