# SPDX-License-Identifier: AGPL-3.0-or-later
"""Deterministic manifold3d ground-truth CAD fixture generators and feature manifests.

All fixtures are generated programmatically in millimeter units (Z >= 0 resting on the
build/mat plane) with guaranteed watertight, consistently wound manifold topology and exact
Euler genus so zero large binary STLs need to be committed to git.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

import manifold3d as m3d
import numpy as np
import trimesh


def _manifold_to_trimesh(solid: m3d.Manifold) -> trimesh.Trimesh:
    """Convert a `manifold3d.Manifold` solid into a clean, outward-wound `trimesh.Trimesh`."""
    raw = solid.to_mesh()
    verts = np.asarray(raw.vert_properties, dtype=np.float64)[:, :3]
    faces = np.asarray(raw.tri_verts, dtype=np.int64)
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    if mesh.is_watertight and float(mesh.volume) < 0.0:
        mesh.invert()
    return mesh


def _box(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> m3d.Manifold:
    """Axis-aligned box spanning [x0, x1] x [y0, y1] x [z0, z1] in millimeters."""
    return m3d.Manifold.cube([x1 - x0, y1 - y0, z1 - z0], center=False).translate([x0, y0, z0])


def _cyl_z(cx: float, cy: float, z0: float, z1: float, radius: float, segments: int = 96) -> m3d.Manifold:
    """Vertical Z-aligned cylinder from z0 to z1 centered at (cx, cy)."""
    return m3d.Manifold.cylinder(z1 - z0, radius, radius, segments, False).translate([cx, cy, z0])


def _chamfer_cutter_y(edge_x: float, edge_z: float, y0: float, y1: float, size: float, sign_x: float) -> m3d.Manifold:
    """Create a 45-degree triangular prism along Y to bevel an X/Z edge of size `size` mm."""
    # Cross-section in XZ plane extruded along Y, then rotated onto Y.
    # Build as a 45-degree rotated box centered on the corner so boolean cut is strictly exact.
    diag = size * float(np.sqrt(2.0))
    cutter = m3d.Manifold.cube([diag, y1 - y0, diag], center=True)
    cutter = cutter.rotate([0.0, 45.0, 0.0])
    # Position the rotated box so its diagonal face cuts `size` mm inward along both X and Z
    cx = edge_x + sign_x * (size * 0.5)
    cz = edge_z + (size * 0.5)
    # Shift by +0.5*diag along the outward 45-deg normal? Easier: cut by exact corner plane.
    # For a box centered at (edge_x + sign_x * s, edge_z + s) rotated 45 deg, the inner plane
    # passes through (edge_x - sign_x * size, edge_z) and (edge_x, edge_z - size) when
    # half-width along normal = diag/2 and center is at (edge_x, edge_z) shifted by 0!
    # Check: a square of side `diag` centered at (edge_x, edge_z) rotated 45 deg has vertices at
    # (edge_x ± size, edge_z) and (edge_x, edge_z ± size). That cuts the exact triangle of legs `size`!
    _ = (cx, cz)
    return cutter.translate([edge_x, 0.5 * (y0 + y1), edge_z])


def build_fixture_metrology_bracket() -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Calibrated mechanical bracket (80 x 50 x 28 mm, genus = 2).

    Features:
      - Stepped base (`80 x 50 x 12 mm`) + raised step (`30 x 50 x 28 mm`)
      - Sharp 90-degree corners + `2.0 mm` 45-degree top chamfer on the step edge
      - Cylindrical boss (`Ø16.0 x 12.0 mm` above the base deck)
      - Two precision through-holes (`Ø8.0 mm` through boss+base, `Ø12.0 mm` through step) -> genus = 2
      - One blind pocket (`14.0 x 10.0 x 6.0 mm`) on top of the step
    """
    base = _box(-40.0, 40.0, -25.0, 25.0, 0.0, 12.0)
    step = _box(-40.0, -10.0, -25.0, 25.0, 0.0, 28.0)
    boss = _cyl_z(18.0, 0.0, 11.5, 24.0, radius=8.0, segments=96)

    solid = base + step + boss

    # 2.0 mm 45-degree chamfer along the inner step top edge (x = -10, z = 28)
    chamfer_cut = _chamfer_cutter_y(edge_x=-10.0, edge_z=28.0, y0=-26.0, y1=26.0, size=2.0, sign_x=1.0)
    solid = solid - chamfer_cut

    # Precision through-holes (exact genus = 2)
    hole_8 = _cyl_z(18.0, 0.0, -1.0, 26.0, radius=4.0, segments=96)
    hole_12 = _cyl_z(-25.0, 8.0, -1.0, 30.0, radius=6.0, segments=96)
    solid = solid - hole_8 - hole_12

    # Blind pocket on the raised step top (depth 6.0 mm: Z in [22.0, 28.0])
    pocket = _box(-32.0, -18.0, -20.0, -10.0, 22.0, 30.0)
    solid = solid - pocket

    mesh = _manifold_to_trimesh(solid)
    manifest: Dict[str, Any] = {
        "name": "fixture_metrology_bracket",
        "description": "80x50x28 mm calibrated mechanical bracket with Ø8/Ø12 through-holes, boss, blind pocket, 2 mm 45-deg chamfer, and sharp 90-deg edges.",
        "units": "mm",
        "extents_mm": [80.0, 50.0, 28.0],
        "expected_genus": 2,
        "expected_components": 1,
        "through_holes": [
            {
                "id": "hole_8mm_boss",
                "center_xy_mm": [18.0, 0.0],
                "diameter_mm": 8.0,
                "slice_z_mm": 6.0,
                "z_range_mm": [0.0, 24.0],
            },
            {
                "id": "hole_12mm_step",
                "center_xy_mm": [-25.0, 8.0],
                "diameter_mm": 12.0,
                "slice_z_mm": 14.0,
                "z_range_mm": [0.0, 28.0],
            },
        ],
        "blind_pockets": [
            {"id": "step_pocket", "size_mm": [14.0, 10.0, 6.0], "center_xy_mm": [-25.0, -15.0], "z_floor_mm": 22.0}
        ],
        "bosses": [
            {"id": "deck_boss", "center_xy_mm": [18.0, 0.0], "outer_diameter_mm": 16.0, "top_z_mm": 24.0}
        ],
        "chamfers": [{"id": "step_inner_top", "size_mm": 2.0, "angle_deg": 45.0}],
        "sharp_edge_angle_deg": 60.0,
        "default_material": "matte",
    }
    return mesh, manifest


def build_fixture_thin_wall_shell() -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Thin-wall enclosure shell (90 x 60 x 32 mm, genus = 1, 1.6 mm walls + internal ribs)."""
    wall = 1.6
    outer = _box(-45.0, 45.0, -30.0, 30.0, 0.0, 32.0)
    cavity = _box(-45.0 + wall, 45.0 - wall, -30.0 + wall, 30.0 - wall, wall, 34.0)
    shell = outer - cavity

    # Two internal structural ribs (1.6 mm thick, 14.0 mm tall above the 1.6 mm floor)
    rib_l = _box(-15.8, -14.2, -30.0 + wall - 0.2, 30.0 - wall + 0.2, wall - 0.2, wall + 14.0)
    rib_r = _box(14.2, 15.8, -30.0 + wall - 0.2, 30.0 - wall + 0.2, wall - 0.2, wall + 14.0)
    shell = shell + rib_l + rib_r

    # Recessed perimeter snap-lip step along inner top edge (4.0 mm tall, 0.8 mm ledge)
    lip_outer = _box(-45.0 + wall - 0.2, 45.0 - wall + 0.2, -30.0 + wall - 0.2, 30.0 - wall + 0.2, 28.0, 32.0)
    lip_inner = _box(-45.0 + wall + 0.8, 45.0 - wall - 0.8, -30.0 + wall + 0.8, 30.0 - wall - 0.8, 27.5, 33.0)
    shell = shell + (lip_outer - lip_inner)

    # Central Ø10.0 mm cable pass-through hole in floor -> exact genus = 1
    floor_hole = _cyl_z(0.0, 0.0, -1.0, 4.0, radius=5.0, segments=96)
    shell = shell - floor_hole

    mesh = _manifold_to_trimesh(shell)
    manifest: Dict[str, Any] = {
        "name": "fixture_thin_wall_shell",
        "description": "90x60x32 mm thin-wall enclosure shell (1.6 mm walls, internal ribs, recessed snap-lip, Ø10 floor port, genus=1).",
        "units": "mm",
        "extents_mm": [90.0, 60.0, 32.0],
        "expected_genus": 1,
        "expected_components": 1,
        "wall_thickness_mm": wall,
        "through_holes": [
            {
                "id": "floor_port_10mm",
                "center_xy_mm": [0.0, 0.0],
                "diameter_mm": 10.0,
                "slice_z_mm": 0.8,
                "z_range_mm": [0.0, wall],
            }
        ],
        "sharp_edge_angle_deg": 60.0,
        "default_material": "matte",
    }
    return mesh, manifest


def build_fixture_hard_specular() -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Curved automotive taillight/housing proxy (110 x 52 x 34 mm, genus = 1) for glare/backlash stress."""
    # Elliptical dome lens body clipped to exact 110 x 52 x 34 mm envelope resting on Z=0
    sphere = m3d.Manifold.sphere(1.0, 96).scale([55.0, 26.0, 26.0]).translate([0.0, 0.0, 8.0])
    clip_box = _box(-55.0, 55.0, -26.0, 26.0, 0.0, 34.0)
    lens_dome = sphere ^ clip_box

    # Mounting flange base (exact 110 x 52 mm footprint, 8.0 mm thick) + rear mounting tab with Ø8 mm hole
    flange = _box(-55.0, 55.0, -26.0, 26.0, 0.0, 8.0)
    housing = lens_dome + flange

    # Clean Ø8.0 mm mounting through-hole near the +X flange end (z in [0, ~21]) -> exact genus = 1
    mount_hole = _cyl_z(38.0, 0.0, -1.0, 36.0, radius=4.0, segments=96)
    housing = housing - mount_hole

    mesh = _manifold_to_trimesh(housing)
    ext = [round(float(v), 3) for v in mesh.extents]
    manifest: Dict[str, Any] = {
        "name": "fixture_hard_specular",
        "description": "Curved automotive housing/taillight proxy (~110x52x34 mm, genus=1) for glossy glare and pose-backlash stress tests.",
        "units": "mm",
        "extents_mm": ext,
        "expected_genus": 1,
        "expected_components": 1,
        "through_holes": [
            {
                "id": "flange_mount_8mm",
                "center_xy_mm": [38.0, 0.0],
                "diameter_mm": 8.0,
                "slice_z_mm": 4.0,
                "z_range_mm": [0.0, 8.0],
            }
        ],
        "sharp_edge_angle_deg": 60.0,
        "default_material": "glossy_clearcoat",
        "stress_presets": [
            {"name": "clean_matte", "material": "matte", "pose_noise_deg": 0.0, "lidar_depth": False},
            {"name": "noisy_rig_lidar", "material": "matte", "pose_noise_deg": 0.3, "lidar_depth": True},
            {"name": "glossy_glare", "material": "glossy_clearcoat", "pose_noise_deg": 0.15, "lidar_depth": True},
        ],
    }
    return mesh, manifest


FIXTURE_BUILDERS: Dict[str, Callable[[], Tuple[trimesh.Trimesh, Dict[str, Any]]]] = {
    "fixture_metrology_bracket": build_fixture_metrology_bracket,
    "fixture_thin_wall_shell": build_fixture_thin_wall_shell,
    "fixture_hard_specular": build_fixture_hard_specular,
}


def build_fixture(name: str) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Build a named deterministic ground-truth fixture in memory."""
    key = str(name or "").strip()
    if key not in FIXTURE_BUILDERS:
        raise ValueError(f"Unknown fixture '{key}'. Available: {', '.join(sorted(FIXTURE_BUILDERS))}")
    return FIXTURE_BUILDERS[key]()


def export_fixture(name: str, out_dir: Path) -> Tuple[Path, Path, Dict[str, Any]]:
    """Export `<name>.stl` and `<name>.manifest.json` into `out_dir`."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    mesh, manifest = build_fixture(name)
    stl_path = out / f"{name}.stl"
    manifest_path = out / f"{name}.manifest.json"
    mesh.export(str(stl_path), file_type="stl")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return stl_path, manifest_path, manifest
