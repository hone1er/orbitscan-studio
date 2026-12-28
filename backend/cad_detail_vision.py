# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical orientation, micro-feature extraction, per-face deviation, and 6x3 signed-error renders for CAD vision.

Eliminates scan yaw skew (e.g. a 27-degree rotated enclosure), exposes slanted/beveled planes, stepped Z profiles,
and 6-face pocket/boss relief maps, renders 6-view x 3-row SCAN / YOUR CAD / SIGNED ERROR sheets with cavity shading,
and computes per-face P95 + worst missing/excess boxes for actionable CAD correction feedback.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import trimesh
from PIL import Image, ImageDraw
from scipy.ndimage import binary_erosion, label as nd_label
from scipy.spatial import ConvexHull, cKDTree

from backend.mcp_mesh_tools import (
    _fast_sample_surface,
    _surface_to_mesh_distances,
)

_BG = (15, 23, 42)
_PANEL = (19, 28, 46)
_LINE = (51, 65, 85)
_TEXT = (203, 213, 225)
_SCAN_RGB = (56, 189, 248)
_CAD_RGB = (251, 146, 60)

# Exact 6 orthographic view bases (rows: screen right, screen up, toward viewer)
VIEWS_6: Dict[str, Tuple[np.ndarray, str, str, str]] = {
    "front": (np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]]), "+X", "+Z", "-Y"),
    "right": (np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]]), "+Y", "+Z", "+X"),
    "back": (np.array([[-1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, 1.0, 0.0]]), "-X", "+Z", "+Y"),
    "left": (np.array([[0.0, -1.0, 0.0], [0.0, 0.0, 1.0], [-1.0, 0.0, 0.0]]), "-Y", "+Z", "-X"),
    "top": (np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]), "+X", "+Y", "+Z"),
    "bottom": (np.array([[-1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, -1.0]]), "-X", "+Y", "-Z"),
}

FACE_ORDER: Tuple[str, ...] = ("front", "back", "left", "right", "top", "bottom")
RENDER_VIEW_ORDER: Tuple[str, ...] = ("front", "right", "back", "left", "top", "bottom")

# Per-face canonical coordinate labels: (u_axis_name, u_idx, u_sign, v_axis_name, v_idx, v_sign, depth_normal)
_FACE_SPECS: Dict[str, Tuple[str, int, float, str, int, float, np.ndarray]] = {
    "front": ("X", 0, 1.0, "Z", 2, 1.0, np.array([0.0, -1.0, 0.0])),
    "back": ("X", 0, 1.0, "Z", 2, 1.0, np.array([0.0, 1.0, 0.0])),
    "left": ("Y", 1, 1.0, "Z", 2, 1.0, np.array([-1.0, 0.0, 0.0])),
    "right": ("Y", 1, 1.0, "Z", 2, 1.0, np.array([1.0, 0.0, 0.0])),
    "top": ("X", 0, 1.0, "Y", 1, 1.0, np.array([0.0, 0.0, 1.0])),
    "bottom": ("X", 0, 1.0, "Y", 1, 1.0, np.array([0.0, 0.0, -1.0])),
}


# ---------------------------------------------------------------------------
# 1. Canonical Build Frame Transform
# ---------------------------------------------------------------------------

def _fold_deg_90(deg: float) -> float:
    """Fold an angle in degrees into (-45, 45]."""
    v = ((deg + 45.0) % 90.0) - 45.0
    if v <= -45.0:
        v += 90.0
    return float(v)


def _rz_matrix(deg: float) -> np.ndarray:
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _obb_yaw_deg_xy(verts: np.ndarray) -> float:
    """Minimum-area 2D bounding box angle from the XY convex hull, folded into (-45, 45]."""
    xy = np.asarray(verts[:, :2], dtype=np.float64)
    if len(xy) < 3:
        return 0.0
    try:
        hull = ConvexHull(xy)
    except Exception:
        return 0.0
    hpts = xy[hull.vertices]
    if len(hpts) < 3:
        return 0.0
    edges = np.roll(hpts, -1, axis=0) - hpts
    lengths = np.linalg.norm(edges, axis=1)
    valid = lengths > 1e-9
    edges = edges[valid]
    if len(edges) == 0:
        return 0.0

    best_area = float("inf")
    best_deg = 0.0
    angles = np.arctan2(edges[:, 1], edges[:, 0])
    for ang in angles:
        c, s = math.cos(-ang), math.sin(-ang)
        rx = hpts[:, 0] * c - hpts[:, 1] * s
        ry = hpts[:, 0] * s + hpts[:, 1] * c
        area = float((rx.max() - rx.min()) * (ry.max() - ry.min()))
        if area < best_area:
            best_area = area
            best_deg = math.degrees(float(ang))
    return _fold_deg_90(best_deg)


def _wall_normal_yaw_deg(mesh: trimesh.Trimesh) -> Optional[float]:
    """Area-weighted vertical wall normal azimuth folded mod 90° (|nz| < 0.25)."""
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total_area = float(np.sum(areas))
    if len(normals) == 0 or total_area <= 1e-12:
        return None

    vert_mask = (np.abs(normals[:, 2]) < 0.25) & (areas > 1e-12)
    vert_area = float(np.sum(areas[vert_mask]))
    if int(np.sum(vert_mask)) < 4 or vert_area < 0.05 * total_area:
        return None

    vn = normals[vert_mask]
    va = areas[vert_mask]
    az_deg = np.degrees(np.arctan2(vn[:, 1], vn[:, 0]))
    folded = np.mod(az_deg, 90.0)  # [0, 90)

    # Fine 0.5-deg circular histogram over [0, 90) smoothed with a narrow sigma=1.5-deg kernel
    n_bins = 180
    bin_idx = np.clip((folded * 2.0).astype(np.int64), 0, n_bins - 1)
    hist = np.bincount(bin_idx, weights=va, minlength=n_bins).astype(np.float64)
    sigma_bins = 3.0
    kx = np.arange(-12, 13, dtype=np.float64)
    kernel = np.exp(-0.5 * (kx / sigma_bins) ** 2)
    kernel /= np.sum(kernel)
    padded = np.concatenate([hist[-12:], hist, hist[:12]])
    smooth = np.convolve(padded, kernel, mode="valid")

    peak_bin = int(np.argmax(smooth))
    peak_deg = (peak_bin + 0.5) / 2.0

    # Local circular distance mod 90 deg around the dominant wall peak
    diff = ((folded - peak_deg + 45.0) % 90.0) - 45.0
    near = np.abs(diff) <= 8.0
    near_area = float(np.sum(va[near]))
    # Require a genuinely planar dominant peak rather than uniform cylindrical wall density
    if near_area < 0.32 * vert_area:
        return None

    # Exact area-weighted circular refinement (4x angle folds 90 deg -> 360 deg)
    ang4 = np.radians(folded[near] * 4.0)
    cx = float(np.sum(va[near] * np.cos(ang4)))
    sy = float(np.sum(va[near] * np.sin(ang4)))
    if math.hypot(cx, sy) < 1e-9:
        return None
    refined_deg = math.degrees(math.atan2(sy, cx)) / 4.0
    return _fold_deg_90(refined_deg)


def compute_canonical_build_transform(mesh: trimesh.Trimesh) -> Tuple[np.ndarray, float]:
    """Compute canonical 4x4 build-frame transform and applied Z-yaw rotation in degrees.

    Rules:
    - Estimate dominant wall yaw from area-weighted vertical face normals (|nz| < 0.25) folded mod 90°,
      falling back to 2D convex-hull OBB when no flat vertical walls dominate.
    - Snap yaw to 0° when within 1.5° of axis-aligned.
    - Orient longest XY axis along X (adding ±90° if Y is longer than X).
    - Center XY at (0, 0) and place Z_min at 0.0.
    """
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(verts) == 0:
        return np.eye(4, dtype=np.float64), 0.0

    wall_deg = _wall_normal_yaw_deg(mesh)
    base_deg = wall_deg if wall_deg is not None else _obb_yaw_deg_xy(verts)

    # Rotate by -base_deg to align dominant walls with X/Y; snap within 1.5 deg to 0
    yaw_deg = -base_deg
    if abs(yaw_deg) <= 1.5:
        yaw_deg = 0.0

    # Ensure longest XY axis lies along X (only rotate by ±90 if Y meaningfully exceeds X)
    r_try = _rz_matrix(yaw_deg)
    rot_v = verts @ r_try.T
    ext_x = float(rot_v[:, 0].max() - rot_v[:, 0].min())
    ext_y = float(rot_v[:, 1].max() - rot_v[:, 1].min())
    if ext_y > ext_x + 0.5:
        yaw_deg = yaw_deg - 90.0 if yaw_deg > 0.0 else yaw_deg + 90.0
        if abs(yaw_deg) <= 1.5:
            yaw_deg = 0.0
        r_try = _rz_matrix(yaw_deg)
        rot_v = verts @ r_try.T

    lo = rot_v.min(axis=0)
    hi = rot_v.max(axis=0)
    t = np.array([-(lo[0] + hi[0]) / 2.0, -(lo[1] + hi[1]) / 2.0, -lo[2]], dtype=np.float64)

    tf = np.eye(4, dtype=np.float64)
    tf[:3, :3] = r_try if yaw_deg != 0.0 else np.eye(3, dtype=np.float64)
    tf[:3, 3] = t
    return tf, round(float(yaw_deg), 2)


# ---------------------------------------------------------------------------
# 2. Detail Feature Extraction (Dominant Planes, Stepped Z-Profile, 6-Face Reliefs)
# ---------------------------------------------------------------------------

def _classify_plane_normal(n: np.ndarray) -> str:
    nx, ny, nz = float(n[0]), float(n[1]), float(n[2])
    tilt = math.degrees(math.acos(max(-1.0, min(1.0, abs(nz)))))
    if tilt <= 5.0:
        return "top (+Z)" if nz >= 0 else "bottom (-Z)"
    if tilt >= 85.0:
        ax = int(np.argmax([abs(nx), abs(ny)]))
        if ax == 0 and abs(nx) >= 0.985:
            return "right (+X)" if nx >= 0 else "left (-X)"
        if ax == 1 and abs(ny) >= 0.985:
            return "back (+Y)" if ny >= 0 else "front (-Y)"
        return f"angled wall (az {math.degrees(math.atan2(ny, nx)):.0f}°)"
    # Slanted top / bottom / bevel
    dirs = []
    if abs(nz) > 0.15:
        dirs.append("+Z" if nz > 0 else "-Z")
    if abs(ny) > 0.15:
        dirs.append("+Y" if ny > 0 else "-Y")
    if abs(nx) > 0.15:
        dirs.append("+X" if nx > 0 else "-X")
    kind = "slanted top" if nz > 0.5 else ("slanted bottom" if nz < -0.5 else "bevel")
    return f"{kind} ({tilt:.1f}° tilt, facing {'/'.join(dirs)})"


def _extract_dominant_planes(mesh: trimesh.Trimesh, max_planes: int = 10) -> List[Dict[str, Any]]:
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    total_area = float(np.sum(areas))
    if len(normals) == 0 or total_area <= 1e-9:
        return []

    # Sort descending by area and merge faces within 6° normal & 1.2 mm offset
    order = np.argsort(areas)[::-1]
    # Limit seed scanning for speed on huge meshes while preserving >= 95% area coverage
    if len(order) > 40_000:
        order = order[:40_000]

    clusters: List[Dict[str, Any]] = []
    cos_thresh = math.cos(math.radians(6.0))
    for idx in order:
        a = float(areas[idx])
        if a <= 1e-9:
            continue
        n = normals[idx]
        c = centers[idx]
        t_lo = tris[idx].min(axis=0)
        t_hi = tris[idx].max(axis=0)
        off = float(np.dot(n, c))
        matched = False
        for cl in clusters:
            if float(np.dot(cl["_n"], n)) >= cos_thresh and abs(cl["_off"] - off) <= 1.2:
                new_area = cl["_area"] + a
                n_new = cl["_n"] * cl["_area"] + n * a
                n_len = float(np.linalg.norm(n_new))
                if n_len > 1e-12:
                    cl["_n"] = n_new / n_len
                cl["_off"] = (cl["_off"] * cl["_area"] + off * a) / new_area
                cl["_area"] = new_area
                cl["_lo"] = np.minimum(cl["_lo"], t_lo)
                cl["_hi"] = np.maximum(cl["_hi"], t_hi)
                matched = True
                break
        if not matched and len(clusters) < 48:
            clusters.append({
                "_n": n.copy(),
                "_off": off,
                "_area": a,
                "_lo": t_lo.copy(),
                "_hi": t_hi.copy(),
            })

    clusters.sort(key=lambda cl: cl["_area"], reverse=True)
    out: List[Dict[str, Any]] = []
    for cl in clusters:
        frac = cl["_area"] / total_area
        if frac < 0.015:
            continue
        n = cl["_n"]
        tilt = math.degrees(math.acos(max(-1.0, min(1.0, abs(float(n[2]))))))
        out.append({
            "orientation": _classify_plane_normal(n),
            "normal": [round(float(v), 4) for v in n],
            "offset_mm": round(float(cl["_off"]), 2),
            "tilt_from_z_deg": round(tilt, 1),
            "area_mm2": round(float(cl["_area"]), 1),
            "area_fraction": round(frac, 4),
            "bounds_mm": {
                "x": [round(float(cl["_lo"][0]), 1), round(float(cl["_hi"][0]), 1)],
                "y": [round(float(cl["_lo"][1]), 1), round(float(cl["_hi"][1]), 1)],
                "z": [round(float(cl["_lo"][2]), 1), round(float(cl["_hi"][2]), 1)],
            },
        })
        if len(out) >= max_planes:
            break
    return out


def _extract_z_transitions(mesh: trimesh.Trimesh, num_slices: int = 24) -> List[Dict[str, Any]]:
    lo, hi = np.asarray(mesh.bounds, dtype=np.float64)
    z_span = float(hi[2] - lo[2])
    if z_span < 2.0:
        return []
    zs = np.linspace(lo[2] + 0.03 * z_span, hi[2] - 0.03 * z_span, num_slices)
    try:
        sections = mesh.section_multiplane(
            plane_origin=np.array([0.0, 0.0, 0.0]),
            plane_normal=np.array([0.0, 0.0, 1.0]),
            heights=zs,
        )
    except Exception:
        return []

    profiles: List[Dict[str, Any]] = []
    for z_val, sec in zip(zs, sections, strict=True):
        if sec is None or not getattr(sec, "discrete", None):
            continue
        loops = [np.asarray(p, dtype=np.float64) for p in sec.discrete if len(p) >= 4]
        if not loops:
            continue
        all_xy = np.vstack(loops)
        x0, y0 = float(all_xy[:, 0].min()), float(all_xy[:, 1].min())
        x1, y1 = float(all_xy[:, 0].max()), float(all_xy[:, 1].max())
        areas = [
            float(abs(np.dot(lp[:, 0], np.roll(lp[:, 1], -1)) - np.dot(lp[:, 1], np.roll(lp[:, 0], -1))) / 2.0)
            for lp in loops
        ]
        valid_loops = [a for a in areas if a >= 2.0]
        if not valid_loops:
            continue
        profiles.append({
            "z": float(z_val),
            "x_span": x1 - x0,
            "y_span": y1 - y0,
            "x_bounds": [x0, x1],
            "y_bounds": [y0, y1],
            "outer_area": max(valid_loops),
            "loop_count": len(valid_loops),
        })

    transitions: List[Dict[str, Any]] = []
    for prev, curr in zip(profiles, profiles[1:], strict=False):
        dx = curr["x_span"] - prev["x_span"]
        dy = curr["y_span"] - prev["y_span"]
        da_rel = (curr["outer_area"] - prev["outer_area"]) / max(prev["outer_area"], curr["outer_area"], 1.0)
        loop_changed = curr["loop_count"] != prev["loop_count"]
        if abs(dx) >= 2.0 or abs(dy) >= 2.0 or abs(da_rel) >= 0.14 or loop_changed:
            if abs(dx) >= 2.0 or abs(dy) >= 2.0 or abs(da_rel) >= 0.14:
                kind = "step_narrowing" if (dx + dy < 0 or da_rel < -0.1) else "step_widening"
            else:
                kind = "cavity_or_split_change"
            transitions.append({
                "z_from_mm": round(prev["z"], 1),
                "z_to_mm": round(curr["z"], 1),
                "kind": kind,
                "x_span_before_mm": round(prev["x_span"], 1),
                "x_span_after_mm": round(curr["x_span"], 1),
                "y_span_before_mm": round(prev["y_span"], 1),
                "y_span_after_mm": round(curr["y_span"], 1),
                "loops_before": prev["loop_count"],
                "loops_after": curr["loop_count"],
            })
    return transitions[:10]


def _subdivide_large_tris(tris_uvd: np.ndarray, max_edge_mm: float = 2.5, max_passes: int = 4) -> np.ndarray:
    """Subdivide only triangles whose UV edge exceeds `max_edge_mm` so slanted faces have smooth z-buffer depth."""
    tris = tris_uvd
    for _ in range(max_passes):
        if len(tris) == 0 or len(tris) > 120_000:
            break
        e01 = np.linalg.norm(tris[:, 1, :2] - tris[:, 0, :2], axis=1)
        e12 = np.linalg.norm(tris[:, 2, :2] - tris[:, 1, :2], axis=1)
        e20 = np.linalg.norm(tris[:, 0, :2] - tris[:, 2, :2], axis=1)
        big = np.maximum(np.maximum(e01, e12), e20) > max_edge_mm
        if not np.any(big):
            break
        small = tris[~big]
        b = tris[big]
        v0, v1, v2 = b[:, 0], b[:, 1], b[:, 2]
        m01 = 0.5 * (v0 + v1)
        m12 = 0.5 * (v1 + v2)
        m20 = 0.5 * (v2 + v0)
        sub = np.concatenate([
            np.stack([v0, m01, m20], axis=1),
            np.stack([m01, v1, m12], axis=1),
            np.stack([m20, m12, v2], axis=1),
            np.stack([m01, m12, m20], axis=1),
        ], axis=0)
        tris = np.concatenate([small, sub], axis=0) if len(small) else sub
    return tris


def _rasterize_face_depth_map(
    mesh: trimesh.Trimesh,
    face_name: str,
    target_px_mm: float = 0.25,
    *,
    min_dim: int = 128,
    max_dim: int = 320,
    fixed_px_mm: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Rasterize the front-most orthographic depth map for one canonical face using exact 16-bit z-buffer."""
    u_name, u_idx, u_sign, v_name, v_idx, v_sign, view_dir = _FACE_SPECS[face_name]
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    fn = np.asarray(mesh.face_normals, dtype=np.float64)
    if len(faces) == 0:
        return None

    # Keep only front-facing surfaces (drop edge-on walls & backfaces so recessed floors remain crisp)
    front_mask = (fn @ view_dir) > 0.08
    if not np.any(front_mask):
        return None
    vis_faces = faces[front_mask]
    if len(vis_faces) > 80_000:
        areas = np.asarray(mesh.area_faces, dtype=np.float64)[front_mask]
        top_idx = np.argpartition(areas, -80_000)[-80_000:]
        vis_faces = vis_faces[top_idx]

    u_all = verts[:, u_idx] * u_sign
    v_all = verts[:, v_idx] * v_sign
    d_all = verts @ view_dir

    u_min, u_max = float(u_all.min()), float(u_all.max())
    v_min, v_max = float(v_all.min()), float(v_all.max())
    d_min, d_max = float(d_all.min()), float(d_all.max())
    u_span = max(u_max - u_min, 1e-3)
    v_span = max(v_max - v_min, 1e-3)
    d_span = max(d_max - d_min, 1e-3)

    if fixed_px_mm is not None and fixed_px_mm > 0.0:
        px_mm = float(fixed_px_mm)
    else:
        # Choose pixel scale around target_px_mm, clamped to [min_dim, max_dim] px on longest side
        px_mm = max(target_px_mm, max(u_span, v_span) / float(max_dim))
        px_mm = min(px_mm, max(u_span, v_span) / float(min_dim))
    pad = 2
    w_px = max(16, int(math.ceil(u_span / px_mm)) + 2 * pad)
    h_px = max(16, int(math.ceil(v_span / px_mm)) + 2 * pad)

    uvd = np.column_stack([u_all, v_all, d_all])
    tris = uvd[vis_faces]
    tris = _subdivide_large_tris(tris, max_edge_mm=max(2.0, px_mm * 4.0))

    # Back-to-front painter's sort so the front-most surface (largest depth) wins
    d_avg = tris[:, :, 2].mean(axis=1)
    order = np.argsort(d_avg)
    tris_o = tris[order]
    d_o = d_avg[order]

    px_u = np.rint((tris_o[:, :, 0] - u_min) / px_mm).astype(np.int32) + pad
    px_v = np.rint((v_max - tris_o[:, :, 1]) / px_mm).astype(np.int32) + pad
    pts = np.stack([px_u, px_v], axis=-1)

    q_vals = np.clip(np.rint((d_o - d_min) / d_span * 65534.0).astype(np.int32) + 1, 1, 65535)
    hi_b = (q_vals >> 8).tolist()
    lo_b = (q_vals & 0xFF).tolist()

    buf = np.zeros((h_px, w_px, 3), dtype=np.uint8)
    fill = cv2.fillConvexPoly
    for i in range(len(pts)):
        fill(buf, pts[i], (hi_b[i], lo_b[i], 255))

    valid = buf[:, :, 2] == 255
    if int(valid.sum()) < 25:
        return None
    q_img = (buf[:, :, 0].astype(np.float64) * 256.0) + buf[:, :, 1].astype(np.float64)
    depth = d_min + (q_img - 1.0) / 65534.0 * d_span

    # Build canonical u, v coordinate grids
    jj, ii = np.meshgrid(np.arange(w_px, dtype=np.float64), np.arange(h_px, dtype=np.float64))
    u_grid = u_min + (jj - pad) * px_mm
    v_grid = v_max - (ii - pad) * px_mm

    return {
        "face": face_name,
        "u_axis": u_name,
        "v_axis": v_name,
        "u_min": u_min,
        "u_max": u_max,
        "v_min": v_min,
        "v_max": v_max,
        "pad": pad,
        "u_grid": u_grid,
        "v_grid": v_grid,
        "depth": depth,
        "valid": valid,
        "px_mm": px_mm,
        "d_max": d_max,
    }


def _fit_dominant_face_plane(
    u_grid: np.ndarray,
    v_grid: np.ndarray,
    depth: np.ndarray,
    valid: np.ndarray,
) -> Tuple[np.ndarray, float]:
    """Fit a robust plane D_ref(u, v) = a*u + b*v + c to the dominant outer wall of a face.

    Handles both flat faces and slanted top decks/bevels cleanly without being pulled into deep pockets.
    """
    ys, xs = np.nonzero(valid)
    u = u_grid[ys, xs]
    v = v_grid[ys, xs]
    d = depth[ys, xs]

    # Seed from the dominant shallow surface peak (mode of upper half of face depths, or top 75% quantile)
    # so deep pockets don't drag the initial plane downward, while raised bosses don't drag it upward.
    d_hi = float(np.percentile(d, 85))
    d_lo = float(np.percentile(d, 15))
    span = d_hi - d_lo
    if span > 1.2:
        # Histogram mode in 0.6 mm bins over valid depths (favors largest flat/slanted face area)
        n_bins = max(8, min(120, int(math.ceil((float(d.max()) - float(d.min())) / 0.6))))
        hist, edges = np.histogram(d, bins=n_bins)
        mode_idx = int(np.argmax(hist))
        mode_d = 0.5 * (edges[mode_idx] + edges[mode_idx + 1])
        # Initial inliers within ±2.5 mm of mode (or all points if slanted deck spans wider)
        inliers = np.abs(d - mode_d) <= 2.5
        if float(np.mean(inliers)) < 0.25:
            inliers = np.ones_like(d, dtype=bool)
    else:
        inliers = np.ones_like(d, dtype=bool)

    A = np.column_stack([u, v, np.ones_like(u)])
    coef = np.array([0.0, 0.0, float(np.median(d[inliers]))], dtype=np.float64)

    # 4 iterations of Huber/Cauchy IRLS to lock onto the dominant planar (possibly slanted) face
    weights = inliers.astype(np.float64)
    for _ in range(4):
        w_sum = float(np.sum(weights))
        if w_sum < 10.0:
            break
        Aw = A * weights[:, None]
        try:
            coef, _, _, _ = np.linalg.lstsq(Aw, d * weights, rcond=None)
        except np.linalg.LinAlgError:
            break
        resid = d - (A @ coef)
        # Tight 0.6 mm Cauchy scale cleanly rejects both pockets (< -0.8) and bosses (> +0.8)
        weights = 1.0 / (1.0 + (resid / 0.6) ** 2)

    ref_plane = coef[0] * u_grid + coef[1] * v_grid + coef[2]
    slope_deg = math.degrees(math.atan(math.hypot(float(coef[0]), float(coef[1]))))
    return ref_plane, slope_deg


def _compute_face_relief(
    u_grid: np.ndarray,
    v_grid: np.ndarray,
    depth: np.ndarray,
    valid: np.ndarray,
    interior: np.ndarray,
    *,
    allow_smooth_fallback: bool = False,
) -> Tuple[np.ndarray, float]:
    """Compute signed relief relative to the dominant planar face (with optional curved-face smooth baseline)."""
    ref_plane, slope_deg = _fit_dominant_face_plane(u_grid, v_grid, depth, interior)
    relief = depth - ref_plane
    if allow_smooth_fallback and int(interior.sum()) > 64:
        med_abs = float(np.median(np.abs(relief[interior])))
        if med_abs > 1.2:
            # Strongly curved face (e.g. cylinder/dome): subtract normalized Gaussian baseline to expose local relief
            h_px, w_px = depth.shape
            sigma = max(5.0, min(28.0, min(h_px, w_px) * 0.10))
            ksize = int(math.ceil(sigma * 3.0)) * 2 + 1
            vf = valid.astype(np.float32)
            df = np.where(valid, depth, 0.0).astype(np.float32)
            num = cv2.GaussianBlur(df, (ksize, ksize), sigma)
            den = cv2.GaussianBlur(vf, (ksize, ksize), sigma)
            baseline = num / np.maximum(den, 1e-5)
            relief = depth - baseline.astype(np.float64)
    return relief, slope_deg


def _extract_face_relief_features(
    mesh: trimesh.Trimesh,
    face_name: str,
    *,
    pocket_thresh_mm: float = -0.8,
    boss_thresh_mm: float = 0.8,
    min_area_mm2: float = 5.0,
    max_features: int = 8,
    fine_thresh_mm: float = 0.30,
    fine_min_area_mm2: float = 1.5,
    fine_max_features: int = 8,
) -> Dict[str, Any]:
    dm = _rasterize_face_depth_map(mesh, face_name)
    if dm is None:
        return {"face": face_name, "slope_deg": 0.0, "pockets": [], "bosses": [], "fine_details": []}

    valid = dm["valid"]
    px_mm = float(dm["px_mm"])
    px_area = px_mm * px_mm
    u_grid = dm["u_grid"]
    v_grid = dm["v_grid"]
    depth = dm["depth"]

    # Erode silhouette boundary by ~1 px to ignore edge-on rim quantization noise
    interior = binary_erosion(valid, iterations=1) if int(valid.sum()) > 100 else valid
    if int(interior.sum()) < 20:
        interior = valid

    relief, slope_deg = _compute_face_relief(u_grid, v_grid, depth, valid, interior)

    def _collect(
        mask: np.ndarray,
        kind: str,
        *,
        is_recess: bool,
        thresh_mm: float,
        area_min: float,
        limit: Optional[int],
        exclude_overlap_mask: Optional[np.ndarray] = None,
        min_px_extent: int = 1,
    ) -> Tuple[List[Dict[str, Any]], np.ndarray]:
        labeled, n_comp = nd_label(mask)
        candidates: List[Tuple[float, int, Dict[str, Any]]] = []
        for cid in range(1, n_comp + 1):
            cmask = labeled == cid
            if exclude_overlap_mask is not None and np.any(cmask & exclude_overlap_mask):
                continue
            if min_px_extent > 1:
                cys, cxs = np.nonzero(cmask)
                if (int(cys.max()) - int(cys.min()) + 1) < min_px_extent or (
                    int(cxs.max()) - int(cxs.min()) + 1
                ) < min_px_extent:
                    continue
            n_px = int(cmask.sum())
            area = n_px * px_area
            if area < area_min:
                continue
            cu = u_grid[cmask]
            cv = v_grid[cmask]
            cd = relief[cmask]
            depth_mm = float(np.percentile(cd, 15)) if is_recess else float(np.percentile(cd, 85))
            if is_recess and depth_mm > thresh_mm:
                continue
            if not is_recess and depth_mm < thresh_mm:
                continue
            score = abs(depth_mm) * math.sqrt(area)
            candidates.append((
                score,
                cid,
                {
                    "kind": kind,
                    "face": face_name,
                    "u_axis": dm["u_axis"],
                    "v_axis": dm["v_axis"],
                    "u0": round(float(cu.min()), 1),
                    "u1": round(float(cu.max()), 1),
                    "v0": round(float(cv.min()), 1),
                    "v1": round(float(cv.max()), 1),
                    "depth_mm": round(depth_mm, 2),
                    "area_mm2": round(area, 1),
                },
            ))
        candidates.sort(key=lambda item: item[0], reverse=True)
        if limit is not None:
            candidates = candidates[:limit]
        matched_mask = np.zeros_like(mask, dtype=bool)
        for _, cid, _ in candidates:
            matched_mask |= labeled == cid
        return [feat for _, _, feat in candidates], matched_mask

    # Tier 1: structural pockets (<= -0.8 mm, >= 5.0 mm2) and bosses (>= +0.8 mm, >= 5.0 mm2)
    pockets, struct_pocket_mask = _collect(
        interior & (relief < pocket_thresh_mm),
        "pocket",
        is_recess=True,
        thresh_mm=pocket_thresh_mm,
        area_min=min_area_mm2,
        limit=max_features,
    )
    bosses, struct_boss_mask = _collect(
        interior & (relief > boss_thresh_mm),
        "boss",
        is_recess=False,
        thresh_mm=boss_thresh_mm,
        area_min=min_area_mm2,
        limit=max_features,
    )

    # Tier 2: fine-detail recesses & embossings (>= 0.30 mm, >= 1.5 mm2), excluding matched structural features
    fine_recesses, _ = _collect(
        interior & (relief <= -fine_thresh_mm),
        "fine_recess",
        is_recess=True,
        thresh_mm=-fine_thresh_mm,
        area_min=fine_min_area_mm2,
        limit=None,
        exclude_overlap_mask=struct_pocket_mask,
        min_px_extent=2,
    )
    fine_embosses, _ = _collect(
        interior & (relief >= fine_thresh_mm),
        "fine_emboss",
        is_recess=False,
        thresh_mm=fine_thresh_mm,
        area_min=fine_min_area_mm2,
        limit=None,
        exclude_overlap_mask=struct_boss_mask,
        min_px_extent=2,
    )
    fine_details = fine_recesses + fine_embosses
    fine_details.sort(key=lambda f: abs(float(f["depth_mm"])) * math.sqrt(max(float(f["area_mm2"]), 0.0)), reverse=True)
    fine_details = fine_details[:fine_max_features]

    return {
        "face": face_name,
        "u_axis": dm["u_axis"],
        "v_axis": dm["v_axis"],
        "slope_deg": round(slope_deg, 1),
        "pockets": pockets,
        "bosses": bosses,
        "fine_details": fine_details,
    }


def extract_detail_features(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    """Extract canonical-frame detail features: dominant planes, stepped Z transitions, and 6-face relief pockets/bosses."""
    planes = _extract_dominant_planes(mesh)
    z_transitions = _extract_z_transitions(mesh)
    face_reliefs: Dict[str, Dict[str, Any]] = {}
    for face in FACE_ORDER:
        face_reliefs[face] = _extract_face_relief_features(mesh, face)
    return {
        "dominant_planes": planes,
        "z_transitions": z_transitions,
        "face_reliefs": face_reliefs,
    }


def format_detail_features(details: Dict[str, Any]) -> str:
    """Render `extract_detail_features()` into compact, actionable text for CAD prompts."""
    lines: List[str] = []
    planes = details.get("dominant_planes") or []
    slanted = [p for p in planes if 5.0 < float(p.get("tilt_from_z_deg", 0.0)) < 85.0]
    if planes:
        lines.append("- Dominant planar faces (canonical frame):")
        for p in planes[:8]:
            b = p["bounds_mm"]
            lines.append(
                f"  - {p['orientation']}: {p['area_mm2']:.0f} mm2 ({p['area_fraction'] * 100:.1f}%), "
                f"X {b['x'][0]:.1f}..{b['x'][1]:.1f}, Y {b['y'][0]:.1f}..{b['y'][1]:.1f}, Z {b['z'][0]:.1f}..{b['z'][1]:.1f}"
            )
    if slanted:
        lines.append(
            f"  - Note: {len(slanted)} slanted/beveled plane(s) detected — preserve exact tilt angles rather than flattening to 90°."
        )

    transitions = details.get("z_transitions") or []
    if transitions:
        lines.append("- Stepped Z-profile transitions:")
        for tr in transitions[:6]:
            lines.append(
                f"  - Z {tr['z_from_mm']:.1f}->{tr['z_to_mm']:.1f} mm ({tr['kind']}): "
                f"X span {tr['x_span_before_mm']:.1f}->{tr['x_span_after_mm']:.1f}, "
                f"Y span {tr['y_span_before_mm']:.1f}->{tr['y_span_after_mm']:.1f}, "
                f"loops {tr['loops_before']}->{tr['loops_after']}"
            )

    reliefs = details.get("face_reliefs") or {}
    face_lines: List[str] = []
    for face in FACE_ORDER:
        fd = reliefs.get(face) or {}
        pockets = fd.get("pockets") or []
        bosses = fd.get("bosses") or []
        fine_details = fd.get("fine_details") or []
        if not pockets and not bosses and not fine_details:
            continue
        slope_note = f" (face slope {fd['slope_deg']:.1f}°)" if float(fd.get("slope_deg", 0.0)) >= 4.0 else ""
        face_dir = VIEWS_6[face][3]
        face_lines.append(f"  - {face} ({face_dir}){slope_note}:")
        for feat in pockets:
            face_lines.append(
                f"    - pocket: {feat['u_axis']} {feat['u0']:.1f}..{feat['u1']:.1f}, "
                f"{feat['v_axis']} {feat['v0']:.1f}..{feat['v1']:.1f}, depth {feat['depth_mm']:.1f} mm "
                f"(area {feat['area_mm2']:.0f} mm2)"
            )
        for feat in bosses:
            face_lines.append(
                f"    - boss: {feat['u_axis']} {feat['u0']:.1f}..{feat['u1']:.1f}, "
                f"{feat['v_axis']} {feat['v0']:.1f}..{feat['v1']:.1f}, height +{feat['depth_mm']:.1f} mm "
                f"(area {feat['area_mm2']:.0f} mm2)"
            )
        for feat in fine_details:
            if feat["kind"] == "fine_recess":
                face_lines.append(
                    f"    - fine_recess: {feat['u_axis']} {feat['u0']:.1f}..{feat['u1']:.1f}, "
                    f"{feat['v_axis']} {feat['v0']:.1f}..{feat['v1']:.1f}, depth {feat['depth_mm']:.2f} mm "
                    f"(area {feat['area_mm2']:.1f} mm2)"
                )
            else:
                face_lines.append(
                    f"    - fine_emboss: {feat['u_axis']} {feat['u0']:.1f}..{feat['u1']:.1f}, "
                    f"{feat['v_axis']} {feat['v0']:.1f}..{feat['v1']:.1f}, height +{feat['depth_mm']:.2f} mm "
                    f"(area {feat['area_mm2']:.1f} mm2)"
                )
    if face_lines:
        lines.append(
            "- Surface relief by face (structural: >= 0.8 mm, >= 5 mm2; "
            "fine detail: >= 0.30 mm, >= 1.5 mm2 — slots, cutouts, bezels, ribs, text):"
        )
        lines.extend(face_lines)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 3. 6-View x 3-Row SCAN / YOUR CAD / SIGNED ERROR Renderer with Cavity Shading
# ---------------------------------------------------------------------------

def _nice_step(span: float) -> float:
    raw = max(span, 1e-6) / 6.0
    base = 10.0 ** math.floor(math.log10(raw))
    return next((base * m for m in (1.0, 2.0, 5.0) if base * m >= raw), base * 10.0)


def _ticks(half_span: float, centre: float, step: float) -> List[float]:
    first = math.ceil((centre - half_span) / step)
    last = math.floor((centre + half_span) / step)
    return [i * step for i in range(first, last + 1)]


def _draw_panel_grid(
    draw: ImageDraw.ImageDraw,
    box: Tuple[int, int, int, int],
    centre: Tuple[float, float],
    signs: Tuple[float, float],
    px_per_mm: float,
    step: float,
) -> None:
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


def _signed_error_to_rgb(err_mm: np.ndarray, tol_mm: float = 0.5, sat_mm: float = 3.0) -> np.ndarray:
    """Diverging heatmap: Blue = CAD missing (< -tol), Green = within ±tol, Red = CAD excess (> +tol)."""
    e = np.asarray(err_mm, dtype=np.float64)
    rgb = np.empty((len(e), 3), dtype=np.float64)
    green = np.array([46.0, 204.0, 113.0])
    cyan = np.array([56.0, 189.0, 248.0])
    blue = np.array([37.0, 99.0, 235.0])
    amber = np.array([245.0, 158.0, 11.0])
    red = np.array([239.0, 68.0, 68.0])

    rgb[:] = green
    denom = max(sat_mm - tol_mm, 1e-6)

    # Negative (CAD missing -> Green -> Cyan -> Blue)
    neg = e < -tol_mm
    if np.any(neg):
        t = np.clip((-e[neg] - tol_mm) / denom, 0.0, 1.0)
        lo = t < 0.45
        c_neg = np.empty((int(neg.sum()), 3), dtype=np.float64)
        if np.any(lo):
            s = (t[lo] / 0.45)[:, None]
            c_neg[lo] = green * (1.0 - s) + cyan * s
        if np.any(~lo):
            s = ((t[~lo] - 0.45) / 0.55)[:, None]
            c_neg[~lo] = cyan * (1.0 - s) + blue * s
        rgb[neg] = c_neg

    # Positive (CAD excess -> Green -> Amber -> Red)
    pos = e > tol_mm
    if np.any(pos):
        t = np.clip((e[pos] - tol_mm) / denom, 0.0, 1.0)
        lo = t < 0.45
        c_pos = np.empty((int(pos.sum()), 3), dtype=np.float64)
        if np.any(lo):
            s = (t[lo] / 0.45)[:, None]
            c_pos[lo] = green * (1.0 - s) + amber * s
        if np.any(~lo):
            s = ((t[~lo] - 0.45) / 0.55)[:, None]
            c_pos[~lo] = amber * (1.0 - s) + red * s
        rgb[pos] = c_pos

    return rgb


def _select_faces(mesh: trimesh.Trimesh, max_faces: int) -> np.ndarray:
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(faces) <= max_faces:
        return faces
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    top_idx = np.argpartition(areas, -max_faces)[-max_faces:]
    return faces[top_idx]


def _render_shaded_panel(
    canvas: np.ndarray,
    tris_list: Sequence[Tuple[np.ndarray, np.ndarray, np.ndarray]],
    box: Tuple[int, int, int, int],
    size: float,
    *,
    cavity_strength: float = 0.0,
) -> None:
    """Painter-sort triangles into `canvas` with optional screen-space z-buffer cavity/crease shading."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    if w <= 2 or h <= 2 or not tris_list:
        return

    all_t = np.concatenate([t for t, _, _ in tris_list if len(t)], axis=0)
    all_c = np.concatenate([c for t, c, _ in tris_list if len(t)], axis=0)
    all_b = np.concatenate([b for t, _, b in tris_list if len(t)], axis=0)
    if len(all_t) == 0:
        return

    z_avg = all_t[:, :, 2].mean(axis=1)
    order = np.argsort(z_avg + all_b)
    t_o = all_t[order]
    c_o = np.clip(all_c[order], 0, 255).astype(np.uint8)
    z_o = z_avg[order]

    cx, cy = w * 0.5, h * 0.5
    px_scale = min(w, h) * 0.80 / max(size, 1e-3)
    pts_x = np.rint(cx + t_o[:, :, 0] * px_scale).astype(np.int32)
    pts_y = np.rint(cy - t_o[:, :, 1] * px_scale).astype(np.int32)
    pts = np.stack([pts_x, pts_y], axis=-1)

    roi = canvas[y0:y1, x0:x1].copy()
    fill = cv2.fillConvexPoly
    col_list = c_o.tolist()

    if cavity_strength > 0.0:
        z_min = float(z_o.min())
        z_span = max(float(z_o.max()) - z_min, 1e-3)
        q_vals = np.clip(np.rint((z_o - z_min) / z_span * 65534.0).astype(np.int32) + 1, 1, 65535)
        hi_b = (q_vals >> 8).tolist()
        lo_b = (q_vals & 0xFF).tolist()
        dbuf = np.zeros((h, w, 3), dtype=np.uint8)
        for i in range(len(pts)):
            c = col_list[i]
            fill(roi, pts[i], (c[0], c[1], c[2]))
            fill(dbuf, pts[i], (hi_b[i], lo_b[i], 255))

        valid = (dbuf[:, :, 2] == 255).astype(np.float32)
        if float(valid.sum()) > 16.0:
            z_norm = ((dbuf[:, :, 0].astype(np.float32) * 256.0 + dbuf[:, :, 1].astype(np.float32)) / 65535.0) * valid
            num = cv2.GaussianBlur(z_norm, (11, 11), 3.0)
            den = cv2.GaussianBlur(valid, (11, 11), 3.0)
            z_local = num / np.maximum(den, 1e-5)
            diff_mm = (z_norm - z_local) * float(z_span)
            # Darken recesses/grooves/bezels, subtly brighten raised ridges
            cavity = 1.0 + np.clip(diff_mm * float(cavity_strength), -0.48, 0.22)
            # Subtle depth-discontinuity crease accent inside valid interior
            gx = cv2.Sobel(z_norm, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(z_norm, cv2.CV_32F, 0, 1, ksize=3)
            grad_mm = np.hypot(gx, gy) * float(z_span)
            interior = binary_erosion(valid > 0.5, iterations=1)
            crease = np.where(interior, np.clip(grad_mm * 0.045, 0.0, 0.22), 0.0)
            factor = np.clip(cavity - crease, 0.42, 1.22)
            vmask = valid > 0.5
            roi_f = roi.astype(np.float32)
            roi_f[vmask] *= factor[vmask, None]
            roi = np.clip(roi_f, 0, 255).astype(np.uint8)
    else:
        for i in range(len(pts)):
            c = col_list[i]
            fill(roi, pts[i], (c[0], c[1], c[2]))

    canvas[y0:y1, x0:x1] = roi


def _project_mesh_colors(
    verts_c: np.ndarray,
    faces: np.ndarray,
    rot: np.ndarray,
    base_rgb: np.ndarray,
    *,
    strong_normal: bool = False,
    flat_shade_mix: Tuple[float, float] = (0.34, 0.66),
    z_bias_arr: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    if len(faces) == 0:
        empty_t = np.zeros((0, 3, 3), dtype=np.float64)
        empty_c = np.zeros((0, 3), dtype=np.float64)
        empty_b = np.zeros((0,), dtype=np.float64)
        return empty_t, empty_c, empty_b

    verts = verts_c @ rot.T
    tris = verts[faces]
    fn = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    fn_len = np.linalg.norm(fn, axis=1, keepdims=True)
    valid = fn_len[:, 0] > 1e-12
    tris = tris[valid]
    fn = fn[valid] / fn_len[valid]
    if base_rgb.ndim == 1:
        rgb = np.broadcast_to(base_rgb.astype(np.float64), (len(tris), 3))
    else:
        rgb = base_rgb[valid].astype(np.float64)

    if strong_normal:
        # Two-light raking + key setup to expose shallow bezels, buttons, louvers & slanted faces
        l_key = np.array([0.38, 0.52, 0.76], dtype=np.float64)
        l_key /= np.linalg.norm(l_key)
        l_rim = np.array([-0.62, -0.24, 0.74], dtype=np.float64)
        l_rim /= np.linalg.norm(l_rim)
        nd_key = np.maximum(0.0, fn @ l_key)
        nd_rim = np.maximum(0.0, fn @ l_rim)
        nd_back = np.abs(fn @ l_key)
        # Preserve visibility even if winding flips on open scan patches while keeping strong directional contrast
        shade = np.clip(0.18 + 0.62 * np.maximum(nd_key, 0.45 * nd_back) + 0.24 * nd_rim, 0.20, 1.05)
    else:
        light = np.array([0.35, 0.45, 0.82], dtype=np.float64)
        light /= np.linalg.norm(light)
        base_f, diff_f = flat_shade_mix
        shade = np.clip(base_f + diff_f * np.abs(fn @ light), 0.25, 1.0)

    cols = rgb * shade[:, None]
    if z_bias_arr is None:
        bias = np.zeros(len(tris), dtype=np.float64)
    else:
        bias = z_bias_arr[valid]
    return tris, cols, bias


def _draw_colorbar_legend(img: Image.Image, y0: int, height: int, tol_mm: float = 0.5, sat_mm: float = 3.0) -> None:
    """Draw a horizontal Blue -> Green (±0.5 mm) -> Red signed-error color-bar legend at bottom of the sheet."""
    w = img.width
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, y0, w - 1, y0 + height - 1), fill=_PANEL, outline=_LINE)

    bar_w = min(560, w - 480)
    bar_x0 = (w - bar_w) // 2
    bar_y0 = y0 + 10
    bar_h = 16
    vals = np.linspace(-sat_mm, sat_mm, bar_w)
    cols = _signed_error_to_rgb(vals, tol_mm=tol_mm, sat_mm=sat_mm).astype(np.uint8)
    for dx in range(bar_w):
        c = (int(cols[dx, 0]), int(cols[dx, 1]), int(cols[dx, 2]))
        draw.line([(bar_x0 + dx, bar_y0), (bar_x0 + dx, bar_y0 + bar_h)], fill=c)
    draw.rectangle((bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + bar_h), outline=_LINE)

    # Labels
    draw.text((20, y0 + 15), "SIGNED ERROR LEGEND:", fill=_TEXT)
    draw.text((bar_x0 - 200, y0 + 12), f"Blue = CAD missing (-{sat_mm:.0f} mm)", fill=(125, 211, 252))
    draw.text((bar_x0 + bar_w // 2 - 58, bar_y0 + bar_h + 4), f"Green = ±{tol_mm:.1f} mm OK", fill=(134, 239, 172))
    draw.text((bar_x0 + bar_w + 14, y0 + 12), f"Red = CAD excess (+{sat_mm:.0f} mm)", fill=(252, 165, 165))


def _subdivide_large_tris_3d(tris_3d: np.ndarray, max_edge_mm: float = 3.5, max_passes: int = 4) -> np.ndarray:
    """Subdivide large 3D triangles (e.g. 2-triangle CAD box walls) so Row 2 signed-error patches stay crisp."""
    tris = tris_3d
    for _ in range(max_passes):
        if len(tris) == 0 or len(tris) > 36_000:
            break
        e01 = np.linalg.norm(tris[:, 1] - tris[:, 0], axis=1)
        e12 = np.linalg.norm(tris[:, 2] - tris[:, 1], axis=1)
        e20 = np.linalg.norm(tris[:, 0] - tris[:, 2], axis=1)
        big = np.maximum(np.maximum(e01, e12), e20) > max_edge_mm
        if not np.any(big):
            break
        small = tris[~big]
        b = tris[big]
        v0, v1, v2 = b[:, 0], b[:, 1], b[:, 2]
        m01 = 0.5 * (v0 + v1)
        m12 = 0.5 * (v1 + v2)
        m20 = 0.5 * (v2 + v0)
        sub = np.concatenate([
            np.stack([v0, m01, m20], axis=1),
            np.stack([m01, v1, m12], axis=1),
            np.stack([m20, m12, v2], axis=1),
            np.stack([m01, m12, m20], axis=1),
        ], axis=0)
        tris = np.concatenate([small, sub], axis=0) if len(small) else sub
    return tris


def _project_tris_colors(
    tris_c: np.ndarray,
    rot: np.ndarray,
    base_rgb: np.ndarray,
    *,
    flat_shade_mix: Tuple[float, float] = (0.68, 0.32),
    z_bias_arr: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    if len(tris_c) == 0:
        return (
            np.zeros((0, 3, 3), dtype=np.float64),
            np.zeros((0, 3), dtype=np.float64),
            np.zeros((0,), dtype=np.float64),
        )
    tris = tris_c @ rot.T
    fn = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    fn_len = np.linalg.norm(fn, axis=1, keepdims=True)
    valid = fn_len[:, 0] > 1e-12
    tris = tris[valid]
    fn = fn[valid] / fn_len[valid]
    rgb = base_rgb[valid].astype(np.float64) if base_rgb.ndim > 1 else np.broadcast_to(base_rgb.astype(np.float64), (len(tris), 3))
    light = np.array([0.35, 0.45, 0.82], dtype=np.float64)
    light /= np.linalg.norm(light)
    base_f, diff_f = flat_shade_mix
    shade = np.clip(base_f + diff_f * np.abs(fn @ light), 0.25, 1.0)
    bias = np.zeros(len(tris), dtype=np.float64) if z_bias_arr is None else z_bias_arr[valid]
    return tris, rgb * shade[:, None], bias


def render_scan_vs_cad_6x3(
    scan: trimesh.Trimesh,
    cad: trimesh.Trimesh,
    out_png: Path,
    *,
    cell: int = 340,
    tol_mm: float = 0.5,
    sat_mm: float = 3.0,
    scan_path: Optional[str | Path] = None,
    cad_path: Optional[str | Path] = None,
    write_camera_sidecar: bool = True,
) -> Path:
    """Render 6 views (front, right, back, left, top, bottom) x 3 rows (SCAN, YOUR CAD, SIGNED ERROR + legend)."""
    bounds = np.asarray(scan.bounds, dtype=np.float64)
    centre = bounds.mean(axis=0)
    size = float(max(np.max(scan.extents), np.max(cad.extents))) * 1.05

    scan_faces = _select_faces(scan, 45_000)
    cad_faces = _select_faces(cad, 45_000)
    scan_vc = np.asarray(scan.vertices, dtype=np.float64) - centre
    cad_vc = np.asarray(cad.vertices, dtype=np.float64) - centre

    # Subdivide large CAD/scan triangles for Row 2 so localized pockets/bosses don't tint entire coarse walls
    edge_cap = max(2.5, size / 22.0)
    scan_err_tris = _subdivide_large_tris_3d(np.asarray(scan.vertices, dtype=np.float64)[scan_faces], max_edge_mm=edge_cap)
    cad_err_tris = _subdivide_large_tris_3d(np.asarray(cad.vertices, dtype=np.float64)[cad_faces], max_edge_mm=edge_cap)
    scan_err_tris_c = scan_err_tris - centre
    cad_err_tris_c = cad_err_tris - centre

    # Precompute signed surface error per subdivided face centroid for Row 2 heatmap
    rng = np.random.default_rng(11)
    scan_spts, scan_sfi = _fast_sample_surface(scan, 10_000, rng)
    cad_spts, cad_sfi = _fast_sample_surface(cad, 10_000, rng)
    cad_tree = cKDTree(cad_spts)
    scan_tree = cKDTree(scan_spts)

    scan_tri_centers = scan_err_tris.mean(axis=1)
    cad_tri_centers = cad_err_tris.mean(axis=1)

    d_scan_to_cad = _surface_to_mesh_distances(
        scan_tri_centers, cad_spts, cad_sfi, cad.triangles, k_candidates=3, tree=cad_tree
    )
    d_cad_to_scan = _surface_to_mesh_distances(
        cad_tri_centers, scan_spts, scan_sfi, scan.triangles, k_candidates=3, tree=scan_tree
    )
    # Negative = CAD missing scan material (Blue); Positive = CAD excess material (Red)
    scan_err_rgb = _signed_error_to_rgb(-d_scan_to_cad, tol_mm=tol_mm, sat_mm=sat_mm)
    cad_err_rgb = _signed_error_to_rgb(+d_cad_to_scan, tol_mm=tol_mm, sat_mm=sat_mm)
    # Slight tie-break bias so larger actual errors win over coplanar surfaces
    scan_err_bias = np.minimum(d_scan_to_cad, sat_mm) * (1e-4 * size)
    cad_err_bias = np.minimum(d_cad_to_scan, sat_mm) * (1e-4 * size)

    legend_h = 48
    img = Image.new("RGB", (cell * len(RENDER_VIEW_ORDER), cell * 3 + legend_h), _BG)
    row_titles = ("SCAN", "YOUR CAD", "SIGNED ERROR")

    # Draw panel backgrounds, titles, and mm grids first, then rasterize into numpy canvas
    panel_inners: Dict[Tuple[int, int], Tuple[int, int, int, int]] = {}
    draw = ImageDraw.Draw(img)
    for row, rname in enumerate(row_titles):
        for col, view in enumerate(RENDER_VIEW_ORDER):
            rot, right_lbl, up_lbl, _ = VIEWS_6[view]
            x0, y0 = col * cell + 3, row * cell + 3
            x1, y1 = (col + 1) * cell - 3, (row + 1) * cell - 3
            draw.rectangle((x0, y0, x1, y1), fill=_PANEL, outline=_LINE)
            draw.text((x0 + 8, y0 + 6), f"{rname}: {view}  ({right_lbl}/{up_lbl})", fill=_TEXT)
            inner = (x0 + 6, y0 + 24, x1 - 6, y1 - 6)
            panel_inners[(row, col)] = inner
            px_per_mm = min(inner[2] - inner[0], inner[3] - inner[1]) * 0.80 / max(size, 1e-3)
            axes = [int(np.argmax(np.abs(rot[i]))) for i in (0, 1)]
            _draw_panel_grid(
                draw,
                inner,
                (float(centre[axes[0]]), float(centre[axes[1]])),
                (float(rot[0][axes[0]]), float(rot[1][axes[1]])),
                px_per_mm,
                _nice_step(size),
            )

    canvas = np.array(img, dtype=np.uint8)
    scan_rgb_arr = np.asarray(_SCAN_RGB, dtype=np.float64)
    cad_rgb_arr = np.asarray(_CAD_RGB, dtype=np.float64)

    for col, view in enumerate(RENDER_VIEW_ORDER):
        rot = VIEWS_6[view][0]
        # Row 0: SCAN with stronger cavity + normal shading
        t_s, c_s, b_s = _project_mesh_colors(scan_vc, scan_faces, rot, scan_rgb_arr, strong_normal=True)
        _render_shaded_panel(canvas, [(t_s, c_s, b_s)], panel_inners[(0, col)], size, cavity_strength=0.14)

        # Row 1: YOUR CAD with crisp shading + mild cavity
        t_c, c_c, b_c = _project_mesh_colors(cad_vc, cad_faces, rot, cad_rgb_arr, strong_normal=True)
        _render_shaded_panel(canvas, [(t_c, c_c, b_c)], panel_inners[(1, col)], size, cavity_strength=0.08)

        # Row 2: SIGNED ERROR heatmap (both subdivided meshes z-sorted together)
        t_se, c_se, b_se = _project_tris_colors(
            scan_err_tris_c, rot, scan_err_rgb, flat_shade_mix=(0.68, 0.32), z_bias_arr=scan_err_bias
        )
        t_ce, c_ce, b_ce = _project_tris_colors(
            cad_err_tris_c, rot, cad_err_rgb, flat_shade_mix=(0.68, 0.32), z_bias_arr=cad_err_bias
        )
        _render_shaded_panel(canvas, [(t_se, c_se, b_se), (t_ce, c_ce, b_ce)], panel_inners[(2, col)], size, cavity_strength=0.0)

    out_p = Path(out_png).expanduser()
    if out_p.is_symlink():
        raise ValueError(f"Refusing to overwrite symlinked output PNG: {out_p.name}")
    out_img = Image.fromarray(canvas)
    _draw_colorbar_legend(out_img, cell * 3, legend_h, tol_mm=tol_mm, sat_mm=sat_mm)
    out_img.save(out_p, format="PNG")

    if write_camera_sidecar and (scan_path is not None or cad_path is not None):
        import sys as _sys

        try:
            from meshkit.sheet_camera import sidecar_path as _sidecar_path
            from meshkit.sheet_camera import write_sidecar as _write_sheet_sidecar
        except ImportError:
            _mk_src = Path(__file__).resolve().parent.parent / "tools" / "meshkit" / "src"
            if _mk_src.is_dir() and str(_mk_src) not in _sys.path:
                _sys.path.insert(0, str(_mk_src))
            from meshkit.sheet_camera import sidecar_path as _sidecar_path
            from meshkit.sheet_camera import write_sidecar as _write_sheet_sidecar

        sc_p = _sidecar_path(out_p)
        if sc_p.is_symlink():
            raise ValueError(f"Refusing to overwrite symlinked camera sidecar: {sc_p.name}")

        try:
            meshes_map: Dict[str, Any] = {}
            if scan_path is not None:
                raw_sp = Path(scan_path).expanduser()
                if not raw_sp.is_symlink():
                    sp = raw_sp.resolve()
                    if sp.is_file():
                        meshes_map["scan"] = str(sp)
            if cad_path is not None:
                raw_cp = Path(cad_path).expanduser()
                if not raw_cp.is_symlink():
                    cp = raw_cp.resolve()
                    if cp.is_file():
                        meshes_map["cad"] = str(cp)

            if meshes_map:
                cam_dist = max(size, 1.0) * 3.0
                row_keys = ("scan", "cad", "signed_error")
                sidecar_panels: List[Dict[str, Any]] = []
                for row, rkey in enumerate(row_keys):
                    if row == 0:
                        shows = ["scan"] if "scan" in meshes_map else []
                    elif row == 1:
                        shows = ["cad"] if "cad" in meshes_map else []
                    else:
                        shows = [k for k in ("scan", "cad") if k in meshes_map]
                    for col, view in enumerate(RENDER_VIEW_ORDER):
                        rot = VIEWS_6[view][0]
                        inner = panel_inners[(row, col)]
                        iw = max(1, inner[2] - inner[0])
                        ih = max(1, inner[3] - inner[1])
                        px_scale = min(iw, ih) * 0.80 / max(size, 1e-3)
                        ortho_scale = float(max(iw, ih) / max(px_scale, 1e-9))
                        eye = centre + cam_dist * np.asarray(rot[2], dtype=np.float64)
                        sidecar_panels.append({
                            "name": f"{rkey}_{view}",
                            "box": [int(inner[0]), int(inner[1]), int(inner[2]), int(inner[3])],
                            "eye": eye.tolist(),
                            "target": centre.tolist(),
                            "ortho_scale": ortho_scale,
                            "shows": list(shows),
                        })
                _write_sheet_sidecar(out_p, out_img.size, meshes_map, sidecar_panels)
        except Exception:
            pass

    return out_p


# ---------------------------------------------------------------------------
# 4. Per-Face Deviation Breakdown (6 faces: P95 + worst missing / excess boxes)
# ---------------------------------------------------------------------------

def _assign_face_indices(normals: np.ndarray) -> np.ndarray:
    """Assign each normal vector to one of FACE_ORDER indices (0..5)."""
    # FACE_ORDER = ("front" -Y, "back" +Y, "left" -X, "right" +X, "top" +Z, "bottom" -Z)
    face_dirs = np.array([
        [0.0, -1.0, 0.0],
        [0.0, 1.0, 0.0],
        [-1.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, -1.0],
    ], dtype=np.float64)
    dots = normals @ face_dirs.T
    return np.argmax(dots, axis=1)


def _worst_face_boxes(
    pts: np.ndarray,
    dists: np.ndarray,
    face_name: str,
    *,
    grid_n: int = 6,
    thresh_mm: float = 0.4,
    min_pts: int = 6,
    limit: int = 3,
) -> List[Dict[str, Any]]:
    if len(pts) < min_pts:
        return []
    u_name, u_idx, u_sign, v_name, v_idx, v_sign, _ = _FACE_SPECS[face_name]
    u = pts[:, u_idx] * u_sign
    v = pts[:, v_idx] * v_sign
    u0_all, u1_all = float(u.min()), float(u.max())
    v0_all, v1_all = float(v.min()), float(v.max())
    u_span = max(u1_all - u0_all, 1e-6)
    v_span = max(v1_all - v0_all, 1e-6)

    iu = np.clip(((u - u0_all) / u_span * grid_n).astype(int), 0, grid_n - 1)
    iv = np.clip(((v - v0_all) / v_span * grid_n).astype(int), 0, grid_n - 1)
    cells = np.column_stack([iu, iv])
    found: List[Tuple[float, Dict[str, Any]]] = []
    for cell in np.unique(cells, axis=0):
        mask = (iu == cell[0]) & (iv == cell[1])
        if int(mask.sum()) < min_pts:
            continue
        med = float(np.median(dists[mask]))
        if med < thresh_mm:
            continue
        cu0 = u0_all + cell[0] * u_span / grid_n
        cu1 = u0_all + (cell[0] + 1) * u_span / grid_n
        cv0 = v0_all + cell[1] * v_span / grid_n
        cv1 = v0_all + (cell[1] + 1) * v_span / grid_n
        found.append((
            med,
            {
                "u_axis": u_name,
                "v_axis": v_name,
                "u0": round(cu0, 1),
                "u1": round(cu1, 1),
                "v0": round(cv0, 1),
                "v1": round(cv1, 1),
                "err_mm": round(med, 2),
                "max_mm": round(float(np.max(dists[mask])), 2),
            },
        ))
    found.sort(key=lambda item: item[0], reverse=True)
    return [box for _, box in found[:limit]]


def compute_per_face_deviation(
    scan: trimesh.Trimesh,
    cad: trimesh.Trimesh,
    *,
    sample_count: int = 8000,
    thresh_mm: float = 0.4,
    precomputed: Optional[Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = None,
    open_bottom_scan: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Compute P95, median, directional attribution, and worst missing/excess boxes for all 6 canonical faces."""
    if precomputed is not None:
        scan_pts, scan_fi, to_cad, cad_pts, cad_fi, to_scan = precomputed
    else:
        rng = np.random.default_rng(7)
        scan_pts, scan_fi = _fast_sample_surface(scan, sample_count, rng)
        cad_pts, cad_fi = _fast_sample_surface(cad, sample_count, rng)
        to_cad = _surface_to_mesh_distances(scan_pts, cad_pts, cad_fi, cad.triangles, tree=cKDTree(cad_pts))
        to_scan = _surface_to_mesh_distances(cad_pts, scan_pts, scan_fi, scan.triangles, tree=cKDTree(scan_pts))

    scan_fn = np.asarray(scan.face_normals, dtype=np.float64)[scan_fi]
    cad_fn = np.asarray(cad.face_normals, dtype=np.float64)[cad_fi]
    scan_faces_idx = _assign_face_indices(scan_fn)
    cad_faces_idx = _assign_face_indices(cad_fn)

    # Compute signed outward projections via KDTree so shifted flat walls distinguish
    # CAD proud (CAD sticks out beyond scan) vs missing/recessed (scan sticks out beyond CAD).
    signed_c2s = np.zeros(len(cad_pts), dtype=np.float64)
    signed_s2c = np.zeros(len(scan_pts), dtype=np.float64)
    if len(scan_pts) > 0 and len(cad_pts) > 0:
        _, nn_scan_idx = cKDTree(scan_pts).query(cad_pts, workers=1)
        _, nn_cad_idx = cKDTree(cad_pts).query(scan_pts, workers=1)
        signed_c2s = np.einsum("ij,ij->i", cad_pts - scan_pts[nn_scan_idx], cad_fn)
        signed_s2c = np.einsum("ij,ij->i", scan_pts - cad_pts[nn_cad_idx], scan_fn)

    result: Dict[str, Dict[str, Any]] = {}
    for f_idx, face in enumerate(FACE_ORDER):
        s_mask = scan_faces_idx == f_idx
        c_mask = cad_faces_idx == f_idx
        s_dists = to_cad[s_mask]
        c_dists = to_scan[c_mask]
        combined = np.concatenate([s_dists, c_dists]) if (len(s_dists) + len(c_dists)) > 0 else np.zeros(0)

        p95 = float(np.percentile(combined, 95)) if len(combined) else 0.0
        median_mm = float(np.median(combined)) if len(combined) else 0.0
        within_1mm_pct = float(np.mean(combined <= 1.0) * 100.0) if len(combined) else 100.0
        miss_p95 = float(np.percentile(s_dists, 95)) if len(s_dists) else 0.0
        exc_p95 = float(np.percentile(c_dists, 95)) if len(c_dists) else 0.0
        worst = float(np.max(combined)) if len(combined) else 0.0

        proud_n = int(np.sum((c_dists > 0.75) & (signed_c2s[c_mask] > 0.50)))
        missing_n = int(np.sum((s_dists > 0.75) & (signed_s2c[s_mask] > 0.50)))

        if p95 <= 0.50:
            dominant_issue = "aligned"
        elif face == "bottom" and open_bottom_scan and proud_n > max(int(missing_n * 1.4), 3):
            dominant_issue = "scan_occlusion_likely"
        elif proud_n > max(int(missing_n * 1.35), 3):
            dominant_issue = "cad_proud"
        elif missing_n > max(int(proud_n * 1.35), 3):
            dominant_issue = "cad_missing"
        elif exc_p95 > miss_p95 * 1.35 and exc_p95 > 0.75:
            dominant_issue = "cad_proud"
        elif miss_p95 > exc_p95 * 1.35 and miss_p95 > 0.75:
            dominant_issue = "cad_missing"
        else:
            dominant_issue = "mixed"

        result[face] = {
            "face": face,
            "direction": VIEWS_6[face][3],
            "p95_mm": round(p95, 2),
            "median_mm": round(median_mm, 2),
            "within_1mm_pct": round(within_1mm_pct, 1),
            "sample_count": int(len(combined)),
            "dominant_issue": dominant_issue,
            "missing_p95_mm": round(miss_p95, 2),
            "excess_p95_mm": round(exc_p95, 2),
            "max_mm": round(worst, 2),
            "worst_missing_boxes": _worst_face_boxes(
                scan_pts[s_mask], s_dists, face, grid_n=6, thresh_mm=thresh_mm
            ),
            "worst_excess_boxes": _worst_face_boxes(
                cad_pts[c_mask], c_dists, face, grid_n=6, thresh_mm=thresh_mm
            ),
        }
    return result


def format_per_face_deviation(per_face: Dict[str, Dict[str, Any]]) -> str:
    """Format per-face P95 and worst missing/excess boxes into concise markdown bullet lines."""
    lines = ["- Per-face deviation breakdown (all 6 faces):"]
    for face in FACE_ORDER:
        fd = per_face.get(face)
        if not fd:
            continue
        header = f"  - {face} ({fd['direction']}): P95 {fd['p95_mm']:.2f} mm (max {fd['max_mm']:.2f} mm)"
        details: List[str] = []
        for b in fd.get("worst_missing_boxes", [])[:2]:
            details.append(
                f"missing {b['u_axis']} {b['u0']:.1f}..{b['u1']:.1f}, {b['v_axis']} {b['v0']:.1f}..{b['v1']:.1f} ({b['err_mm']:.1f} mm)"
            )
        for b in fd.get("worst_excess_boxes", [])[:2]:
            details.append(
                f"excess {b['u_axis']} {b['u0']:.1f}..{b['u1']:.1f}, {b['v_axis']} {b['v0']:.1f}..{b['v1']:.1f} ({b['err_mm']:.1f} mm)"
            )
        if details:
            lines.append(header + " — " + "; ".join(details))
        else:
            lines.append(header)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 5. 6-Face Orthographic Signed-Relief Heatmap Sheet (Pure CPU, Zero GPU)
# ---------------------------------------------------------------------------

_RELIEF_PANEL_ORDER: Tuple[Tuple[str, str], ...] = (
    ("top", "Top +Z"),
    ("bottom", "Bottom -Z"),
    ("front", "Front -Y"),
    ("back", "Back +Y"),
    ("left", "Left -X"),
    ("right", "Right +X"),
)


def _relief_to_rgb(relief_mm: np.ndarray, clamp_mm: float = 2.5) -> np.ndarray:
    """Diverging signed-relief colormap clamped to [-clamp_mm, +clamp_mm].

    Blue = recess (negative), neutral light grey = flush (~0), orange/red = raised/emboss (positive).
    Uses a steeper low-amplitude ramp (0..0.6 mm) so fine slots, bezels, ribs, and text stand out clearly.
    """
    r = np.clip(np.asarray(relief_mm, dtype=np.float64), -clamp_mm, clamp_mm)
    orig_shape = r.shape
    flat = r.ravel()
    rgb = np.empty((len(flat), 3), dtype=np.float64)

    neutral = np.array([220.0, 226.0, 234.0])  # crisp neutral light grey for flush surfaces
    mid_blue = np.array([96.0, 165.0, 250.0])  # clearly visible blue around -0.6 mm fine recess
    deep_blue = np.array([29.0, 78.0, 216.0])  # saturated deep blue at -2.5 mm
    mid_orange = np.array([251.0, 146.0, 60.0])  # clearly visible orange around +0.6 mm fine emboss
    deep_red = np.array([220.0, 38.0, 38.0])  # saturated deep red at +2.5 mm

    rgb[:] = neutral
    knee = min(0.6, clamp_mm * 0.35)
    rest = max(clamp_mm - knee, 1e-6)

    neg = flat < 0.0
    if np.any(neg):
        a = -flat[neg]
        c_neg = np.empty((int(neg.sum()), 3), dtype=np.float64)
        lo = a <= knee
        if np.any(lo):
            s = (a[lo] / max(knee, 1e-6))[:, None]
            c_neg[lo] = neutral * (1.0 - s) + mid_blue * s
        if np.any(~lo):
            s = np.clip((a[~lo] - knee) / rest, 0.0, 1.0)[:, None]
            c_neg[~lo] = mid_blue * (1.0 - s) + deep_blue * s
        rgb[neg] = c_neg

    pos = flat > 0.0
    if np.any(pos):
        a = flat[pos]
        c_pos = np.empty((int(pos.sum()), 3), dtype=np.float64)
        lo = a <= knee
        if np.any(lo):
            s = (a[lo] / max(knee, 1e-6))[:, None]
            c_pos[lo] = neutral * (1.0 - s) + mid_orange * s
        if np.any(~lo):
            s = np.clip((a[~lo] - knee) / rest, 0.0, 1.0)[:, None]
            c_pos[~lo] = mid_orange * (1.0 - s) + deep_red * s
        rgb[pos] = c_pos

    return np.clip(np.rint(rgb), 0, 255).astype(np.uint8).reshape(orig_shape + (3,))


def _draw_relief_colorbar_legend(img: Image.Image, y0: int, height: int, clamp_mm: float = 2.5) -> None:
    """Draw a horizontal signed-relief colorbar legend (-2.5 mm recess .. 0 .. +2.5 mm emboss)."""
    w = img.width
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, y0, w - 1, y0 + height - 1), fill=_PANEL, outline=_LINE)

    bar_w = min(560, max(240, w - 520))
    bar_x0 = (w - bar_w) // 2
    bar_y0 = y0 + 10
    bar_h = 16
    vals = np.linspace(-clamp_mm, clamp_mm, bar_w)
    cols = _relief_to_rgb(vals, clamp_mm=clamp_mm)
    for dx in range(bar_w):
        c = (int(cols[dx, 0]), int(cols[dx, 1]), int(cols[dx, 2]))
        draw.line([(bar_x0 + dx, bar_y0), (bar_x0 + dx, bar_y0 + bar_h)], fill=c)
    draw.rectangle((bar_x0, bar_y0, bar_x0 + bar_w, bar_y0 + bar_h), outline=_LINE)
    # Center 0 tick
    mid_x = bar_x0 + bar_w // 2
    draw.line([(mid_x, bar_y0 - 2), (mid_x, bar_y0 + bar_h + 2)], fill=_TEXT)

    draw.text((18, y0 + 18), "SIGNED RELIEF (mm):", fill=_TEXT)
    draw.text((bar_x0 - 150, y0 + 12), f"-{clamp_mm:.1f} mm recess", fill=(147, 197, 253))
    draw.text((mid_x - 24, bar_y0 + bar_h + 5), "0 flush", fill=_TEXT)
    draw.text((bar_x0 + bar_w + 14, y0 + 12), f"+{clamp_mm:.1f} mm emboss", fill=(253, 186, 116))


def _load_mesh_for_relief(mesh_or_path: trimesh.Trimesh | str | Path) -> trimesh.Trimesh:
    """Load mesh in the canonical build frame via `backend.cad_vision.load_in_build_frame`."""
    if isinstance(mesh_or_path, trimesh.Trimesh):
        mesh = mesh_or_path.copy()
        if len(mesh.vertices) > 0:
            tf, _ = compute_canonical_build_transform(mesh)
            mesh.apply_transform(tf)
        return mesh
    from backend.cad_vision import load_in_build_frame

    return load_in_build_frame(mesh_or_path)


def render_face_relief_sheet(
    mesh_or_path: trimesh.Trimesh | str | Path,
    out_png: Path,
    *,
    cell: int = 500,
    clamp_mm: float = 2.5,
) -> Path:
    """Render a 3x2 orthographic 6-face signed-relief heatmap sheet (pure CPU, zero GPU).

    Panels: Top +Z, Bottom -Z, Front -Y, Back +Y, Left -X, Right +X.
    Colors show signed relief relative to each face's local dominant plane / smoothed baseline,
    clamped to [-clamp_mm, +clamp_mm] (blue = recess, neutral light grey = flush, orange/red = emboss).
    """
    mesh = _load_mesh_for_relief(mesh_or_path)
    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cols, rows = 3, 2
    legend_h = 56
    img = Image.new("RGB", (cell * cols, cell * rows + legend_h), _BG)
    draw = ImageDraw.Draw(img)

    has_verts = len(mesh.vertices) > 0
    verts = np.asarray(mesh.vertices, dtype=np.float64) if has_verts else np.zeros((0, 3), dtype=np.float64)

    panel_jobs: List[Tuple[str, Tuple[int, int, int, int], float, Tuple[float, float], Tuple[float, float], float]] = []
    for idx, (face, label) in enumerate(_RELIEF_PANEL_ORDER):
        col, row = idx % cols, idx // cols
        x0, y0 = col * cell + 3, row * cell + 3
        x1, y1 = (col + 1) * cell - 3, (row + 1) * cell - 3
        draw.rectangle((x0, y0, x1, y1), fill=_PANEL, outline=_LINE)
        inner = (x0 + 8, y0 + 26, x1 - 8, y1 - 8)

        rot, right_lbl, up_lbl, _ = VIEWS_6[face]
        u_name, u_idx, u_sign, v_name, v_idx, v_sign, _ = _FACE_SPECS[face]
        flip_u = float(rot[0, u_idx]) * u_sign < 0.0
        flip_v = float(rot[1, v_idx]) * v_sign < 0.0
        sign_u = -1.0 if flip_u else 1.0
        sign_v = -1.0 if flip_v else 1.0

        if not has_verts:
            draw.text((x0 + 10, y0 + 7), f"{label}   ({right_lbl}/{up_lbl})", fill=_TEXT)
            continue

        u_vals = verts[:, u_idx] * u_sign
        v_vals = verts[:, v_idx] * v_sign
        u_min, u_max = float(u_vals.min()), float(u_vals.max())
        v_min, v_max = float(v_vals.min()), float(v_vals.max())
        u_span = max(u_max - u_min, 1e-3)
        v_span = max(v_max - v_min, 1e-3)
        u_c = 0.5 * (u_min + u_max)
        v_c = 0.5 * (v_min + v_max)

        inner_w = max(16, inner[2] - inner[0])
        inner_h = max(16, inner[3] - inner[1])
        px_per_mm = min(inner_w, inner_h) * 0.82 / max(u_span, v_span)

        draw.text(
            (x0 + 10, y0 + 7),
            f"{label}  ({u_name} {u_span:.1f} x {v_name} {v_span:.1f} mm)  {right_lbl}/{up_lbl}",
            fill=_TEXT,
        )
        _draw_panel_grid(
            draw,
            inner,
            (u_c, v_c),
            (sign_u, sign_v),
            px_per_mm,
            _nice_step(max(u_span, v_span)),
        )
        panel_jobs.append((face, inner, px_per_mm, (u_c, v_c), (sign_u, sign_v), max(u_span, v_span)))

    canvas = np.array(img, dtype=np.uint8)
    for face, inner, px_per_mm, (u_c, v_c), (sign_u, sign_v), _ in panel_jobs:
        dm = _rasterize_face_depth_map(mesh, face, fixed_px_mm=1.0 / px_per_mm)
        if dm is None:
            continue
        valid = dm["valid"]
        u_grid = dm["u_grid"]
        v_grid = dm["v_grid"]
        depth = dm["depth"]

        interior = binary_erosion(valid, iterations=1) if int(valid.sum()) > 100 else valid
        if int(interior.sum()) < 20:
            interior = valid

        relief, _ = _compute_face_relief(
            u_grid, v_grid, depth, valid, interior, allow_smooth_fallback=True
        )
        rgb = _relief_to_rgb(relief, clamp_mm=clamp_mm)

        # Crisp subtle dark silhouette border so flush grey edges stand out against dark panel
        rim = valid & ~binary_erosion(valid, iterations=1)
        rgb[rim] = np.clip(rgb[rim].astype(np.int32) * 3 // 4, 0, 255).astype(np.uint8)

        if sign_u < 0.0:
            rgb = rgb[:, ::-1]
            valid = valid[:, ::-1]
            u_grid = u_grid[:, ::-1]
        if sign_v < 0.0:
            rgb = rgb[::-1, :]
            valid = valid[::-1, :]
            v_grid = v_grid[::-1, :]

        ix0, iy0, ix1, iy1 = inner
        mx, my = (ix0 + ix1) / 2.0, (iy0 + iy1) / 2.0
        dst_x0 = int(round(mx + sign_u * (float(u_grid[0, 0]) - u_c) * px_per_mm))
        dst_y0 = int(round(my - sign_v * (float(v_grid[0, 0]) - v_c) * px_per_mm))
        rh, rw = rgb.shape[:2]

        # Clip paste region cleanly to panel interior
        sx0 = max(0, ix0 - dst_x0)
        sy0 = max(0, iy0 - dst_y0)
        sx1 = min(rw, ix1 - dst_x0)
        sy1 = min(rh, iy1 - dst_y0)
        if sx1 <= sx0 or sy1 <= sy0:
            continue

        dx0, dy0 = dst_x0 + sx0, dst_y0 + sy0
        dx1, dy1 = dst_x0 + sx1, dst_y0 + sy1
        vmask = valid[sy0:sy1, sx0:sx1]
        roi = canvas[dy0:dy1, dx0:dx1]
        roi[vmask] = rgb[sy0:sy1, sx0:sx1][vmask]
        canvas[dy0:dy1, dx0:dx1] = roi

    out_img = Image.fromarray(canvas)
    _draw_relief_colorbar_legend(out_img, cell * rows, legend_h, clamp_mm=clamp_mm)
    out_img.save(out_path, format="PNG")
    return out_path
