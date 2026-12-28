# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an AI model needs to rebuild a scan as CAD: pictures, measured cross-sections, and what its last try got wrong.

Everything here uses one "build frame": millimetres, centred on X and Y, with the bottom of the part at Z = 0.
The direct CAD prompts ask for models in that frame, so every number and picture sent to the model is in it too.
By default only renders of the mesh are produced. Camera photos are opt-in, because they can show the user's home or
workshop. When the user turns them on, 4 to 16 photos from different sides and heights go into one contact sheet.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh
from PIL import Image, ImageDraw, ImageFont
from scipy.spatial import cKDTree

from backend.cad_detail_vision import (
    compute_canonical_build_transform,
    compute_per_face_deviation,
    extract_detail_features,
    format_detail_features,
    format_per_face_deviation,
    render_scan_vs_cad_6x3,
)
from backend.mcp_mesh_tools import (
    _fast_sample_surface,
    _load_trimesh,
    _project_and_draw_meshes,
    _surface_to_mesh_distances,
)
from backend.security import ensure_within_dir
from backend.vision_pipeline import load_image_rgb_and_exif

_BG = (15, 23, 42)
_PANEL = (19, 28, 46)
_LINE = (51, 65, 85)
_TEXT = (203, 213, 225)
_SCAN_RGB = (56, 189, 248)
_CAD_RGB = (251, 146, 60)
_MAX_FACES = 300_000

MIN_SCAN_PHOTOS = 4
MAX_SCAN_PHOTOS = 16
_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff"})
_SIDES_4 = ("Front", "Right", "Back", "Left")
_SIDES_8 = ("Front", "Front-Right", "Right", "Back-Right", "Back", "Back-Left", "Left", "Front-Left")
_BANDS = ("Low", "Mid", "High")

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
    """The point of the mesh that becomes (0, 0, 0) in the build frame (translation-only, backwards-compatible)."""
    lo, hi = np.asarray(mesh.bounds, dtype=np.float64)
    return np.array([(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, lo[2]])


def build_frame_transform(mesh: trimesh.Trimesh) -> np.ndarray:
    """Canonical 4x4 build-frame transform (yaw-aligned walls, longest XY axis along X, XY centred, Z_min = 0)."""
    tf, _ = compute_canonical_build_transform(mesh)
    return tf


def load_in_build_frame(mesh_path: str | Path) -> trimesh.Trimesh:
    mesh = _load_trimesh(mesh_path).copy()
    mesh.apply_transform(build_frame_transform(mesh))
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


def _ensure_safe_output_png(out_png: Path) -> Path:
    """Refuse to write rendered sheets through a symlinked output file or parent directory."""
    p = Path(out_png)
    if p.is_symlink() or p.parent.is_symlink():
        raise ValueError("Refusing to write render output through a symlink")
    return p


def render_reference_views(mesh_path: str | Path, out_png: Path) -> Path:
    """All six sides of the scan on a millimetre grid."""
    safe_out = _ensure_safe_output_png(out_png)
    mesh = load_in_build_frame(mesh_path)
    centre = np.asarray(mesh.bounds, dtype=np.float64).mean(axis=0)
    size = float(np.max(mesh.extents)) * 1.05
    cell = 640
    img = Image.new("RGB", (cell * 3, cell * 2), _BG)
    for i, view in enumerate(("front", "right", "top", "back", "left", "bottom")):
        x, y = (i % 3) * cell, (i // 3) * cell
        img = _draw_view(img, mesh, _SCAN_RGB, view, _VIEW_TITLES[view],
                         (x + 3, y + 3, x + cell - 3, y + cell - 3), centre, size)
    img.save(safe_out, format="PNG")
    return safe_out


def render_scan_vs_cad(
    scan_path: str | Path,
    cad_path: str | Path,
    out_png: Path,
    *,
    write_camera_sidecar: bool = True,
) -> Path:
    """All 6 views (front, right, back, left, top, bottom) x 3 rows: SCAN, YOUR CAD, and SIGNED ERROR heatmap.

    The CAD is drawn exactly where the script put it, so a part built backwards or on its side looks wrong.
    """
    safe_out = _ensure_safe_output_png(out_png)
    raw_scan = _load_trimesh(scan_path)
    tf, _ = compute_canonical_build_transform(raw_scan)
    scan = raw_scan.copy()
    scan.apply_transform(tf)
    cad = _load_trimesh(cad_path)

    scan_p = Path(scan_path).expanduser()
    cad_p = Path(cad_path).expanduser()
    scan_in_build_frame = bool(np.allclose(tf, np.eye(4, dtype=np.float64), atol=1e-2))
    sidecar_scan = scan_path if (scan_in_build_frame and not scan_p.is_symlink()) else None
    sidecar_cad = cad_path if not cad_p.is_symlink() else None
    return render_scan_vs_cad_6x3(
        scan,
        cad,
        safe_out,
        scan_path=sidecar_scan,
        cad_path=sidecar_cad,
        write_camera_sidecar=write_camera_sidecar,
    )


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
    safe_out = _ensure_safe_output_png(out_png)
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
    img.save(safe_out, format="PNG")
    return safe_out


def describe_geometry(mesh_path: str | Path, circular_features: Optional[List[Dict[str, Any]]] = None) -> str:
    """The scan's measured shape as text, in the canonical build frame."""
    raw = _load_trimesh(mesh_path)
    tf, yaw_deg = compute_canonical_build_transform(raw)
    mesh = raw.copy()
    mesh.apply_transform(tf)
    ext = [float(v) for v in mesh.extents]
    names = "XYZ"
    lines = [
        "## Measured shape (millimetres)",
        "Build the model in this canonical frame: walls aligned to X/Y, longest XY axis along X, "
        "centred on X and Y, bottom at Z = 0. The attached pictures and every number in this section use it.",
        f"- Size: X {ext[0]:.1f}, Y {ext[1]:.1f}, Z {ext[2]:.1f}",
        f"- Volume: {abs(float(mesh.volume)) / 1000.0:.1f} cm3" if mesh.is_watertight else "- Volume: unknown (open mesh)",
    ]
    if abs(yaw_deg) > 0.1:
        lines.append(f"- Canonical yaw alignment applied: {yaw_deg:+.1f}° around Z (eliminates scan rotation skew)")
    lines.append("- Cuts through the part (outer outline first, then up to 4 more loops, which are holes or separate pieces):")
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
        rot = tf[:3, :3]
        trans = tf[:3, 3]
        for feat in circular_features[:12]:
            cx, cy = feat["center_xy_mm"]
            z0, z1 = feat["z_range_mm"]
            p0 = rot @ np.array([cx, cy, z0], dtype=np.float64) + trans
            p1 = rot @ np.array([cx, cy, z1], dtype=np.float64) + trans
            lines.append(
                f"  - {feat['kind']}: diameter {feat['diameter_mm']}, centre X {p0[0]:.1f} Y {p0[1]:.1f}, "
                f"seen from Z {p0[2]:.1f} to {p1[2]:.1f}"
            )
    detail_text = format_detail_features(extract_detail_features(mesh))
    if detail_text:
        lines.append(detail_text)
    lines.append(
        "Model the shape in the pictures and measurements. The part name is only a label: "
        "never add or place a feature because the name suggests it."
    )
    return "\n".join(lines)


def _worst_regions(
    points: np.ndarray,
    distances: np.ndarray,
    bounds: np.ndarray,
    limit: int,
    *,
    grid_n: int = 6,
    threshold_mm: float = 0.4,
    min_pts: int = 8,
) -> List[str]:
    """Where the error is, as 6x6x6 boxes a script author can act on."""
    lo, hi = bounds
    span = np.maximum(hi - lo, 1e-6)
    cells = np.clip(((points - lo) / span * grid_n).astype(int), 0, grid_n - 1)
    found: List[Tuple[float, str]] = []
    for cell in np.unique(cells, axis=0):
        mask = np.all(cells == cell, axis=1)
        if int(mask.sum()) < min_pts:
            continue
        typical = float(np.median(distances[mask]))
        if typical < threshold_mm:
            continue
        a, b = lo + cell * span / grid_n, lo + (cell + 1) * span / grid_n
        where = ", ".join(f"{n} {a[i]:.0f}..{b[i]:.0f}" for i, n in enumerate("XYZ"))
        found.append((typical, f"  - {where}: about {typical:.1f} mm off"))
    found.sort(key=lambda item: item[0], reverse=True)
    return [text for _, text in found[:limit]]


def describe_mismatch(scan_path: str | Path, cad_path: str | Path, deviation: Dict[str, Any]) -> str:
    """Tell the model where its CAD differs from the scan, without moving the CAD to hide a placement mistake."""
    scan = load_in_build_frame(scan_path)
    cad = _load_trimesh(cad_path)
    rng = np.random.default_rng(7)
    scan_pts, scan_fi = _fast_sample_surface(scan, 8000, rng)
    cad_pts, cad_fi = _fast_sample_surface(cad, 8000, rng)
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
    missing = _worst_regions(scan_pts, to_cad, np.asarray(scan.bounds), 10)
    extra = _worst_regions(cad_pts, to_scan, np.asarray(cad.bounds), 10)
    if missing:
        lines += ["- Scan surface your CAD is missing or has in the wrong place:", *missing]
    if extra:
        lines += ["- CAD surface that is not on the scan:", *extra]
    per_face = compute_per_face_deviation(
        scan,
        cad,
        precomputed=(scan_pts, scan_fi, to_cad, cad_pts, cad_fi, to_scan),
    )
    lines.append(format_per_face_deviation(per_face))
    lines.append(
        "In the attached 6-view comparison, Row 1 is SCAN, Row 2 is YOUR CAD, and Row 3 is SIGNED ERROR "
        "(Blue = CAD missing material, Red = CAD excess material, Green = within ±0.5 mm). "
        "Check first that the part faces the right way and is not upside down, then fix the largest errors."
    )
    return "\n".join(lines)


def _finite(raw: Any) -> Optional[float]:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _as_dict(raw: Any) -> Dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def _photo_candidates(sdir: Path, session_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every frame that is a real image file directly inside the session's frames folder, in capture order."""
    if sdir.is_symlink() or not sdir.is_dir():
        return []
    frames_dir = sdir / "frames"
    frames = session_data.get("frames")
    if not isinstance(frames, list) or frames_dir.is_symlink() or not frames_dir.is_dir():
        return []
    try:
        safe_frames_dir = ensure_within_dir(sdir, frames_dir)
    except ValueError:
        return []
    found: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for frame in frames:
        name = _as_dict(frame).get("filename")
        if (
            not isinstance(name, str)
            or not name
            or name in seen
            or name.startswith(".")
            or "\x00" in name
            or "/" in name
            or "\\" in name
            or Path(name).name != name
        ):
            continue
        raw_path = safe_frames_dir / name
        if raw_path.suffix.lower() not in _PHOTO_EXTS or raw_path.is_symlink() or not raw_path.is_file():
            continue
        try:
            path = ensure_within_dir(safe_frames_dir, raw_path)
        except ValueError:
            continue
        seen.add(name)
        analysis = _as_dict(frame.get("analysis"))
        quality, pose = _as_dict(analysis.get("quality")), _as_dict(analysis.get("pose"))
        motion = _as_dict(frame.get("motion_meta"))
        az = _finite(pose.get("azimuth_deg")) if pose.get("pose_valid") is True else None
        el = _finite(pose.get("elevation_deg")) if pose.get("pose_valid") is True else None
        score = int(min(100.0, max(0.0, _finite(analysis.get("quality_score")) or 0.0)))
        tilts = (_finite(motion.get(key)) for key in ("tilt_elevation_deg", "elevation_deg", "pitch_deg", "pitch"))
        yaws = (_finite(motion.get(key)) for key in ("yaw_deg", "yaw"))

        # Optional 3D camera center, distance, and focal length for canonical photo labeling & px/mm scale
        cam_center: Optional[List[float]] = None
        for c_key in ("camera_center_mm", "tvec_mm"):
            raw_c = pose.get(c_key) if c_key in pose else frame.get(c_key)
            if isinstance(raw_c, (list, tuple)) and len(raw_c) == 3:
                vals = [_finite(v) for v in raw_c]
                if all(v is not None for v in vals):
                    cam_center = [float(v) for v in vals]  # type: ignore[arg-type]
                    break
        distance_mm = _finite(pose.get("distance_mm")) or _finite(frame.get("distance_mm"))
        if distance_mm is None and cam_center is not None:
            cn = float(np.linalg.norm(cam_center))
            if cn > 1.0:
                distance_mm = cn

        focal_px: Optional[float] = None
        for k_src in (pose.get("K"), frame.get("K"), _as_dict(session_data.get("camera_intrinsics")).get("K")):
            if isinstance(k_src, (list, tuple)) and len(k_src) >= 2:
                try:
                    fx_v = _finite(k_src[0][0])
                    fy_v = _finite(k_src[1][1])
                    if fx_v and fy_v and fx_v > 0 and fy_v > 0:
                        focal_px = 0.5 * (fx_v + fy_v)
                        break
                except Exception:
                    pass
        if focal_px is None:
            for fx_cand in (
                pose.get("fx"),
                frame.get("fx"),
                _as_dict(session_data.get("camera_intrinsics")).get("fx"),
            ):
                fx_v = _finite(fx_cand)
                if fx_v is not None and fx_v > 0:
                    focal_px = fx_v
                    break

        found.append({
            "path": path,
            "filename": name,
            "order": len(found),
            "rejected": analysis.get("verdict") == "reject",
            "quality_score": score,
            "rank": (score, _finite(quality.get("sharpness_center")) or 0.0,
                     -(_finite(quality.get("specular_clip_pct")) or 0.0)),
            "azimuth_deg": az % 360.0 if az is not None and el is not None else None,
            "elevation_deg": el if az is not None else None,
            "tilt": next((t for t in tilts if t is not None), None),
            "yaw_deg": next((y % 360.0 for y in yaws if y is not None), None),
            "camera_center_mm": cam_center,
            "distance_mm": distance_mm,
            "focal_px": focal_px,
        })
    return found


def _assign_height_bands(photos: List[Dict[str, Any]], key: str = "elevation_deg") -> None:
    """Low, Mid and High by fixed angles, or relative to each other when every photo falls in one of them."""
    if not photos:
        return
    heights = np.array([p[key] for p in photos])
    bands = [0 if h < 30.0 else 1 if h <= 50.0 else 2 for h in heights]
    span = float(np.ptp(heights))
    if len(set(bands)) == 1 and span >= 6.0:
        if span >= 12.0:
            lower, upper = np.quantile(heights, [1 / 3, 2 / 3])
            bands = [0 if h <= lower else 1 if h <= upper else 2 for h in heights]
        else:
            middle = float(np.median(heights))
            bands = [0 if h <= middle else 2 for h in heights]
    for photo, band in zip(photos, bands, strict=True):
        photo["band"] = band


def _circular_span_deg(angles: List[float]) -> float:
    """Smallest arc in degrees covering all angles modulo 360."""
    if len(angles) < 2:
        return 0.0
    ordered = sorted(a % 360.0 for a in angles)
    gaps = [ordered[i + 1] - ordered[i] for i in range(len(ordered) - 1)] + [360.0 - ordered[-1] + ordered[0]]
    return 360.0 - max(gaps)


def _view_direction(photo: Dict[str, Any]) -> np.ndarray:
    az, el = math.radians(photo["azimuth_deg"]), math.radians(photo["elevation_deg"])
    return np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])


def _pick_by_pose(photos: List[Dict[str, Any]], limit: int, sides: int) -> List[Dict[str, Any]]:
    """The best photo of each side and height, then whichever photos add the most new angle."""
    _assign_height_bands(photos)
    buckets: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for photo in photos:
        photo["side"] = int(((photo["azimuth_deg"] + 180.0 / sides) % 360.0) // (360.0 / sides))
        key = (photo["band"], photo["side"])
        if key not in buckets or photo["rank"] > buckets[key]["rank"]:
            buckets[key] = photo
    in_band = {band: sum(1 for b, _ in buckets if b == band) for band in range(len(_BANDS))}
    chosen: List[Dict[str, Any]] = []
    while buckets and len(chosen) < limit:
        # Cover every side first, then every height; heights seen from few sides get the first chance.
        key = min(buckets, key=lambda k: (
            sum(1 for c in chosen if c["side"] == k[1]),
            sum(1 for c in chosen if c["band"] == k[0]),
            in_band[k[0]], k[1], k[0],
        ))
        chosen.append(buckets.pop(key))
    taken = {c["order"] for c in chosen}
    rest = [p for p in photos if p["order"] not in taken]
    while rest and len(chosen) < limit:
        directions = np.array([_view_direction(c) for c in chosen])

        def gain(photo: Dict[str, Any], directions: np.ndarray = directions) -> Tuple[float, Any]:
            nearest = math.acos(float(np.clip(np.max(directions @ _view_direction(photo)), -1.0, 1.0)))
            return nearest * (0.5 + photo["quality_score"] / 200.0), photo["rank"]

        best = max(rest, key=gain)
        rest.remove(best)
        chosen.append(best)
    return chosen


def _pick_by_time(photos: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """Without positions: split by phone tilt if it is known, then take the best photo from even steps in time."""
    if limit <= 0 or not photos:
        return []
    tilted = [p for p in photos if p["tilt"] is not None]
    if tilted:
        _assign_height_bands(tilted, key="tilt")
    if len(photos) <= limit:
        return list(photos)
    groups = [photos]
    if limit >= 4 and len(tilted) >= limit:
        band_groups = [sorted((p for p in tilted if p["band"] == b), key=lambda p: p["order"]) for b in range(len(_BANDS))]
        band_groups = [g for g in band_groups if g]
        if len(band_groups) >= 2:
            groups = band_groups
        elif len(tilted) == len(photos) and float(np.ptp([p["tilt"] for p in tilted])) > 0:
            by_tilt = sorted(photos, key=lambda p: (p["tilt"], p["order"]))
            count = 3 if limit >= 6 else 2
            groups = [sorted((by_tilt[i] for i in part), key=lambda p: p["order"])
                      for part in np.array_split(np.arange(len(by_tilt)), count)]
    chosen: List[Dict[str, Any]] = []
    for i, group in enumerate(groups):
        share = limit // len(groups) + (1 if i < limit % len(groups) else 0)
        for part in np.array_split(np.arange(len(group)), min(share, len(group))):
            chosen.append(max((group[j] for j in part), key=lambda p: p["rank"]))
    taken = {c["order"] for c in chosen}
    spare = sorted((p for p in photos if p["order"] not in taken), key=lambda p: p["rank"], reverse=True)
    return chosen + spare[: limit - len(chosen)]


def _parse_canonical_rotation_and_scale(
    canonical_transform_4x4: Optional[Sequence[Sequence[float]]],
) -> Optional[Tuple[np.ndarray, float]]:
    """Extract proper rotation matrix R (det=+1) and uniform scale factor from a 4x4 canonical transform."""
    if canonical_transform_4x4 is None:
        return None
    try:
        mat = np.asarray(canonical_transform_4x4, dtype=np.float64)
        if mat.shape != (4, 4) or not np.all(np.isfinite(mat)):
            return None
        a = mat[:3, :3]
        det = float(np.linalg.det(a))
        if abs(det) <= 1e-12:
            return None
        scale = float(abs(det) ** (1.0 / 3.0))
        u, _, vt = np.linalg.svd(a / scale)
        r = u @ vt
        if np.linalg.det(r) < 0:
            u[:, -1] *= -1.0
            r = u @ vt
        return r, scale
    except Exception:
        return None


def _canonical_face_from_view_dir(view_dir: np.ndarray) -> str:
    """Map a unit camera-location direction vector in canonical build frame to a canonical face label."""
    v = np.asarray(view_dir, dtype=np.float64)
    n = float(np.linalg.norm(v))
    if n <= 1e-12:
        return "Front -Y"
    dx, dy, dz = float(v[0] / n), float(v[1] / n), float(v[2] / n)
    if dz >= 0.7071:
        return "Top +Z"
    if dz <= -0.7071:
        return "Bottom -Z"
    if abs(dy) >= abs(dx):
        return "Front -Y" if dy <= 0.0 else "Back +Y"
    return "Right +X" if dx >= 0.0 else "Left -X"


def _raw_camera_dir_from_photo(photo: Dict[str, Any]) -> Optional[np.ndarray]:
    """Unit direction pointing from the part toward the camera in raw scan coordinates."""
    cam_center = photo.get("camera_center_mm")
    if cam_center is not None:
        v = np.asarray(cam_center, dtype=np.float64)
        n = float(np.linalg.norm(v))
        if n > 1e-9:
            return v / n
    az_deg = photo.get("azimuth_deg")
    el_deg = photo.get("elevation_deg")
    if az_deg is not None and el_deg is not None:
        az = math.radians(float(az_deg))
        el = math.radians(float(el_deg))
        # Turntable convention: az=0 -> Front (-Y), az=90 -> Right (+X), az=180 -> Back (+Y), az=270 -> Left (-X)
        return np.array(
            [math.cos(el) * math.sin(az), -math.cos(el) * math.cos(az), math.sin(el)],
            dtype=np.float64,
        )
    return None


def select_representative_scan_photos(
    sdir: Path,
    session_data: Dict[str, Any],
    max_photos: int = 8,
    canonical_transform_4x4: Optional[Sequence[Sequence[float]]] = None,
) -> List[Dict[str, Any]]:
    """Choose 4 to 16 photos that show the part from every side and height the scan has.

    When `canonical_transform_4x4` (raw scan -> canonical build frame) is supplied, camera view
    directions are transformed into the canonical build frame so photo tiles carry exact canonical
    face labels (`Front -Y`, `Right +X`, `Back +Y`, `Left -X`, `Top +Z`) and `px_per_mm` when
    camera intrinsics and working distance are available.
    """
    limit = max(MIN_SCAN_PHOTOS, min(MAX_SCAN_PHOTOS, int(max_photos)))
    candidates = _photo_candidates(sdir, session_data)
    pool = [p for p in candidates if not p["rejected"]]
    shortfall = min(MIN_SCAN_PHOTOS, len(candidates)) - len(pool)
    if shortfall > 0:
        rejected = sorted((p for p in candidates if p["rejected"]), key=lambda p: p["rank"], reverse=True)
        pool = sorted(pool + rejected[:shortfall], key=lambda p: p["order"])
    if not pool:
        return []

    canon_parsed = _parse_canonical_rotation_and_scale(canonical_transform_4x4)

    side_names = _SIDES_4 if limit <= 8 else _SIDES_8
    posed = [p for p in pool if p["azimuth_deg"] is not None]
    if len(posed) >= min(MIN_SCAN_PHOTOS, len(pool)):
        chosen = _pick_by_pose(posed, limit, len(side_names))
        chosen.sort(key=lambda p: (p["side"], p["band"], p["azimuth_deg"], p["order"]))
        unposed = [p for p in pool if p["azimuth_deg"] is None]
        chosen += sorted(_pick_by_time(unposed, limit - len(chosen)), key=lambda p: p["order"])
    else:
        chosen = sorted(_pick_by_time(pool, limit), key=lambda p: p["order"])

    unposed_chosen = [p for p in chosen if "side" not in p]
    unposed_yaws = [p["yaw_deg"] for p in unposed_chosen if p["yaw_deg"] is not None]
    use_rel_yaw = _circular_span_deg(unposed_yaws) >= 30.0
    yaw0 = unposed_yaws[0] if use_rel_yaw else None

    result: List[Dict[str, Any]] = []
    for i, photo in enumerate(chosen, start=1):
        px_per_mm: Optional[float] = None
        focal_px = photo.get("focal_px")
        dist_mm = photo.get("distance_mm")
        if focal_px is not None and dist_mm is not None and dist_mm > 1.0:
            scale_mult = canon_parsed[1] if canon_parsed is not None else 1.0
            eff_dist = float(dist_mm) * scale_mult if scale_mult > 10.0 else float(dist_mm)
            if eff_dist > 1.0:
                px_per_mm = round(float(focal_px) / eff_dist, 3)

        canon_face: Optional[str] = None
        canonical_aligned = False
        raw_dir = _raw_camera_dir_from_photo(photo)
        if canon_parsed is not None and raw_dir is not None:
            r_canon, _ = canon_parsed
            canon_dir = r_canon @ raw_dir
            canon_face = _canonical_face_from_view_dir(canon_dir)
            canonical_aligned = True
            el_canon_deg = math.degrees(math.asin(max(-1.0, min(1.0, float(canon_dir[2])))))
            band = _BANDS[photo["band"]] if "band" in photo else (
                "Low" if el_canon_deg < 30.0 else "Mid" if el_canon_deg <= 50.0 else "High"
            )
            bucket = canon_face
            el_out: Optional[float] = round(el_canon_deg, 1)
            label = f"#{i} {canon_face} · {band} {el_canon_deg:.0f}°"
            if px_per_mm is not None:
                label = f"{label} · {px_per_mm:.1f} px/mm"
        elif "side" in photo:
            bucket, band = side_names[photo["side"]], _BANDS[photo["band"]]
            label = f"#{i} {bucket} · {band} {photo['elevation_deg']:.0f}°"
            el_out = photo["elevation_deg"]
        elif photo["tilt"] is not None:
            band = _BANDS[photo["band"]]
            bucket = "Handheld"
            el_out = round(photo["tilt"], 1)
            label = f"#{i} {band} {round(photo['tilt'])}°"
            if use_rel_yaw and photo["yaw_deg"] is not None and yaw0 is not None:
                rel_yaw = round((photo["yaw_deg"] - yaw0) % 360.0) % 360
                label = f"{label} · Yaw +{rel_yaw}°"
        elif use_rel_yaw and photo["yaw_deg"] is not None and yaw0 is not None:
            band = "Unknown"
            bucket = "Handheld"
            el_out = None
            rel_yaw = round((photo["yaw_deg"] - yaw0) % 360.0) % 360
            label = f"#{i} Yaw +{rel_yaw}°"
        else:
            bucket, band, el_out = "Unknown", "Unknown", None
            label = f"#{i} Angle not recorded"

        result.append({
            "path": photo["path"],
            "filename": photo["filename"],
            "label": label,
            "azimuth_deg": photo["azimuth_deg"],
            "elevation_deg": el_out,
            "height_band": band,
            "view_bucket": bucket,
            "quality_score": photo["quality_score"],
            "canonical_aligned": canonical_aligned,
            "canonical_face": canon_face,
            "px_per_mm": px_per_mm,
        })
    return result


select_scan_photos = select_representative_scan_photos


def render_scan_photo_sheet(selected: Sequence[Dict[str, Any]], out_png: Path) -> Optional[Path]:
    """Pack the chosen photos into one labelled picture. Re-drawing them also leaves their location data behind."""
    if not selected:
        return None
    safe_out = _ensure_safe_output_png(out_png)
    cols = 2 if len(selected) <= 4 else 3 if len(selected) <= 9 else 4
    tile_w, tile_h = (640, 480) if len(selected) <= 8 else (520, 390) if len(selected) <= 9 else (480, 360)
    header = 28
    sheet = Image.new("RGB", (cols * tile_w, math.ceil(len(selected) / cols) * tile_h), _BG)
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=17)
    readable = 0
    for i, photo in enumerate(selected):
        x, y = (i % cols) * tile_w, (i // cols) * tile_h
        draw.rectangle((x + 2, y + 2, x + tile_w - 3, y + tile_h - 3), fill=_PANEL, outline=_LINE)
        draw.text((x + 10, y + 5), str(photo["label"]), fill=_TEXT, font=font)
        try:
            photo_path = Path(photo["path"])
            if photo_path.is_symlink() or not photo_path.is_file():
                raise ValueError("Refusing to read symlinked scan photo")
            rgb, _ = load_image_rgb_and_exif(photo_path, max_decode_dim=1200)
        except Exception:
            draw.text((x + 10, y + header + 10), "This photo could not be read", fill=_TEXT, font=font)
            continue
        tile = Image.fromarray(rgb)
        tile.thumbnail((tile_w - 8, tile_h - header - 6), Image.Resampling.LANCZOS)
        sheet.paste(tile, (x + (tile_w - tile.width) // 2, y + header + (tile_h - header - 4 - tile.height) // 2))
        readable += 1
    if not readable:
        return None
    sheet.save(safe_out, format="PNG")
    return safe_out


build_scan_photo_sheet = render_scan_photo_sheet


def _key_view_unit_dir(photo: Dict[str, Any]) -> Optional[np.ndarray]:
    """Compute a unit camera direction vector for key-view diversity selection."""
    az = _finite(photo.get("azimuth_deg"))
    el = _finite(photo.get("elevation_deg"))
    if az is not None and el is not None:
        az_r = math.radians(az)
        el_r = math.radians(max(-89.0, min(89.0, el)))
        return np.array(
            [math.cos(el_r) * math.sin(az_r), -math.cos(el_r) * math.cos(az_r), math.sin(el_r)],
            dtype=np.float64,
        )
    face_raw = str(photo.get("canonical_face") or photo.get("view_bucket") or "").strip().lower()
    if not face_raw or face_raw in ("unknown", "handheld"):
        return None
    band_raw = str(photo.get("height_band") or "").strip().lower()
    el_deg = el if el is not None else (60.0 if band_raw == "high" else 15.0 if band_raw == "low" else 30.0)
    el_r = math.radians(max(-89.0, min(89.0, el_deg)))
    if "top" in face_raw:
        return np.array([0.0, -0.15, 0.9887], dtype=np.float64)
    if "bottom" in face_raw or "underside" in face_raw:
        return np.array([0.0, -0.15, -0.9887], dtype=np.float64)
    face_az: Optional[float] = None
    if "front-right" in face_raw:
        face_az = 45.0
    elif "back-right" in face_raw:
        face_az = 135.0
    elif "back-left" in face_raw:
        face_az = 225.0
    elif "front-left" in face_raw:
        face_az = 315.0
    elif "front" in face_raw:
        face_az = 0.0
    elif "right" in face_raw:
        face_az = 90.0
    elif "back" in face_raw or "rear" in face_raw:
        face_az = 180.0
    elif "left" in face_raw:
        face_az = 270.0
    if face_az is None:
        return None
    az_r = math.radians(face_az)
    return np.array(
        [math.cos(el_r) * math.sin(az_r), -math.cos(el_r) * math.cos(az_r), math.sin(el_r)],
        dtype=np.float64,
    )


def _select_distinct_key_views(candidates: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """Pick up to `limit` most distinct orthogonal / 3/4 views (Front, Side, Rear-3/4, Top/High, Low/Underside, Side-2)."""
    if len(candidates) <= limit:
        return list(candidates)

    directed: List[Tuple[int, Dict[str, Any], np.ndarray]] = []
    undirected: List[Tuple[int, Dict[str, Any]]] = []
    for idx, photo in enumerate(candidates):
        d = _key_view_unit_dir(photo)
        if d is not None:
            directed.append((idx, photo, d))
        else:
            undirected.append((idx, photo))

    if len(directed) < min(2, limit):
        picks = sorted({int(round(i)) for i in np.linspace(0, len(candidates) - 1, limit)})
        return [candidates[i] for i in picks[:limit]]

    def _unit(az_deg: float, el_deg: float) -> np.ndarray:
        az_r, el_r = math.radians(az_deg), math.radians(el_deg)
        return np.array(
            [math.cos(el_r) * math.sin(az_r), -math.cos(el_r) * math.cos(az_r), math.sin(el_r)],
            dtype=np.float64,
        )

    # Canonical target directions: Front, Side (+X), Rear-3/4, Top/High, Low/Underside, Opposite Side (-X)
    targets = (
        ("front", _unit(0.0, 20.0)),
        ("side", _unit(90.0, 22.0)),
        ("rear_3q", _unit(215.0, 28.0)),
        ("top_high", _unit(0.0, 75.0)),
        ("low_under", _unit(30.0, -10.0)),
        ("side_opp", _unit(270.0, 25.0)),
    )

    chosen_ids: set[int] = set()
    chosen_entries: List[Tuple[int, Dict[str, Any], np.ndarray]] = []
    min_sep_cos = math.cos(math.radians(18.0))

    for slot_name, target_dir in targets:
        if len(chosen_entries) >= limit:
            break
        best_cand: Optional[Tuple[int, Dict[str, Any], np.ndarray]] = None
        best_score = -1e9
        for item in directed:
            idx, photo, d = item
            if idx in chosen_ids:
                continue
            if chosen_entries and max(float(np.dot(d, c_dir)) for _, _, c_dir in chosen_entries) > min_sep_cos:
                continue
            align = float(np.dot(d, target_dir))
            if slot_name == "top_high":
                # Strongly reward highest elevation / Top views
                align = 0.7 * float(d[2]) + 0.3 * align
            elif slot_name == "low_under":
                # Strongly reward lowest elevation / Underside views
                align = 0.7 * (-float(d[2])) + 0.3 * align
            elif align < 0.35:
                continue
            q_bonus = (float(_finite(photo.get("quality_score")) or 50.0) / 100.0) * 0.08
            score = align + q_bonus
            if score > best_score:
                best_score = score
                best_cand = item
        if best_cand is not None:
            chosen_ids.add(best_cand[0])
            chosen_entries.append(best_cand)

    # Fill any remaining slots with farthest-point angular diversity across remaining directed views
    while len(chosen_entries) < limit:
        remaining = [item for item in directed if item[0] not in chosen_ids]
        if not remaining:
            break
        if not chosen_entries:
            best_item = max(remaining, key=lambda it: float(_finite(it[1].get("quality_score")) or 0.0))
        else:
            chosen_dirs = np.array([c_dir for _, _, c_dir in chosen_entries], dtype=np.float64)

            def _angular_gain(it: Tuple[int, Dict[str, Any], np.ndarray], dirs: np.ndarray = chosen_dirs) -> float:
                nearest_rad = math.acos(float(np.clip(np.max(dirs @ it[2]), -1.0, 1.0)))
                q_factor = 0.65 + (float(_finite(it[1].get("quality_score")) or 50.0) / 300.0)
                return nearest_rad * q_factor

            best_item = max(remaining, key=_angular_gain)
        chosen_ids.add(best_item[0])
        chosen_entries.append(best_item)

    result = [photo for _, photo, _ in chosen_entries]
    if len(result) < limit and undirected:
        need = limit - len(result)
        picks = sorted({int(round(i)) for i in np.linspace(0, len(undirected) - 1, min(need, len(undirected)))})
        result.extend(undirected[i][1] for i in picks[:need])
    return result[:limit]


def export_key_scan_photos(
    selected: Sequence[Dict[str, Any]],
    out_dir: Path,
    *,
    max_views: int = 6,
    max_dim: int = 1600,
) -> List[Dict[str, Any]]:
    """Export 4-6 distinct full-resolution metadata-stripped key scan photos (`key_view_01.jpg`..`key_view_06.jpg`).

    Picks the most distinct orthogonal and 3/4 views (Front, Side, Rear-3/4, Top/High, Low/Underside),
    decodes upright EXIF-oriented RGB via `load_image_rgb_and_exif(..., max_decode_dim=max_dim)`, and
    re-encodes clean metadata-stripped JPEGs inside `out_dir` with pre-resolve symlink + containment guards.
    """
    if not selected:
        return []
    limit = max(1, min(6, int(max_views)))
    eff_max_dim = max(256, min(4096, int(max_dim)))

    out_dir_p = Path(out_dir)
    if out_dir_p.is_symlink() or out_dir_p.parent.is_symlink():
        raise ValueError("Refusing to export key scan photos through a symlinked directory")
    out_dir_p.mkdir(parents=True, exist_ok=True)
    safe_out_dir = out_dir_p.resolve()

    valid_candidates: List[Dict[str, Any]] = []
    for item in selected:
        if not isinstance(item, dict):
            continue
        raw_src = item.get("path")
        if not raw_src:
            continue
        src_path = Path(raw_src)
        if src_path.is_symlink() or not src_path.is_file():
            continue
        valid_candidates.append(item)

    if not valid_candidates:
        return []

    chosen = _select_distinct_key_views(valid_candidates, limit)
    exported: List[Dict[str, Any]] = []
    for photo in chosen:
        src_path = Path(photo["path"])
        if src_path.is_symlink() or not src_path.is_file():
            continue
        try:
            rgb, _ = load_image_rgb_and_exif(src_path, max_decode_dim=eff_max_dim)
        except Exception:
            continue

        out_idx = len(exported) + 1
        fname = f"key_view_{out_idx:02d}.jpg"
        raw_dst = out_dir_p / fname
        if raw_dst.is_symlink():
            raise ValueError(f"Refusing to overwrite symlinked key scan photo '{fname}'")
        safe_dst = ensure_within_dir(safe_out_dir, raw_dst)

        img = Image.fromarray(rgb)
        if img.mode != "RGB":
            img = img.convert("RGB")
        if max(img.size) > eff_max_dim:
            img.thumbnail((eff_max_dim, eff_max_dim), Image.Resampling.LANCZOS)
        # Fresh RGB PIL image saved without exif= strips GPS/camera EXIF metadata completely.
        raw_tmp = out_dir_p / f".{fname}.{os.getpid()}.{threading.get_ident()}.tmp"
        if raw_tmp.is_symlink():
            raw_tmp.unlink()
        safe_tmp = ensure_within_dir(safe_out_dir, raw_tmp)
        try:
            img.save(safe_tmp, format="JPEG", quality=92, optimize=True)
            os.replace(safe_tmp, safe_dst)
        except Exception:
            safe_tmp.unlink(missing_ok=True)
            raise

        exported.append({
            "index": out_idx,
            "label": str(photo.get("label") or f"#{out_idx}"),
            "canonical_face": photo.get("canonical_face"),
            "elevation_deg": photo.get("elevation_deg"),
            "azimuth_deg": photo.get("azimuth_deg"),
            "path": str(safe_dst),
            "filename": fname,
            "source_path": str(src_path),
            "px_per_mm": photo.get("px_per_mm"),
        })

    return exported
