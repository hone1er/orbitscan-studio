# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an AI model needs to rebuild a scan as CAD: pictures, measured cross-sections, and what its last try got wrong.

Everything here uses one "build frame": millimetres, centred on X and Y, with the bottom of the part at Z = 0.
The direct CAD prompts ask for models in that frame, so every number and picture sent to the model is in it too.
Only renders of the mesh are produced. Camera photos are never used, because they show the user's home or workshop.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import trimesh
from PIL import Image, ImageDraw
from scipy.spatial import cKDTree

from backend.mcp_mesh_tools import (
    _fast_sample_surface,
    _load_trimesh,
    _project_and_draw_meshes,
    _surface_to_mesh_distances,
)

_BG = (15, 23, 42)
_PANEL = (19, 28, 46)
_LINE = (51, 65, 85)
_TEXT = (203, 213, 225)
_SCAN_RGB = (56, 189, 248)
_CAD_RGB = (251, 146, 60)
_MAX_FACES = 300_000

# Rows are screen right, screen up, and towards the viewer.
_VIEWS: Dict[str, Tuple[np.ndarray, str, str]] = {
    "front": (np.array([[1.0, 0, 0], [0, 0, 1.0], [0, -1.0, 0]]), "+X", "+Z"),
    "back": (np.array([[-1.0, 0, 0], [0, 0, 1.0], [0, 1.0, 0]]), "-X", "+Z"),
    "right": (np.array([[0, 1.0, 0], [0, 0, 1.0], [1.0, 0, 0]]), "+Y", "+Z"),
    "left": (np.array([[0, -1.0, 0], [0, 0, 1.0], [-1.0, 0, 0]]), "-Y", "+Z"),
    "top": (np.array([[1.0, 0, 0], [0, 1.0, 0], [0, 0, 1.0]]), "+X", "+Y"),
    "bottom": (np.array([[1.0, 0, 0], [0, -1.0, 0], [0, 0, -1.0]]), "+X", "-Y"),
}
_VIEW_TITLES = {
    "front": "Front (seen from -Y)",
    "back": "Back (seen from +Y)",
    "right": "Right (seen from +X)",
    "left": "Left (seen from -X)",
    "top": "Top (seen from +Z)",
    "bottom": "Bottom (seen from -Z)",
}


def build_frame_offset(mesh: trimesh.Trimesh) -> np.ndarray:
    """The point of the mesh that becomes (0, 0, 0) in the build frame."""
    lo, hi = np.asarray(mesh.bounds, dtype=np.float64)
    return np.array([(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]])


def load_in_build_frame(mesh_path: str | Path) -> trimesh.Trimesh:
    mesh = _load_trimesh(mesh_path).copy()
    mesh.apply_translation(-build_frame_offset(mesh))
    return mesh


def _nice_step(span: float) -> float:
    """A round grid spacing that gives about 4 to 10 lines across `span`."""
    raw = max(span, 1e-6) / 6.0
    base = 10.0 ** math.floor(math.log10(raw))
    return next((base * m for m in (1.0, 2.0, 5.0) if base * m >= raw), base * 10.0)


def _ticks(half_span: float, centre: float, step: float) -> List[float]:
    first = math.ceil((centre - half_span) / step)
    last = math.floor((centre + half_span) / step)
    return [i * step for i in range(first, last + 1)]


def _draw_grid(
    draw: ImageDraw.ImageDraw,
    box: Tuple[int, int, int, int],
    centre: Tuple[float, float],
    signs: Tuple[float, float],
    px_per_mm: float,
    step: float,
) -> None:
    """Millimetre grid with coordinates, so positions can be read off the picture."""
    x0, y0, x1, y1 = box
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    for value in _ticks((x1 - x0) / 2.0 / px_per_mm, centre[0], step):
        px = mx + signs[0] * (value - centre[0]) * px_per_mm
        if x0 <= px <= x1:
            draw.line([(px, y0), (px, y1)], fill=_LINE)
            draw.text((px + 2, y1 - 12), f"{value:g}", fill=_TEXT)
    for value in _ticks((y1 - y0) / 2.0 / px_per_mm, centre[1], step):
        py = my - signs[1] * (value - centre[1]) * px_per_mm
        if y0 <= py <= y1:
            draw.line([(x0, py), (x1, py)], fill=_LINE)
            draw.text((x0 + 2, py - 12), f"{value:g}", fill=_TEXT)


def _draw_view(
    img: Image.Image,
    mesh: trimesh.Trimesh,
    rgb: Tuple[int, int, int],
    view: str,
    title: str,
    box: Tuple[int, int, int, int],
    centre: np.ndarray,
    size: float,
) -> Image.Image:
    rot, right, up = _VIEWS[view]
    x0, y0, x1, y1 = box
    draw = ImageDraw.Draw(img)
    draw.rectangle(box, fill=_PANEL, outline=_LINE)
    draw.text((x0 + 8, y0 + 6), f"{title}   right = {right}, up = {up}", fill=_TEXT)
    inner = (x0 + 6, y0 + 24, x1 - 6, y1 - 6)
    px_per_mm = min(inner[2] - inner[0], inner[3] - inner[1]) * 0.80 / max(size, 1e-3)
    axes = [int(np.argmax(np.abs(rot[i]))) for i in (0, 1)]
    _draw_grid(
        draw,
        inner,
        (float(centre[axes[0]]), float(centre[axes[1]])),
        (float(rot[0][axes[0]]), float(rot[1][axes[1]])),
        px_per_mm,
        _nice_step(size),
    )
    canvas = np.array(img, dtype=np.uint8)
    _project_and_draw_meshes(
        draw, [(mesh, rgb)], rot, inner, centre, size, max_faces=_MAX_FACES, canvas_rgb=canvas
    )
    return Image.fromarray(canvas)


def render_reference_views(mesh_path: str | Path, out_png: Path) -> Path:
    """All six sides of the scan on a millimetre grid."""
    mesh = load_in_build_frame(mesh_path)
    centre = np.asarray(mesh.bounds, dtype=np.float64).mean(axis=0)
    size = float(np.max(mesh.extents)) * 1.05
    cell = 500
    img = Image.new("RGB", (cell * 3, cell * 2), _BG)
    for i, view in enumerate(("front", "right", "top", "back", "left", "bottom")):
        x, y = (i % 3) * cell, (i // 3) * cell
        img = _draw_view(img, mesh, _SCAN_RGB, view, _VIEW_TITLES[view],
                         (x + 3, y + 3, x + cell - 3, y + cell - 3), centre, size)
    img.save(out_png, format="PNG")
    return out_png


def render_scan_vs_cad(scan_path: str | Path, cad_path: str | Path, out_png: Path) -> Path:
    """The scan above and the CAD below, from the same sides and at the same scale.

    The CAD is drawn exactly where the script put it, so a part built backwards or on its side looks wrong.
    """
    scan = load_in_build_frame(scan_path)
    cad = _load_trimesh(cad_path)
    bounds = np.asarray(scan.bounds, dtype=np.float64)
    centre = bounds.mean(axis=0)
    size = float(max(np.max(scan.extents), np.max(cad.extents))) * 1.05
    cell = 440
    views = ("front", "right", "back", "top")
    img = Image.new("RGB", (cell * len(views), cell * 2), _BG)
    for row, (mesh, rgb, name) in enumerate(((scan, _SCAN_RGB, "SCAN"), (cad, _CAD_RGB, "YOUR CAD"))):
        for col, view in enumerate(views):
            x, y = col * cell, row * cell
            img = _draw_view(img, mesh, rgb, view, f"{name}: {view}",
                             (x + 3, y + 3, x + cell - 3, y + cell - 3), centre, size)
    img.save(out_png, format="PNG")
    return out_png


def _section_loops(mesh: trimesh.Trimesh, axis: int, position: float) -> List[np.ndarray]:
    origin, normal = np.zeros(3), np.zeros(3)
    origin[axis], normal[axis] = position, 1.0
    section = mesh.section(plane_origin=origin, plane_normal=normal)
    if section is None:
        return []
    uv = [i for i in range(3) if i != axis]
    loops = [np.asarray(p, dtype=np.float64)[:, uv] for p in section.discrete if len(p) >= 4]
    return sorted(loops, key=_loop_area, reverse=True)


def _loop_area(loop: np.ndarray) -> float:
    x, y = loop[:, 0], loop[:, 1]
    return float(abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2.0)


def _section_positions(mesh: trimesh.Trimesh, axis: int, count: int) -> List[float]:
    lo, hi = float(mesh.bounds[0][axis]), float(mesh.bounds[1][axis])
    return [round(lo + (hi - lo) * f, 4) + 0.0 for f in np.linspace(0.06, 0.94, count)]


def render_sections(mesh_path: str | Path, out_png: Path) -> Path:
    """Outlines cut through the scan along X, Y and Z: the only view that shows holes, pockets and wall thickness."""
    mesh = load_in_build_frame(mesh_path)
    centre = np.asarray(mesh.bounds, dtype=np.float64).mean(axis=0)
    size = float(np.max(mesh.extents)) * 1.05
    cell, cols = 360, 5
    img = Image.new("RGB", (cell * cols, cell * 3), _BG)
    draw = ImageDraw.Draw(img)
    names = "XYZ"
    for row, axis in enumerate((2, 1, 0)):
        uv = [i for i in range(3) if i != axis]
        for col, pos in enumerate(_section_positions(mesh, axis, cols)):
            x, y = col * cell, row * cell
            box = (x + 3, y + 3, x + cell - 3, y + cell - 3)
            draw.rectangle(box, fill=_PANEL, outline=_LINE)
            draw.text((x + 10, y + 8), f"Cut at {names[axis]} = {pos:.1f}   right = +{names[uv[0]]}, up = +{names[uv[1]]}",
                      fill=_TEXT)
            inner = (x + 8, y + 26, x + cell - 8, y + cell - 8)
            scale = min(inner[2] - inner[0], inner[3] - inner[1]) * 0.92 / size
            _draw_grid(draw, inner, (centre[uv[0]], centre[uv[1]]), (1.0, 1.0), scale, _nice_step(size))
            mx, my = (inner[0] + inner[2]) / 2.0, (inner[1] + inner[3]) / 2.0
            for loop in _section_loops(mesh, axis, pos):
                pts = [(mx + (u - centre[uv[0]]) * scale, my - (v - centre[uv[1]]) * scale) for u, v in loop]
                draw.line(pts + pts[:1], fill=_SCAN_RGB, width=2)
    img.save(out_png, format="PNG")
    return out_png


def describe_geometry(mesh_path: str | Path, circular_features: Optional[List[Dict[str, Any]]] = None) -> str:
    """The scan's measured shape as text, in the build frame."""
    raw = _load_trimesh(mesh_path)
    offset = build_frame_offset(raw)
    mesh = load_in_build_frame(mesh_path)
    ext = [float(v) for v in mesh.extents]
    names = "XYZ"
    lines = [
        "## Measured shape (millimetres)",
        "Build the model in this frame: centred on X and Y, bottom at Z = 0. "
        "The attached pictures and every number in this section use it.",
        f"- Size: X {ext[0]:.1f}, Y {ext[1]:.1f}, Z {ext[2]:.1f}",
        f"- Volume: {abs(float(mesh.volume)) / 1000.0:.1f} cm3" if mesh.is_watertight else "- Volume: unknown (open mesh)",
        "- Cuts through the part (outer outline first, then up to 4 more loops, which are holes or separate pieces):",
    ]
    for axis in (2, 1, 0):
        u, v = (i for i in range(3) if i != axis)
        for pos in _section_positions(mesh, axis, 6 if axis == int(np.argmax(ext)) else 4):
            loops = [lp for lp in _section_loops(mesh, axis, pos) if _loop_area(lp) >= 1.0][:5]
            parts = [
                f"{names[u]} {lp[:, 0].min():.1f}..{lp[:, 0].max():.1f}, "
                f"{names[v]} {lp[:, 1].min():.1f}..{lp[:, 1].max():.1f}, area {_loop_area(lp):.0f} mm2"
                for lp in loops
            ]
            lines.append(f"  - {names[axis]} = {pos:.1f}: " + (" | ".join(parts) if parts else "nothing"))
    if circular_features:
        lines.append("- Round holes and bosses found (vertical axis):")
        for feat in circular_features[:12]:
            cx, cy = feat["center_xy_mm"]
            z0, z1 = feat["z_range_mm"]
            lines.append(
                f"  - {feat['kind']}: diameter {feat['diameter_mm']}, centre X {cx - offset[0]:.1f} Y {cy - offset[1]:.1f}, "
                f"seen from Z {z0 - offset[2]:.1f} to {z1 - offset[2]:.1f}"
            )
    lines.append(
        "Model the shape in the pictures and measurements. The part name is only a label: "
        "never add or place a feature because the name suggests it."
    )
    return "\n".join(lines)


def _worst_regions(points: np.ndarray, distances: np.ndarray, bounds: np.ndarray, limit: int) -> List[str]:
    """Where the error is, as boxes a script author can act on."""
    lo, hi = bounds
    span = np.maximum(hi - lo, 1e-6)
    cells = np.clip(((points - lo) / span * 4).astype(int), 0, 3)
    found: List[Tuple[float, str]] = []
    for cell in np.unique(cells, axis=0):
        mask = np.all(cells == cell, axis=1)
        if int(mask.sum()) < 12:
            continue
        typical = float(np.median(distances[mask]))
        if typical < 1.0:
            continue
        a, b = lo + cell * span / 4, lo + (cell + 1) * span / 4
        where = ", ".join(f"{n} {a[i]:.0f}..{b[i]:.0f}" for i, n in enumerate("XYZ"))
        found.append((typical, f"  - {where}: about {typical:.1f} mm off"))
    found.sort(key=lambda item: item[0], reverse=True)
    return [text for _, text in found[:limit]]


def describe_mismatch(scan_path: str | Path, cad_path: str | Path, deviation: Dict[str, Any]) -> str:
    """Tell the model where its CAD differs from the scan, without moving the CAD to hide a placement mistake."""
    scan = load_in_build_frame(scan_path)
    cad = _load_trimesh(cad_path)
    rng = np.random.default_rng(7)
    scan_pts, scan_fi = _fast_sample_surface(scan, 6000, rng)
    cad_pts, cad_fi = _fast_sample_surface(cad, 6000, rng)
    to_cad = _surface_to_mesh_distances(scan_pts, cad_pts, cad_fi, cad.triangles, tree=cKDTree(cad_pts))
    to_scan = _surface_to_mesh_distances(cad_pts, scan_pts, scan_fi, scan.triangles, tree=cKDTree(scan_pts))

    def size(mesh: trimesh.Trimesh) -> str:
        lo, hi = mesh.bounds
        return ", ".join(f"{n} {lo[i]:.1f}..{hi[i]:.1f}" for i, n in enumerate("XYZ"))

    lines = [
        "Your script ran, but the result does not match the scan closely enough.",
        f"- 95% of the surface must be within 1.25 mm. Yours is at {deviation.get('p95_mm')} mm (worst {deviation.get('max_mm')} mm).",
        f"- Scan occupies: {size(scan)}",
        f"- Your CAD occupies: {size(cad)}",
    ]
    missing = _worst_regions(scan_pts, to_cad, np.asarray(scan.bounds), 8)
    extra = _worst_regions(cad_pts, to_scan, np.asarray(cad.bounds), 8)
    if missing:
        lines += ["- Scan surface your CAD is missing or has in the wrong place:", *missing]
    if extra:
        lines += ["- CAD surface that is not on the scan:", *extra]
    lines.append(
        "In the attached comparison the scan is the top row and your CAD the bottom row, from the same sides. "
        "Check first that the part faces the right way and is not upside down, then fix the largest errors."
    )
    return "\n".join(lines)
