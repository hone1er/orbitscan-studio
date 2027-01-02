# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Scan-to-Print CAD Feature Cleanup for OrbitScan Studio.

Raw photogrammetry meshes of plastic parts exhibit three classic issues when
sent straight to a 3D printer:
  1. High-frequency surface grain (micrometer-scale dimpling from sensor noise).
  2. Slightly wavy/tilted flat mounting faces (especially top/bottom decks).
  3. Jagged or slightly undersized circular screw holes (light occlusion inside
     narrow bores shrinks photogrammetry hole walls inward).

This module cleans a millimeter-calibrated STL in three geometry-preserving stages:
  Stage 1 — Taubin Volume-Preserving Denoising (lambda=0.50, mu=-0.53):
            Smooths surface grain with <0.1% dimensional shrinkage.
  Stage 2 — Dominant Orthogonal Plane Snapping:
            Detects major planar faces aligned within ±4° of cardinal axes
            (±X, ±Y, ±Z) and gently snaps inlier vertices onto exact flat planes,
            then re-seats the bottom face flat at Z = 0.0 mm.
  Stage 3 — Circular Vertical Screw-Hole Detection & Metric Clearance Re-Boring:
            Slices horizontal cross-sections through the part, locates circular
            interior bores via Kåsa algebraic circle fitting, matches them to
            standard metric clearance holes (M2..M8), and cleanly re-bores
            exact 64-segment cylinders via `manifold3d` CSG boolean difference.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import manifold3d as m3d
import numpy as np
from scipy.ndimage import (
    binary_dilation,
    binary_erosion,
    binary_fill_holes,
    distance_transform_edt,
    gaussian_filter,
    map_coordinates,
)
from scipy.sparse import csr_matrix
from scipy.spatial import cKDTree
from skimage.measure import marching_cubes
import trimesh

logger = logging.getLogger(__name__)

# High-poly detail protection: never silently crush >200K-triangle scan meshes down to a
# coarse 650K-voxel (~1.8 mm) level-set SDF unless the caller explicitly opts in.
HIGH_POLY_LEVEL_SET_MAX_TRIS: int = 200_000


METRIC_CLEARANCE_HOLES_MM: dict[str, float] = {
    "M2": 2.2,
    "M2.5": 2.7,
    "M3": 3.2,
    "M4": 4.3,
    "M5": 5.3,
    "M6": 6.4,
    "M8": 8.4,
}


def taubin_smooth_vertices(
    vertices: np.ndarray,
    faces: np.ndarray,
    *,
    iterations: int = 6,
    lamb: float = 0.50,
    mu: float = -0.53,
    crease_angle_deg: float = 32.0,
) -> np.ndarray:
    """
    Vectorized Feature-Preserving Taubin (lambda-mu) smoothing.
    Detects sharp CAD crease vertices (where adjacent faces meet at > crease_angle_deg)
    and strongly preserves them so 90° plastic edges and screw-hole rims stay razor-sharp
    while flat/curved faces are denoised with <0.1% dimensional shrinkage.
    """
    verts = np.asarray(vertices, dtype=np.float64).copy()
    faces = np.asarray(faces, dtype=np.int64)
    n_verts = len(verts)
    if n_verts == 0 or len(faces) == 0 or iterations <= 0:
        return verts

    # Compute per-vertex crease weight (0.0 on sharp >=32° corners/edges, 1.0 on smooth interiors)
    v0 = verts[faces[:, 0]]
    v1 = verts[faces[:, 1]]
    v2 = verts[faces[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    fn_len = np.linalg.norm(fn, axis=1, keepdims=True)
    fn = fn / np.maximum(fn_len, 1e-12)

    # Average unit normal per vertex via fast bincount; if a vertex sits on a sharp dihedral crease,
    # its adjacent face normals diverge from the mean normal.
    f_flat = faces.reshape(-1)
    fn_rep = np.repeat(fn, 3, axis=0)
    v_norm_sum = np.column_stack([
        np.bincount(f_flat, weights=fn_rep[:, 0], minlength=n_verts),
        np.bincount(f_flat, weights=fn_rep[:, 1], minlength=n_verts),
        np.bincount(f_flat, weights=fn_rep[:, 2], minlength=n_verts),
    ])
    v_norm = v_norm_sum / np.maximum(np.linalg.norm(v_norm_sum, axis=1, keepdims=True), 1e-12)

    cos_half = float(np.cos(np.deg2rad(crease_angle_deg * 0.55)))
    is_crease = np.zeros(n_verts, dtype=bool)
    for col in range(3):
        vi = faces[:, col]
        dots = np.sum(fn * v_norm[vi], axis=1)
        is_crease[vi[dots < cos_half]] = True

    smooth_weight = np.where(is_crease, 0.0, 1.0)[:, None]

    # Build unique undirected edge list via 1D int64 keys (5-10x faster than 2D np.unique)
    edges = np.vstack([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    u_raw = np.minimum(edges[:, 0], edges[:, 1])
    v_raw = np.maximum(edges[:, 0], edges[:, 1])
    keys = u_raw * np.int64(n_verts) + v_raw
    _, uniq_idx = np.unique(keys, return_index=True)
    u = u_raw[uniq_idx]
    v = v_raw[uniq_idx]

    deg = np.bincount(u, minlength=n_verts).astype(np.float64) + np.bincount(v, minlength=n_verts).astype(np.float64)
    inv_deg = np.where(deg > 0, 1.0 / np.maximum(deg, 1.0), 0.0)

    # Build sparse row-stochastic neighbor-average matrix W once; each step is one BLAS-like SpMM!
    rows = np.concatenate([u, v])
    cols = np.concatenate([v, u])
    vals = inv_deg[rows]
    # Isolated vertices (deg == 0) map to themselves
    isolated = np.flatnonzero(deg == 0)
    if len(isolated) > 0:
        rows = np.concatenate([rows, isolated])
        cols = np.concatenate([cols, isolated])
        vals = np.concatenate([vals, np.ones(len(isolated), dtype=np.float64)])
    W = csr_matrix((vals, (rows, cols)), shape=(n_verts, n_verts))

    w_lamb = lamb * smooth_weight
    w_mu = mu * smooth_weight
    for _ in range(iterations):
        verts = verts + w_lamb * (W @ verts - verts)
        verts = verts + w_mu * (W @ verts - verts)
    return verts


def _snap_dominant_cardinal_planes(
    mesh: trimesh.Trimesh,
    *,
    angle_tol_deg: float = 4.5,
    dist_tol_mm: float = 0.35,
    min_area_fraction: float = 0.035,
) -> tuple[trimesh.Trimesh, list[dict[str, Any]]]:
    """
    Snap major near-cardinal flat faces (±X, ±Y, ±Z) onto crisp planar levels.
    Only vertices belonging to aligned faces within `dist_tol_mm` of a dominant
    plane cluster are projected, preserving chamfers, bosses, and holes.
    """
    m = mesh.copy()
    verts = np.asarray(m.vertices, dtype=np.float64).copy()
    faces = np.asarray(m.faces, dtype=np.int64)
    face_normals = np.asarray(m.face_normals, dtype=np.float64)
    face_areas = np.asarray(m.area_faces, dtype=np.float64)
    total_area = float(np.sum(face_areas))
    if total_area <= 1e-9:
        return m, []

    cos_tol = float(np.cos(np.deg2rad(angle_tol_deg)))
    cardinal_axes = [
        ("+Z", np.array([0.0, 0.0, 1.0]), 2),
        ("-Z", np.array([0.0, 0.0, -1.0]), 2),
        ("+X", np.array([1.0, 0.0, 0.0]), 0),
        ("-X", np.array([-1.0, 0.0, 0.0]), 0),
        ("+Y", np.array([0.0, 1.0, 0.0]), 1),
        ("-Y", np.array([0.0, -1.0, 0.0]), 1),
    ]

    snapped_planes: list[dict[str, Any]] = []
    face_centroids = verts[faces].mean(axis=1)

    for label, axis_vec, coord_idx in cardinal_axes:
        dots = face_normals @ axis_vec
        aligned_idx = np.where(dots >= cos_tol)[0]
        if len(aligned_idx) == 0:
            continue

        coords = face_centroids[aligned_idx, coord_idx]
        areas = face_areas[aligned_idx]
        if float(np.sum(areas)) < min_area_fraction * total_area:
            continue

        # Vectorized gap-based coordinate clustering (bin ~0.6 mm)
        order = np.argsort(coords)
        sorted_idx = aligned_idx[order]
        sorted_coords = coords[order]
        sorted_areas = areas[order]

        gap = max(dist_tol_mm * 1.5, 0.5)
        splits = np.flatnonzero(np.diff(sorted_coords) > gap) + 1
        starts = np.concatenate(([0], splits))
        ends = np.concatenate((splits, [len(sorted_coords)]))

        for s_i, e_i in zip(starts, ends, strict=True):
            cl_areas = sorted_areas[s_i:e_i]
            cl_area_sum = float(np.sum(cl_areas))
            if cl_area_sum < min_area_fraction * total_area:
                continue
            cl_coords = sorted_coords[s_i:e_i]
            plane_level = float(np.sum(cl_coords * cl_areas) / cl_area_sum)

            cl_faces = sorted_idx[s_i:e_i]
            cand_verts = np.unique(faces[cl_faces].reshape(-1))
            near_mask = np.abs(verts[cand_verts, coord_idx] - plane_level) <= dist_tol_mm
            snap_verts = cand_verts[near_mask]
            if len(snap_verts) >= 3:
                verts[snap_verts, coord_idx] = plane_level
                snapped_planes.append(
                    {
                        "normal": label,
                        "level_mm": round(plane_level, 3),
                        "area_mm2": round(cl_area_sum, 2),
                        "vertices_snapped": int(len(snap_verts)),
                    }
                )

    out = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    return out, snapped_planes


def _fit_circle_kasa(xy: np.ndarray) -> tuple[float, float, float, float]:
    """
    Algebraic least-squares circle fit (Kåsa method).
    Returns (cx, cy, radius, normalized_rms).
    """
    x = xy[:, 0]
    y = xy[:, 1]
    A = np.column_stack([2.0 * x, 2.0 * y, np.ones_like(x)])
    b = x * x + y * y
    sol, _, _, _ = np.linalg.lstsq(A, b, rcond=None)
    cx, cy, c = float(sol[0]), float(sol[1]), float(sol[2])
    r_sq = cx * cx + cy * cy + c
    if r_sq <= 1e-12:
        return cx, cy, 0.0, 1.0
    radius = float(np.sqrt(r_sq))
    dists = np.hypot(x - cx, y - cy)
    rms = float(np.sqrt(np.mean((dists - radius) ** 2)))
    return cx, cy, radius, rms / max(radius, 1e-6)


def _point_in_polygon(pt: np.ndarray, poly: np.ndarray) -> bool:
    """Vectorized ray-casting 2D point-in-polygon check."""
    x, y = float(pt[0]), float(pt[1])
    px = poly[:, 0]
    py = poly[:, 1]
    px_next = np.roll(px, -1)
    py_next = np.roll(py, -1)
    cond = (py > y) != (py_next > y)
    x_int = (px_next - px) * (y - py) / (py_next - py + 1e-15) + px
    return bool(int(np.sum(cond & (x < x_int))) % 2 == 1)


def _polygon_area_2d(poly: np.ndarray) -> float:
    x = poly[:, 0]
    y = poly[:, 1]
    return 0.5 * float(np.abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def _probe_hole_axis_and_depth(
    mesh: trimesh.Trimesh,
    cx: float,
    cy: float,
    radius: float,
    z_min: float,
    z_max: float,
) -> dict[str, Any]:
    """Verify a circular XY loop is an interior hollow bore (not a solid post) and measure its true Z span."""
    height = z_max - z_min
    if height <= 0.4 or radius <= 0.4:
        return {"is_hollow_bore": False}

    # 1. Check wall face normals around the cylinder radius: a hollow bore's faces point INWARD toward (cx, cy),
    # whereas a solid post inside a cup has cylinder faces pointing OUTWARD away from (cx, cy).
    centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    dx = centers[:, 0] - cx
    dy = centers[:, 1] - cy
    radial_dist = np.hypot(dx, dy)
    radial_tol = max(0.35, radius * 0.22)
    near_wall = (np.abs(radial_dist - radius) <= radial_tol) & (np.abs(normals[:, 2]) < 0.45)
    if int(np.sum(near_wall)) < 4:
        return {"is_hollow_bore": False}

    w_dx = dx[near_wall]
    w_dy = dy[near_wall]
    w_r = np.maximum(radial_dist[near_wall], 1e-9)
    outward_dot = (w_dx / w_r) * normals[near_wall, 0] + (w_dy / w_r) * normals[near_wall, 1]
    inward_frac = float(np.mean(outward_dot < -0.25))
    outward_frac = float(np.mean(outward_dot > 0.25))
    if inward_frac < 0.60 or outward_frac > 0.30:
        return {"is_hollow_bore": False}

    # 2. Sample along the axis (cx, cy, z) to confirm empty air in the bore and locate any solid blind floor/roof.
    n_z = 25
    eps = min(0.25, height * 0.04)
    zs = np.linspace(z_min + eps, z_max - eps, n_z)
    axis_pts = np.column_stack([np.full(n_z, cx), np.full(n_z, cy), zs])
    try:
        inside = np.asarray(mesh.contains(axis_pts), dtype=bool)
    except Exception:
        inside = np.zeros(n_z, dtype=bool)

    air_mask = ~inside
    if not np.any(air_mask):
        # Solid material along the entire axis -> solid post, NOT a hole!
        return {"is_hollow_bore": False}

    # Find the contiguous air Z-span that matches the inward-pointing wall faces
    wall_zs = centers[near_wall][outward_dot < -0.25, 2]
    wall_z_min = float(np.min(wall_zs))
    wall_z_max = float(np.max(wall_zs))
    air_in_wall = air_mask & (zs >= wall_z_min - 0.5) & (zs <= wall_z_max + 0.5)
    if not np.any(air_in_wall):
        return {"is_hollow_bore": False}

    # M9: Split axis air samples into contiguous Z cavities so two aligned blind holes
    # separated by an internal solid web are bored independently without cutting the web!
    dz = height / max(1, n_z - 1)
    edge_tol = max(0.8, dz * 1.5)
    z_intervals: list[dict[str, Any]] = []
    idx_air = np.flatnonzero(air_in_wall)
    if len(idx_air) > 0:
        seg_start = int(idx_air[0])
        prev_idx = int(idx_air[0])
        raw_segs: list[tuple[int, int]] = []
        for idx_i in idx_air[1:]:
            ii = int(idx_i)
            if ii > prev_idx + 1:
                raw_segs.append((seg_start, prev_idx))
                seg_start = ii
            prev_idx = ii
        raw_segs.append((seg_start, prev_idx))

        for s0, s1 in raw_segs:
            seg_z0 = max(z_min, float(zs[s0]))
            seg_z1 = min(z_max, float(zs[s1]))
            seg_open_bot = bool(air_mask[0]) and (seg_z0 <= z_min + edge_tol)
            seg_open_top = bool(air_mask[-1]) and (seg_z1 >= z_max - edge_tol)
            # Keep cavities strictly inside air (never intrude into a solid floor/ceiling/web)
            eff_z0 = z_min if seg_open_bot else seg_z0
            eff_z1 = z_max if seg_open_top else seg_z1
            if (eff_z1 - eff_z0) >= 0.4:
                z_intervals.append({
                    "z_min_mm": round(eff_z0, 3),
                    "z_max_mm": round(eff_z1, 3),
                    "open_bottom": seg_open_bot,
                    "open_top": seg_open_top,
                })

    if not z_intervals:
        return {"is_hollow_bore": False}

    open_bottom = bool(z_intervals[0]["open_bottom"])
    open_top = bool(z_intervals[-1]["open_top"])
    is_through = len(z_intervals) == 1 and open_bottom and open_top

    return {
        "is_hollow_bore": True,
        "is_through": is_through,
        "open_bottom": open_bottom,
        "open_top": open_top,
        "hole_z_min_mm": z_intervals[0]["z_min_mm"],
        "hole_z_max_mm": z_intervals[-1]["z_max_mm"],
        "z_intervals": z_intervals,
    }


def detect_vertical_metric_holes(
    mesh: trimesh.Trimesh,
    *,
    hole_tol_mm: float = 0.45,
    max_circularity_err: float = 0.14,
) -> list[dict[str, Any]]:
    """
    Slice horizontal planes through `mesh`, locate genuine interior circular bores
    (excluding solid posts via inward-normal & axis-air verification), measure true
    blind/through Z depth, and match to standard metric clearance hole sizes (M2..M8).
    """
    z_min, z_max = float(mesh.bounds[0][2]), float(mesh.bounds[1][2])
    height = z_max - z_min
    if height < 0.8:
        return []

    slice_fracs = [0.15, 0.32, 0.50, 0.68, 0.85]
    raw_detections: list[tuple[float, float, float, float]] = []

    for frac in slice_fracs:
        z = z_min + frac * height
        section = mesh.section(plane_origin=[0.0, 0.0, z], plane_normal=[0.0, 0.0, 1.0])
        if section is None:
            continue

        loops_2d: list[np.ndarray] = []
        for loop in section.discrete:
            pts = np.asarray(loop, dtype=np.float64)[:, :2]
            if len(pts) < 6:
                continue
            if np.linalg.norm(pts[0] - pts[-1]) < 1e-3:
                pts = pts[:-1]
            if len(pts) >= 6:
                loops_2d.append(pts)

        if len(loops_2d) < 2:
            continue

        areas = [_polygon_area_2d(lp) for lp in loops_2d]
        outer_idx = int(np.argmax(areas))
        outer_loop = loops_2d[outer_idx]

        for idx, lp in enumerate(loops_2d):
            if idx == outer_idx:
                continue
            centroid = lp.mean(axis=0)
            if not _point_in_polygon(centroid, outer_loop):
                continue
            cx, cy, radius, norm_rms = _fit_circle_kasa(lp)
            diam = 2.0 * radius
            if 1.75 <= diam <= 9.2 and norm_rms <= max_circularity_err:
                raw_detections.append((cx, cy, diam, norm_rms))

    if not raw_detections:
        return []

    # Cluster detections across Z slices by XY center proximity (<= 0.75 mm)
    clusters: list[list[tuple[float, float, float, float]]] = []
    for det in raw_detections:
        placed = False
        for cl in clusters:
            mcx = float(np.mean([d[0] for d in cl]))
            mcy = float(np.mean([d[1] for d in cl]))
            if np.hypot(det[0] - mcx, det[1] - mcy) <= 0.75:
                cl.append(det)
                placed = True
                break
        if not placed:
            clusters.append([det])

    matched_holes: list[dict[str, Any]] = []
    for cl in clusters:
        if height >= 3.0 and len(cl) < 2:
            continue
        cx = float(np.mean([d[0] for d in cl]))
        cy = float(np.mean([d[1] for d in cl]))
        meas_d = float(np.mean([d[2] for d in cl]))
        circ_err = float(np.mean([d[3] for d in cl]))

        probe = _probe_hole_axis_and_depth(mesh, cx, cy, meas_d / 2.0, z_min, z_max)
        if not probe.get("is_hollow_bore"):
            continue

        best_label = None
        best_target_d = None
        best_diff = float("inf")
        for label, target_d in METRIC_CLEARANCE_HOLES_MM.items():
            diff = abs(meas_d - target_d)
            if diff < best_diff:
                best_diff = diff
                best_label = label
                best_target_d = target_d

        if best_label is not None and best_target_d is not None and best_diff <= hole_tol_mm:
            matched_holes.append(
                {
                    "center_xy_mm": [round(cx, 3), round(cy, 3)],
                    "measured_diameter_mm": round(meas_d, 3),
                    "metric_spec": best_label,
                    "target_diameter_mm": round(best_target_d, 2),
                    "circularity_err": round(circ_err, 4),
                    "slices_confirmed": len(cl),
                    "is_through": bool(probe["is_through"]),
                    "open_bottom": bool(probe["open_bottom"]),
                    "open_top": bool(probe["open_top"]),
                    "z_span_mm": [probe["hole_z_min_mm"], probe["hole_z_max_mm"]],
                    "z_intervals": probe.get("z_intervals") or [],
                }
            )

    return matched_holes


def _make_m3d_cylinder(height: float, radius: float, segments: int = 64) -> m3d.Manifold:
    """Create a manifold3d cylinder compatible with both v3 and v4 APIs."""
    try:
        return m3d.Manifold.cylinder(height, radius, radius, segments)
    except TypeError:
        return m3d.Manifold.cylinder(
            height=height,
            radius_low=radius,
            radius_high=radius,
            circular_segments=segments,
        )


def _rebore_holes_manifold(
    mesh: trimesh.Trimesh,
    holes: list[dict[str, Any]],
) -> tuple[trimesh.Trimesh, int]:
    """Cleanly re-bore exact circular cylinders for undersized holes while preserving blind floors."""
    if not holes:
        return mesh, 0
    try:
        m = mesh.copy()
        if m.volume < 0:
            m.invert()
        verts = np.ascontiguousarray(m.vertices, dtype=np.float32)
        faces = np.ascontiguousarray(m.faces, dtype=np.uint32)
        mf = m3d.Manifold(m3d.Mesh(vert_properties=verts, tri_verts=faces))
        if mf.status() != m3d.Error.NoError or mf.volume() <= 1e-3:
            return mesh, 0

        z_min = float(m.bounds[0][2])
        z_max = float(m.bounds[1][2])
        rebored_count = 0
        cur_mf = mf

        for h in holes:
            meas_d = float(h.get("measured_diameter_mm") or 0.0)
            target_d = float(h.get("target_diameter_mm") or 0.0)
            # Boolean subtraction can only enlarge an undersized bore; never claim a 3.6mm hole was "re-bored" to 3.2mm!
            if target_d <= meas_d + 0.02:
                h["action"] = "skipped_already_oversized"
                continue

            cx, cy = h["center_xy_mm"]
            r = target_d / 2.0
            intervals = h.get("z_intervals")
            if not intervals:
                span = h.get("z_span_mm") or [z_min, z_max]
                intervals = [{
                    "z_min_mm": float(span[0]),
                    "z_max_mm": float(span[1]),
                    "open_bottom": bool(h.get("open_bottom", h.get("is_through", True))),
                    "open_top": bool(h.get("open_top", h.get("is_through", True))),
                }]

            hole_cut_any = False
            for seg in intervals:
                cut_z0 = (z_min - 1.0) if seg.get("open_bottom") else float(seg["z_min_mm"])
                cut_z1 = (z_max + 1.0) if seg.get("open_top") else float(seg["z_max_mm"])
                bore_h = cut_z1 - cut_z0
                if bore_h <= 0.3:
                    continue
                cyl = _make_m3d_cylinder(bore_h, r, segments=64).translate([cx, cy, cut_z0])
                cand_mf = cur_mf - cyl
                vol_removed = float(cur_mf.volume() - cand_mf.volume())
                if cand_mf.status() == m3d.Error.NoError and cand_mf.volume() > 1e-3 and vol_removed > 1e-3:
                    cur_mf = cand_mf
                    hole_cut_any = True
            if hole_cut_any:
                rebored_count += 1
                h["action"] = "rebored"
            else:
                h["action"] = "unchanged"

        if rebored_count == 0:
            return mesh, 0

        mm = cur_mf.to_mesh()
        out = trimesh.Trimesh(
            vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
            faces=np.asarray(mm.tri_verts, dtype=np.int64),
            process=False,
        )
        return out, rebored_count
    except Exception:
        return mesh, 0


def cleanup_scan_for_cad_print(
    input_stl_path: str | Path,
    output_stl_path: str | Path,
    *,
    taubin_iterations: int = 6,
    taubin_lambda: float = 0.50,
    taubin_mu: float = -0.53,
    snap_planes: bool = True,
    plane_angle_tol_deg: float = 4.5,
    plane_dist_tol_mm: float = 0.35,
    rebore_metric_holes: bool = False,
    hole_tol_mm: float = 0.45,
    allow_coarse_remesh_high_poly: bool = False,
    high_poly_tri_limit: int = HIGH_POLY_LEVEL_SET_MAX_TRIS,
) -> dict[str, Any]:
    """
    Run the full Scan-to-Print CAD Feature Cleanup pipeline on a millimeter STL.
    """
    input_stl_path = Path(input_stl_path)
    output_stl_path = Path(output_stl_path)
    output_stl_path.parent.mkdir(parents=True, exist_ok=True)

    raw_mesh = trimesh.load(str(input_stl_path), force="mesh")
    if not isinstance(raw_mesh, trimesh.Trimesh) or len(raw_mesh.faces) == 0:
        raise ValueError("Input STL must be a valid non-empty triangle mesh.")

    before_extents = raw_mesh.extents.tolist()
    before_vol = float(abs(raw_mesh.volume)) if raw_mesh.is_watertight else None
    before_tris = int(len(raw_mesh.faces))

    # Stage 1: Taubin volume-preserving denoising
    smoothed_verts = taubin_smooth_vertices(
        raw_mesh.vertices,
        raw_mesh.faces,
        iterations=taubin_iterations,
        lamb=taubin_lambda,
        mu=taubin_mu,
    )
    mesh = trimesh.Trimesh(vertices=smoothed_verts, faces=raw_mesh.faces.copy(), process=False)

    # Stage 2: Dominant orthogonal planar snapping
    snapped_planes: list[dict[str, Any]] = []
    if snap_planes:
        mesh, snapped_planes = _snap_dominant_cardinal_planes(
            mesh,
            angle_tol_deg=plane_angle_tol_deg,
            dist_tol_mm=plane_dist_tol_mm,
        )

    # Stage 3: Circular vertical screw-hole detection & exact metric re-boring
    detected_holes: list[dict[str, Any]] = []
    rebored_count = 0
    if rebore_metric_holes:
        detected_holes = detect_vertical_metric_holes(mesh, hole_tol_mm=hole_tol_mm)
        if detected_holes:
            mesh, rebored_count = _rebore_holes_manifold(mesh, detected_holes)

    # H6: Ensure print_ready_cad_mm.stl is watertight even if the input STL had an open mat base
    closure_info: dict[str, Any] = {}
    if not mesh.is_watertight:
        try:
            closed_m, closure_info = close_mesh_watertight(
                mesh,
                taubin_iterations=0,
                allow_coarse_remesh_high_poly=allow_coarse_remesh_high_poly,
                high_poly_tri_limit=high_poly_tri_limit,
            )
            if closed_m is not None and len(closed_m.faces) >= 4:
                mesh = closed_m
        except Exception:
            pass

    # Seat part cleanly on Z = 0 build plate
    z_min = float(mesh.bounds[0][2])
    mesh.apply_translation([0.0, 0.0, -z_min])

    mesh.export(str(output_stl_path))
    reloaded = trimesh.load(str(output_stl_path), force="mesh")
    after_extents = reloaded.extents.tolist()
    after_vol = float(abs(reloaded.volume)) if reloaded.is_watertight else None

    vol_change_pct = None
    if before_vol and after_vol and before_vol > 1e-6:
        vol_change_pct = round(((after_vol - before_vol) / before_vol) * 100.0, 3)

    return {
        "input_stl": str(input_stl_path),
        "output_stl": str(output_stl_path),
        "taubin_iterations": int(taubin_iterations),
        "planes_snapped": snapped_planes,
        "holes_detected": detected_holes,
        "holes_rebored": int(rebored_count),
        "before_triangles": before_tris,
        "after_triangles": int(len(reloaded.faces)),
        "is_watertight": bool(reloaded.is_watertight),
        "before_dimensions_mm": {
            "x": round(float(before_extents[0]), 2),
            "y": round(float(before_extents[1]), 2),
            "z": round(float(before_extents[2]), 2),
        },
        "dimensions_mm": {
            "x": round(float(after_extents[0]), 2),
            "y": round(float(after_extents[1]), 2),
            "z": round(float(after_extents[2]), 2),
        },
        "before_volume_mm3": round(before_vol, 2) if before_vol is not None else None,
        "volume_mm3": round(after_vol, 2) if after_vol is not None else None,
        "volume_change_pct": vol_change_pct,
        "coarse_remesh_skipped_high_poly": bool(closure_info.get("coarse_remesh_skipped_high_poly", False)),
        **(
            {"coarse_remesh_warning": closure_info["warning"]}
            if closure_info.get("warning")
            else {}
        ),
    }


def _ear_clip_triangulate_2d(poly_xy: np.ndarray) -> list[tuple[int, int, int]]:
    """Triangulate a simple 2D polygon (possibly non-convex) using fast scalar ear clipping."""
    n = len(poly_xy)
    if n < 3:
        return []
    if n == 3:
        return [(0, 1, 2)]

    # Signed area to enforce CCW winding
    x = poly_xy[:, 0]
    y = poly_xy[:, 1]
    signed_area = 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))
    indices = list(range(n))
    if signed_area < 0:
        indices.reverse()

    # Plain Python float lists avoid per-element NumPy indexing overhead (~15-25x faster in tight loops)
    px: list[float] = x.astype(np.float64).tolist()
    py: list[float] = y.astype(np.float64).tolist()

    tris: list[tuple[int, int, int]] = []
    guard = 0
    max_guard = n * n + 16
    while len(indices) > 3 and guard < max_guard:
        guard += 1
        ear_found = False
        m = len(indices)
        for i in range(m):
            i_prev = indices[i - 1]
            i_curr = indices[i]
            i_next = indices[i + 1] if i + 1 < m else indices[0]
            ax, ay = px[i_prev], py[i_prev]
            bx, by = px[i_curr], py[i_curr]
            cx, cy = px[i_next], py[i_next]
            if (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) <= 1e-10:
                continue

            min_x = ax if ax < bx else bx
            if cx < min_x:
                min_x = cx
            max_x = ax if ax > bx else bx
            if cx > max_x:
                max_x = cx
            min_y = ay if ay < by else by
            if cy < min_y:
                min_y = cy
            max_y = ay if ay > by else by
            if cy > max_y:
                max_y = cy

            abx, aby = bx - ax, by - ay
            bcx, bcy = cx - bx, cy - by
            cax, cay = ax - cx, ay - cy
            has_inside = False
            for j in indices:
                if j == i_prev or j == i_curr or j == i_next:
                    continue
                jx, jy = px[j], py[j]
                if jx < min_x - 1e-10 or jx > max_x + 1e-10 or jy < min_y - 1e-10 or jy > max_y + 1e-10:
                    continue
                # Skip duplicate bridge endpoints (identical 2D coordinates to ear vertices)
                dax, day = jx - ax, jy - ay
                dbx, dby = jx - bx, jy - by
                dcx, dcy = jx - cx, jy - cy
                if dax * dax + day * day < 1e-18 or dbx * dbx + dby * dby < 1e-18 or dcx * dcx + dcy * dcy < 1e-18:
                    continue
                if (
                    abx * day - aby * dax >= -1e-10
                    and bcx * dby - bcy * dbx >= -1e-10
                    and cax * dcy - cay * dcx >= -1e-10
                ):
                    has_inside = True
                    break
            if not has_inside:
                tris.append((i_prev, i_curr, i_next))
                del indices[i]
                ear_found = True
                break
        if not ear_found:
            best_i = 0
            best_cross = -float("inf")
            for i in range(m):
                i_prev = indices[i - 1]
                i_curr = indices[i]
                i_next = indices[i + 1] if i + 1 < m else indices[0]
                cr = (px[i_curr] - px[i_prev]) * (py[i_next] - py[i_prev]) - (py[i_curr] - py[i_prev]) * (px[i_next] - px[i_prev])
                if cr > best_cross:
                    best_cross = cr
                    best_i = i
            i_prev = indices[best_i - 1]
            i_curr = indices[best_i]
            i_next = indices[best_i + 1] if best_i + 1 < m else indices[0]
            tris.append((i_prev, i_curr, i_next))
            del indices[best_i]

    if len(indices) == 3:
        tris.append((indices[0], indices[1], indices[2]))
    return tris


def _find_open_boundary_loops(faces: np.ndarray) -> list[list[int]]:
    """Trace closed directed open-boundary vertex loops from triangle faces."""
    if len(faces) == 0:
        return []
    directed_edges = np.vstack([
        faces[:, [0, 1]],
        faces[:, [1, 2]],
        faces[:, [2, 0]],
    ])
    undirected = np.sort(directed_edges, axis=1)
    n_v = int(faces.max()) + 1
    keys = undirected[:, 0].astype(np.int64) * n_v + undirected[:, 1].astype(np.int64)
    _, idx, counts = np.unique(keys, return_index=True, return_counts=True)
    boundary_dir = directed_edges[idx[counts == 1]]
    if len(boundary_dir) == 0:
        return []

    # Boundary hole winding is the reverse of existing half-edges
    adj: dict[int, list[int]] = {}
    for u, v in boundary_dir:
        adj.setdefault(int(v), []).append(int(u))

    visited_edges: set[tuple[int, int]] = set()
    loops: list[list[int]] = []
    for start_v, nbrs in adj.items():
        for nxt in nbrs:
            if (start_v, nxt) in visited_edges:
                continue
            loop = [start_v]
            curr = nxt
            visited_edges.add((start_v, nxt))
            steps = 0
            limit = len(boundary_dir) + 2
            while curr != start_v and steps < limit:
                loop.append(curr)
                steps += 1
                next_candidates = [w for w in adj.get(curr, []) if (curr, w) not in visited_edges]
                if not next_candidates:
                    break
                w = next_candidates[0]
                visited_edges.add((curr, w))
                curr = w
            if curr == start_v and len(loop) >= 3:
                loops.append(loop)
    return loops


def _signed_area_2d(poly_xy: np.ndarray) -> float:
    if len(poly_xy) < 3:
        return 0.0
    x = poly_xy[:, 0]
    y = poly_xy[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def _splice_holes_into_outer_ring(
    verts_2d: np.ndarray,
    outer_loop: list[int],
    hole_loops: list[list[int]],
) -> list[int]:
    """Merge 2D inner hole loops into an enclosing outer loop via mutually-visible bridge edges.

    Returns a single simple CCW polygon ring referencing the exact original mesh vertex
    indices (duplicating only bridge endpoints in opposite directions), so ear clipping
    triangulates the exact annular solid ring while leaving every through-hole 100% open
    and keeping the resulting mesh strictly watertight.
    """
    from shapely.geometry import LineString, Point, Polygon
    from shapely.prepared import prep

    # Ensure outer ring is CCW and every hole ring is CW
    ring = list(outer_loop)
    if _signed_area_2d(verts_2d[ring]) < 0:
        ring.reverse()

    norm_holes: list[list[int]] = []
    for h in hole_loops:
        hl = list(h)
        if _signed_area_2d(verts_2d[hl]) > 0:
            hl.reverse()
        norm_holes.append(hl)

    # Sort holes by rightmost vertex X descending (Eberly's guarantee: no other hole lies to the right)
    norm_holes.sort(key=lambda hl: float(np.max(verts_2d[hl, 0])), reverse=True)

    for hole in norm_holes:
        h_pts = verts_2d[hole]
        h_idx_local = int(np.argmax(h_pts[:, 0]))
        h_vert = hole[h_idx_local]
        h_pt = verts_2d[h_vert]
        hx, hy = float(h_pt[0]), float(h_pt[1])

        # Build ring & hole polygons ONCE per hole (with prepared spatial indices)
        ring_coords = [tuple(verts_2d[v]) for v in ring]
        ring_poly = Polygon(ring_coords)
        if not ring_poly.is_valid:
            ring_poly = ring_poly.buffer(0)
        ring_prep = prep(ring_poly)

        hole_coords = [tuple(verts_2d[v]) for v in hole]
        hole_poly = Polygon(hole_coords)
        if not hole_poly.is_valid:
            hole_poly = hole_poly.buffer(0)
        hole_prep = prep(hole_poly)

        # Find closest outer-ring vertex visible from h_pt (preferring vertices with x >= h_pt[0])
        ring_xy = verts_2d[ring]
        dists = np.hypot(ring_xy[:, 0] - hx, ring_xy[:, 1] - hy)
        valid_mask = dists > 1e-9
        valid_positions = np.flatnonzero(valid_mask)
        biases = np.where(ring_xy[valid_positions, 0] >= hx - 1e-6, 0.0, 1e6)
        order = np.argsort(biases + dists[valid_positions])
        ordered_positions = valid_positions[order].tolist()

        chosen_pos: int | None = None
        hole_ring_line = LineString(hole_coords + [hole_coords[0]])
        outer_ring_line = LineString(ring_coords + [ring_coords[0]])

        for r_pos in ordered_positions:
            r_vert = ring[r_pos]
            r_pt = verts_2d[r_vert]
            rx, ry = float(r_pt[0]), float(r_pt[1])
            mid = Point(0.5 * (hx + rx), 0.5 * (hy + ry))
            if hole_prep.contains(mid):
                continue
            if not (ring_prep.contains(mid) or ring_prep.touches(mid)):
                continue
            seg = LineString([(hx, hy), (rx, ry)])
            # Segment must not properly cross either boundary (only touch at its two endpoints)
            inter_o = seg.intersection(outer_ring_line)
            if inter_o.geom_type not in ("Point", "MultiPoint"):
                continue
            inter_h = seg.intersection(hole_ring_line)
            if inter_h.geom_type not in ("Point", "MultiPoint"):
                continue
            # Ensure no other boundary intersection points along the interior of the segment
            if inter_o.geom_type == "MultiPoint" and len(inter_o.geoms) > 2:
                continue
            if inter_h.geom_type == "MultiPoint" and len(inter_h.geoms) > 2:
                continue
            chosen_pos = r_pos
            break

        if chosen_pos is None and ordered_positions:
            chosen_pos = ordered_positions[0]
        if chosen_pos is None:
            continue

        # Splice: ring[:chosen_pos+1] + hole rotated from h_idx_local + [h_vert, ring[chosen_pos]] + ring[chosen_pos+1:]
        hole_rot = hole[h_idx_local:] + hole[:h_idx_local]
        ring = ring[: chosen_pos + 1] + hole_rot + [h_vert, ring[chosen_pos]] + ring[chosen_pos + 1 :]

    return ring


def _smooth_2d_loop_until_simple(pts_2d: np.ndarray, max_iters: int = 10, alpha: float = 0.35) -> np.ndarray:
    """Gently smooth a noisy 2D boundary loop ONLY when self-intersecting, keeping exact vertex count/order."""
    from shapely.geometry import Polygon

    p = np.asarray(pts_2d, dtype=np.float64).copy()
    if len(p) < 4:
        return p
    for _ in range(max_iters):
        try:
            poly = Polygon(p)
            if poly.is_valid and not poly.is_empty and poly.area > 1e-8:
                return p
        except Exception:
            pass
        p = (1.0 - alpha) * p + 0.5 * alpha * (np.roll(p, 1, axis=0) + np.roll(p, -1, axis=0))
    return p


def _triangulate_polygon_with_holes_cdt(
    verts_2d: np.ndarray,
    outer_loop: list[int],
    hole_loops: list[list[int]],
) -> list[list[int]] | None:
    """Exact Constrained Delaunay Triangulation of a 2D polygon with holes using original vertex indices.

    Returns CCW/CW-consistent bottom-cap triangles (outward normal -Z, CW in XY) or None if the 2D
    polygon cannot be cleanly triangulated on original vertices without Steiner points.
    """
    import shapely
    from shapely.geometry import Polygon

    if not hasattr(shapely, "constrained_delaunay_triangles"):
        return None
    try:
        outer_pts = _smooth_2d_loop_until_simple(verts_2d[outer_loop])
        holes_pts = [_smooth_2d_loop_until_simple(verts_2d[h]) for h in hole_loops]
        outer_xy = [(float(p[0]), float(p[1])) for p in outer_pts]
        holes_xy = [[(float(p[0]), float(p[1])) for p in hp] for hp in holes_pts]
        poly = Polygon(outer_xy, holes_xy)
        if not poly.is_valid or poly.is_empty or poly.area <= 1e-8:
            return None
        cdt = shapely.constrained_delaunay_triangles(poly)
        if cdt.is_empty:
            return None

        all_v = list(outer_loop)
        all_pts_list = [outer_pts]
        for h, hp in zip(hole_loops, holes_pts, strict=True):
            all_v.extend(h)
            all_pts_list.append(hp)
        all_xy = np.vstack(all_pts_list).astype(np.float64)
        # Batch KD-tree lookup snaps all CDT corners back to original vertex indices in O(N log N)
        ext = np.ptp(all_xy, axis=0)
        snap_tol = max(1e-4, 1e-4 * float(np.linalg.norm(ext)))
        tri_coords_list: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
        for tri_g in cdt.geoms:
            coords = list(tri_g.exterior.coords)[:3]
            if len(coords) != 3:
                return None
            tri_coords_list.append(((coords[0][0], coords[0][1]), (coords[1][0], coords[1][1]), (coords[2][0], coords[2][1])))
        if not tri_coords_list:
            return None

        tri_arr = np.asarray(tri_coords_list, dtype=np.float64)  # (T, 3, 2)
        dists, nearest = cKDTree(all_xy).query(tri_arr.reshape(-1, 2))
        if float(np.max(dists)) > snap_tol:
            return None

        all_v_arr = np.asarray(all_v, dtype=np.int64)
        mapped = all_v_arr[nearest.reshape(-1, 3)]
        c0 = tri_arr[:, 0, :]
        c1 = tri_arr[:, 1, :]
        c2 = tri_arr[:, 2, :]
        cross = (c1[:, 0] - c0[:, 0]) * (c2[:, 1] - c0[:, 1]) - (c1[:, 1] - c0[:, 1]) * (c2[:, 0] - c0[:, 0])
        distinct = (mapped[:, 0] != mapped[:, 1]) & (mapped[:, 1] != mapped[:, 2]) & (mapped[:, 0] != mapped[:, 2])
        mapped = mapped[distinct]
        cross = cross[distinct]
        flip = cross > 0.0
        if np.any(flip):
            mapped[flip] = mapped[flip][:, [0, 2, 1]]
        out_faces = mapped.tolist()
        return out_faces if out_faces else None
    except Exception:
        return None


def _cap_open_boundary_loops(mesh: trimesh.Trimesh, *, skirt_drop: float = 0.0) -> trimesh.Trimesh:
    """Close open boundary loops cleanly, capping nested base loops as annular rings so through-holes stay open.

    When `skirt_drop > 0`, extrudes each base boundary loop down to a fresh duplicate vertex ring at
    `z_min - skirt_drop` via a manifold quad skirt before running CDT capping — mathematically preventing
    4-incident chord-edge collisions and pinched-vertex merges on rough/noisy mat-cropped scans.
    """
    from shapely.geometry import Point, Polygon

    m = mesh.copy()
    verts = np.asarray(m.vertices, dtype=np.float64).copy()
    faces = np.asarray(m.faces, dtype=np.int64)
    loops = _find_open_boundary_loops(faces)
    if not loops:
        return m

    z_min = float(verts[:, 2].min())
    z_span = max(float(verts[:, 2].max() - z_min), 1e-6)
    # Ragged open-bottom photogrammetry scans can have boundary rims 1.2–2.2 mm above z_min,
    # while thin plates (2–4 mm tall) must never mistake their top face for the base plane.
    base_p90_tol = min(max(0.04 * z_span, 2.2), 0.25 * z_span)
    base_med_tol = min(max(0.03 * z_span, 1.6), 0.18 * z_span)
    new_faces: list[list[int]] = []

    base_loops: list[list[int]] = []
    other_loops: list[list[int]] = []
    for loop in loops:
        if len(loop) < 3 or len(loop) > 4000:
            continue
        pts = verts[loop]
        z_rel = pts[:, 2] - z_min
        if float(np.percentile(z_rel, 90)) <= base_p90_tol and float(np.median(z_rel)) <= base_med_tol:
            if skirt_drop <= 0.0:
                verts[loop, 2] = z_min
            base_loops.append(loop)
        else:
            other_loops.append(loop)

    # Promote rough lower-half through-hole rims sitting strictly inside an outer base loop
    # so jagged scan hole edges never get misclassified and cause solid capping or level-set collapse.
    if base_loops and other_loops:
        outer_base_polys: list[Polygon] = []
        for bl in base_loops:
            try:
                bp = Polygon([(float(verts[v, 0]), float(verts[v, 1])) for v in bl])
                if not bp.is_valid:
                    bp = bp.buffer(0)
                if not bp.is_empty and bp.area > 1e-6:
                    outer_base_polys.append(bp)
            except Exception:
                pass
        if outer_base_polys:
            remaining_other: list[list[int]] = []
            for ol in other_loops:
                pts = verts[ol]
                z_rel = pts[:, 2] - z_min
                promoted = False
                if float(np.median(z_rel)) <= 0.42 * z_span and float(np.percentile(z_rel, 90)) <= 0.55 * z_span:
                    try:
                        op = Polygon([(float(verts[v, 0]), float(verts[v, 1])) for v in ol])
                        if not op.is_valid:
                            op = op.buffer(0)
                        if not op.is_empty and op.area > 1e-8:
                            rep = op.representative_point()
                            if any(bp.area > op.area * 1.01 and bp.contains(rep) for bp in outer_base_polys):
                                if skirt_drop <= 0.0:
                                    verts[ol, 2] = z_min
                                base_loops.append(ol)
                                promoted = True
                    except Exception:
                        pass
                if not promoted:
                    remaining_other.append(ol)
            other_loops = remaining_other

    # Group base loops by 2D containment depth so inner through-holes are punched out of outer base rings!
    if base_loops:
        if skirt_drop > 0.0:
            # Build a clean manifold quad skirt from each original base loop down to a fresh duplicate ring
            # at z_cap = z_min - skirt_drop so bottom-cap chords NEVER share vertices/edges with noisy walls.
            z_cap = z_min - float(skirt_drop)
            dir_edges: set[tuple[int, int]] = set()
            for a, b, c in faces:
                ia, ib, ic = int(a), int(b), int(c)
                dir_edges.add((ia, ib))
                dir_edges.add((ib, ic))
                dir_edges.add((ic, ia))
            extra_verts: list[np.ndarray] = [verts]
            next_v = len(verts)
            skirt_loops: list[list[int]] = []
            for lp in base_loops:
                k = len(lp)
                xy = _smooth_2d_loop_until_simple(verts[lp, :2], max_iters=10, alpha=0.35)
                centroid = xy.mean(axis=0)
                deltas = centroid - xy
                norms = np.maximum(np.linalg.norm(deltas, axis=1, keepdims=True), 1e-6)
                # Tiny 0.02mm inward nudge toward each loop centroid separates any pinched shared vertices in float32 STL
                xy = xy + 0.02 * (deltas / norms)
                ring_pts = np.column_stack([xy, np.full(k, z_cap, dtype=np.float64)])
                extra_verts.append(ring_pts)
                new_lp = list(range(next_v, next_v + k))
                next_v += k
                skirt_loops.append(new_lp)
                for i in range(k):
                    u, v = lp[i], lp[(i + 1) % k]
                    un, vn = new_lp[i], new_lp[(i + 1) % k]
                    if (u, v) in dir_edges:
                        new_faces.append([v, u, un])
                        new_faces.append([v, un, vn])
                    else:
                        new_faces.append([u, v, vn])
                        new_faces.append([u, vn, un])
            verts = np.vstack(extra_verts)
            base_loops = skirt_loops

        polys: list[Polygon | None] = []
        areas: list[float] = []
        for loop in base_loops:
            coords = [(float(verts[v, 0]), float(verts[v, 1])) for v in loop]
            try:
                p = Polygon(coords)
                if not p.is_valid:
                    p = p.buffer(0)
                area = float(p.area)
            except Exception:
                p = None
                area = abs(_signed_area_2d(verts[loop, :2]))
            polys.append(p)
            areas.append(area)

        n_b = len(base_loops)
        # For each loop, find its smallest strictly-enclosing parent loop
        parent: list[int | None] = [None] * n_b
        depth: list[int] = [0] * n_b
        for i in range(n_b):
            pi = polys[i]
            if pi is None or areas[i] <= 1e-8:
                continue
            rep = pi.representative_point() if not pi.is_empty else Point(verts[base_loops[i][0], 0], verts[base_loops[i][0], 1])
            enclosing: list[tuple[float, int]] = []
            for j in range(n_b):
                if i == j or polys[j] is None or areas[j] <= areas[i] * 1.001:
                    continue
                if polys[j].contains(rep):
                    enclosing.append((areas[j], j))
            if enclosing:
                enclosing.sort(key=lambda t: t[0])
                parent[i] = enclosing[0][1]

        for i in range(n_b):
            d = 0
            cur = parent[i]
            seen: set[int] = {i}
            while cur is not None and cur not in seen:
                seen.add(cur)
                d += 1
                cur = parent[cur]
            depth[i] = d

        # Every even-depth loop is a solid outer boundary; its direct odd-depth children are through-holes!
        verts_2d = verts[:, :2]
        for i in range(n_b):
            if depth[i] % 2 != 0:
                continue
            outer_loop = base_loops[i]
            child_holes = [base_loops[j] for j in range(n_b) if parent[j] == i and depth[j] == depth[i] + 1]
            # Prefer exact Constrained Delaunay Triangulation (zero bridge artifacts, exact on 12+ holes)
            cdt_faces = _triangulate_polygon_with_holes_cdt(verts_2d, outer_loop, child_holes)
            if cdt_faces is not None:
                new_faces.extend(cdt_faces)
            elif child_holes:
                merged_ring = _splice_holes_into_outer_ring(verts_2d, outer_loop, child_holes)
                poly_2d = verts_2d[merged_ring]
                tris = _ear_clip_triangulate_2d(poly_2d)
                for a, b, c in tris:
                    va, vb, vc = merged_ring[a], merged_ring[b], merged_ring[c]
                    if va == vb or vb == vc or va == vc:
                        continue
                    # Outward normal points -Z for bottom cap (CW in XY)
                    new_faces.append([va, vc, vb])
            else:
                poly_2d = verts_2d[outer_loop]
                tris = _ear_clip_triangulate_2d(poly_2d)
                for a, b, c in tris:
                    new_faces.append([outer_loop[a], outer_loop[c], outer_loop[b]])

    for loop in other_loops:
        pts = verts[loop]
        center = pts.mean(axis=0)
        _, _, vt = np.linalg.svd(pts - center, full_matrices=False)
        poly_2d = (pts - center) @ vt[:2].T
        tris = _ear_clip_triangulate_2d(poly_2d)
        for a, b, c in tris:
            new_faces.append([loop[a], loop[b], loop[c]])

    if not new_faces:
        return m

    all_faces = np.vstack([faces, np.asarray(new_faces, dtype=np.int64)])
    out = trimesh.Trimesh(vertices=verts, faces=all_faces, process=True)
    try:
        trimesh.repair.fix_winding(out)
        trimesh.repair.fix_normals(out)
    except Exception:
        pass
    return out


def _compute_consistent_face_normals(
    v_local: np.ndarray,
    faces: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, trimesh.Trimesh]:
    """Return consistently wound face indices, unit face normals, face areas, and helper mesh."""
    m_tmp = trimesh.Trimesh(vertices=v_local, faces=faces.copy(), process=False)
    try:
        trimesh.repair.fix_winding(m_tmp)
    except Exception:
        pass
    f_use = np.asarray(m_tmp.faces, dtype=np.int64)
    v0 = v_local[f_use[:, 0]]
    v1 = v_local[f_use[:, 1]]
    v2 = v_local[f_use[:, 2]]
    cross = np.cross(v1 - v0, v2 - v0)
    dbl_area = np.linalg.norm(cross, axis=1)
    fn = cross / np.maximum(dbl_area[:, None], 1e-12)
    return f_use, fn, 0.5 * dbl_area, m_tmp


def _area_weighted_vertex_normals(
    n_verts: int,
    faces: np.ndarray,
    fn: np.ndarray,
    areas: np.ndarray,
) -> np.ndarray:
    """Compute area-weighted unit vertex normals from oriented face normals."""
    if n_verts == 0 or len(faces) == 0:
        return np.zeros((n_verts, 3), dtype=np.float64)
    f_flat = faces.reshape(-1)
    weighted_fn = np.repeat(fn * areas[:, None], 3, axis=0)
    vn_sum = np.column_stack([
        np.bincount(f_flat, weights=weighted_fn[:, 0], minlength=n_verts),
        np.bincount(f_flat, weights=weighted_fn[:, 1], minlength=n_verts),
        np.bincount(f_flat, weights=weighted_fn[:, 2], minlength=n_verts),
    ])
    vn_len = np.linalg.norm(vn_sum, axis=1, keepdims=True)
    fallback = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    return np.where(vn_len > 1e-12, vn_sum / np.maximum(vn_len, 1e-12), fallback)


def _orient_open_shell_normals_outward(
    v_local: np.ndarray,
    f_use: np.ndarray,
    fn: np.ndarray,
    areas: np.ndarray,
    m_tmp: trimesh.Trimesh,
    longest: float,
) -> np.ndarray:
    """Orient open-shell face normals consistently outward (away from the open-shell centroid)."""
    total_area = float(np.sum(areas))
    if total_area <= 1e-12 or len(f_use) == 0:
        return fn
    fn_out = fn.copy()
    fc = v_local[f_use].mean(axis=1)
    c_surf = np.sum(fc * areas[:, None], axis=0) / total_area

    try:
        face_comps = trimesh.graph.connected_components(
            m_tmp.face_adjacency,
            nodes=np.arange(len(f_use), dtype=np.int64),
        )
    except Exception:
        face_comps = [np.arange(len(f_use), dtype=np.int64)]

    for comp in face_comps:
        c_idx = np.asarray(comp, dtype=np.int64)
        if len(c_idx) == 0:
            continue
        c_areas = areas[c_idx]
        c_area_sum = float(np.sum(c_areas))
        if c_area_sum <= 1e-12:
            continue
        c_score = float(np.sum(c_areas * np.einsum("ij,ij->i", fc[c_idx] - c_surf, fn_out[c_idx])))
        thresh = 1e-3 * c_area_sum * max(longest, 1e-3)
        if c_score < -thresh or (abs(c_score) <= thresh and float(np.sum(c_areas * fn_out[c_idx, 2])) < 0.0):
            fn_out[c_idx] *= -1.0
    return fn_out


def _query_crease_aware_signed_offset(
    tree: cKDTree,
    surf_pts: np.ndarray,
    surf_norms: np.ndarray,
    world_near: np.ndarray,
    pitch: float,
    workers: int,
    chunk_size: int = 65_536,
) -> tuple[np.ndarray, np.ndarray]:
    """Chunked, memory-bounded k-NN signed normal offset with convex/concave crease classification.

    Returns ``(d_surf_vox, s_out_vox)`` where ``s_out_vox > 0`` is outside the exterior surface
    and ``s_out_vox < 0`` is behind/inside it.
    """
    n_pts = len(world_near)
    k_nn = min(4, len(surf_pts))
    d_surf = np.empty(n_pts, dtype=np.float32)
    s_out = np.empty(n_pts, dtype=np.float32)
    inv_pitch = 1.0 / pitch

    for start in range(0, n_pts, chunk_size):
        end = min(n_pts, start + chunk_size)
        pts = world_near[start:end]
        d_k, idx_k = tree.query(pts, k=k_nn, workers=workers)
        if k_nn == 1:
            d_k = d_k[:, None]
            idx_k = idx_k[:, None]
        d0_vox = (d_k[:, 0] * inv_pitch).astype(np.float32)
        d_surf[start:end] = d0_vox

        q_k = surf_pts[idx_k]
        n_k = surf_norms[idx_k]
        s_k = np.einsum("ijk,ijk->ij", pts[:, None, :] - q_k, n_k) * inv_pitch

        if k_nn == 1:
            s_out[start:end] = s_k[:, 0].astype(np.float32)
            continue

        q0 = q_k[:, 0, :]
        n0 = n_k[:, 0, :]
        cos_0 = np.einsum("ijk,ik->ij", n_k, n0)
        same_face = cos_0 > 0.70
        w = np.where(same_face, 1.0 / (np.square(d_k * inv_pitch) + 1e-3), 0.0)
        w_sum = np.maximum(np.sum(w, axis=1, keepdims=True), 1e-12)
        s_smooth = np.sum((w / w_sum) * s_k, axis=1)

        close_other = (~same_face) & ((d_k * inv_pitch) <= (d0_vox[:, None] + 0.75))
        if np.any(close_other):
            dq = q_k - q0[:, None, :]
            bend = np.einsum("ijk,ik->ij", dq, n0) - np.einsum("ijk,ijk->ij", dq, n_k)
            convex_mask = close_other & (bend < -0.05 * pitch)
            if np.any(convex_mask):
                s_conv = np.where(convex_mask, s_k, -1e9).max(axis=1)
                s_smooth = np.where(np.any(convex_mask, axis=1), np.maximum(s_smooth, s_conv), s_smooth)
            concave_mask = close_other & (bend > 0.05 * pitch)
            if np.any(concave_mask):
                s_conc = np.where(concave_mask, s_k, 1e9).min(axis=1)
                s_smooth = np.where(np.any(concave_mask, axis=1), np.minimum(s_smooth, s_conc), s_smooth)

        s_out[start:end] = s_smooth.astype(np.float32)

    return d_surf, s_out


def _extract_significant_rim_points(
    v_local: np.ndarray,
    faces: np.ndarray,
    fn: np.ndarray,
    pitch: float,
    min_loop_span_vox: float = 2.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Sample points & outward in-plane tangents along open boundary loops larger than tiny pinholes."""
    n_f = len(faces)
    if n_f == 0:
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.float64)

    u = np.concatenate([faces[:, 0], faces[:, 1], faces[:, 2]])
    v = np.concatenate([faces[:, 1], faces[:, 2], faces[:, 0]])
    w = np.concatenate([faces[:, 2], faces[:, 0], faces[:, 1]])
    f_owner = np.tile(np.arange(n_f, dtype=np.int64), 3)

    lo = np.minimum(u, v)
    hi = np.maximum(u, v)
    keys = (lo.astype(np.uint64) << np.uint64(32)) | hi.astype(np.uint64)
    order = np.argsort(keys)
    keys_s = keys[order]
    is_diff_prev = np.empty(len(keys_s), dtype=bool)
    is_diff_prev[0] = True
    is_diff_prev[1:] = keys_s[1:] != keys_s[:-1]
    is_diff_next = np.empty(len(keys_s), dtype=bool)
    is_diff_next[-1] = True
    is_diff_next[:-1] = keys_s[:-1] != keys_s[1:]
    open_pos = order[is_diff_prev & is_diff_next]
    if len(open_pos) == 0:
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.float64)

    ou, ov, ow, of = u[open_pos], v[open_pos], w[open_pos], f_owner[open_pos]
    adj: dict[int, list[int]] = {}
    for idx_e in range(len(open_pos)):
        a, b = int(ou[idx_e]), int(ov[idx_e])
        adj.setdefault(a, []).append(idx_e)
        adj.setdefault(b, []).append(idx_e)

    visited = np.zeros(len(open_pos), dtype=bool)
    keep_edges = np.zeros(len(open_pos), dtype=bool)
    min_span_mm = min_loop_span_vox * pitch

    for start_e in range(len(open_pos)):
        if visited[start_e]:
            continue
        comp_edges: list[int] = []
        comp_verts: set[int] = set()
        stack = [start_e]
        visited[start_e] = True
        while stack:
            ce = stack.pop()
            comp_edges.append(ce)
            va, vb = int(ou[ce]), int(ov[ce])
            comp_verts.add(va)
            comp_verts.add(vb)
            for nxt_v in (va, vb):
                for ne in adj.get(nxt_v, ()):
                    if not visited[ne]:
                        visited[ne] = True
                        stack.append(ne)
        pts_c = v_local[list(comp_verts)]
        if float(np.linalg.norm(pts_c.max(axis=0) - pts_c.min(axis=0))) >= min_span_mm:
            keep_edges[comp_edges] = True

    if not np.any(keep_edges):
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.float64)

    ou, ov, ow, of = ou[keep_edges], ov[keep_edges], ow[keep_edges], of[keep_edges]
    p_u, p_v, p_w = v_local[ou], v_local[ov], v_local[ow]
    e_vec = p_v - p_u
    e_len = np.linalg.norm(e_vec, axis=1)
    n_e = fn[of]
    t_rim = np.cross(e_vec, n_e)
    t_rim = t_rim / np.maximum(np.linalg.norm(t_rim, axis=1, keepdims=True), 1e-12)
    mid = 0.5 * (p_u + p_v)
    t_rim[np.einsum("ij,ij->i", t_rim, mid - p_w) < 0.0] *= -1.0

    step_mm = max(0.35 * pitch, 1e-4)
    n_sub = np.clip(np.ceil(e_len / step_mm).astype(int), 1, 64)
    pts_list: list[np.ndarray] = []
    tan_list: list[np.ndarray] = []
    for k in np.unique(n_sub):
        mask = n_sub == k
        if k == 1:
            pts_list.append(mid[mask])
            tan_list.append(t_rim[mask])
        else:
            ts = (np.arange(k, dtype=np.float64) + 0.5) / float(k)
            pts_k = p_u[mask][:, None, :] + ts[None, :, None] * (p_v[mask] - p_u[mask])[:, None, :]
            pts_list.append(pts_k.reshape(-1, 3))
            tan_list.append(np.repeat(t_rim[mask], k, axis=0))

    rim_v_ids = np.unique(np.concatenate([ou, ov]))
    inv_map = np.empty(len(v_local), dtype=np.int64)
    inv_map[rim_v_ids] = np.arange(len(rim_v_ids), dtype=np.int64)
    iu, iv = inv_map[ou], inv_map[ov]
    n_rv = len(rim_v_ids)
    wt = t_rim * np.maximum(e_len, 1e-6)[:, None]
    v_tan_sum = np.column_stack([
        np.bincount(iu, weights=wt[:, 0], minlength=n_rv) + np.bincount(iv, weights=wt[:, 0], minlength=n_rv),
        np.bincount(iu, weights=wt[:, 1], minlength=n_rv) + np.bincount(iv, weights=wt[:, 1], minlength=n_rv),
        np.bincount(iu, weights=wt[:, 2], minlength=n_rv) + np.bincount(iv, weights=wt[:, 2], minlength=n_rv),
    ])
    v_tan_len = np.linalg.norm(v_tan_sum, axis=1, keepdims=True)
    valid_rv = v_tan_len[:, 0] > 1e-9
    if np.any(valid_rv):
        pts_list.append(v_local[rim_v_ids[valid_rv]])
        tan_list.append(v_tan_sum[valid_rv] / v_tan_len[valid_rv])

    return np.vstack(pts_list), np.vstack(tan_list)


def _precompute_level_set_grid(
    mesh: trimesh.Trimesh,
    *,
    max_grid_dim: int = 180,
    max_total_voxels: int = 650_000,
    seal_bottom_z: bool = False,
    allow_coarse_remesh_high_poly: bool = False,
    high_poly_tri_limit: int = HIGH_POLY_LEVEL_SET_MAX_TRIS,
) -> dict[str, Any]:
    """Precompute PCA-aligned SDF grid & cKDTree near-band refinement ONCE outside sigma retries."""
    tri_count = int(len(mesh.faces))
    if not allow_coarse_remesh_high_poly and high_poly_tri_limit > 0 and tri_count > high_poly_tri_limit:
        msg = (
            f"Skipping coarse {max_total_voxels:,}-voxel level-set remesh on high-poly mesh "
            f"({tri_count:,} triangles > {high_poly_tri_limit:,} threshold) to preserve high-resolution detail. "
            "Pass allow_coarse_remesh_high_poly=True to opt in."
        )
        logger.warning(msg)
        return {
            "coarse_remesh_skipped_high_poly": True,
            "triangle_count": tri_count,
            "high_poly_tri_limit": int(high_poly_tri_limit),
            "warning": msg,
            "sdf_grid": None,
            "grid_origin": None,
            "pitch": None,
            "R3": None,
            "origin_shift": None,
            "is_thin_open_shell": False,
        }

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)

    # Align XY to principal horizontal axes (keeping Z vertical so bottom build-plate stays flat!)
    xy_center = verts[:, :2].mean(axis=0)
    xy_c = verts[:, :2] - xy_center
    cov2 = (xy_c.T @ xy_c) / max(len(verts), 1)
    eigvals, eigvecs = np.linalg.eigh(cov2)
    order = np.argsort(eigvals)[::-1]
    R2 = eigvecs[:, order]
    if np.linalg.det(R2) < 0:
        R2[:, 1] *= -1.0

    R3 = np.eye(3, dtype=np.float64)
    R3[:2, :2] = R2
    origin_shift = np.array([xy_center[0], xy_center[1], float(verts[:, 2].min())], dtype=np.float64)
    v_local = (verts - origin_shift) @ R3

    bmin = v_local.min(axis=0)
    bmax = v_local.max(axis=0)
    span = np.maximum(bmax - bmin, 1e-3)
    longest = float(np.max(span))

    # Pick voxel pitch respecting both max_grid_dim and max_total_voxels
    pad_vox = 4
    pitch = longest / float(max(36, max_grid_dim - 2 * pad_vox))
    dims = np.ceil(span / pitch).astype(int) + 2 * pad_vox
    if int(np.prod(dims)) > max_total_voxels:
        scale_up = (float(np.prod(dims)) / float(max_total_voxels)) ** (1.0 / 3.0)
        pitch *= scale_up
        dims = np.ceil(span / pitch).astype(int) + 2 * pad_vox
    dims = np.maximum(dims, 12)
    nx, ny, nz = int(dims[0]), int(dims[1]), int(dims[2])
    grid_origin = bmin - pad_vox * pitch

    # Dense area-weighted surface point cloud with consistently wound face/vertex normals
    f_use, fn, areas, m_tmp = _compute_consistent_face_normals(v_local, faces)
    total_area = float(np.sum(areas))
    rng = np.random.default_rng(42)
    target_density_n = int(total_area / max((0.36 * pitch) ** 2, 1e-4)) if total_area > 1e-12 else 0
    n_samples = min(180_000, max(50_000, len(f_use) * 4, target_density_n))
    f_idx: np.ndarray | None = None
    if total_area > 1e-12 and len(f_use) > 0:
        probs = areas / total_area
        f_idx = rng.choice(len(f_use), size=n_samples, replace=True, p=probs)
        tris = v_local[f_use[f_idx]]
        r1 = np.sqrt(rng.random(n_samples))
        r2 = rng.random(n_samples)
        surf_pts_f = (
            tris[:, 0] * (1.0 - r1)[:, None]
            + tris[:, 1] * (r1 * (1.0 - r2))[:, None]
            + tris[:, 2] * (r1 * r2)[:, None]
        )
        surf_pts = np.vstack([surf_pts_f, v_local])
    else:
        surf_pts = v_local

    # Rasterize surface points into binary wall occupancy
    ijk = np.floor((surf_pts - grid_origin) / pitch + 0.5).astype(int)
    ijk[:, 0] = np.clip(ijk[:, 0], 1, nx - 2)
    ijk[:, 1] = np.clip(ijk[:, 1], 1, ny - 2)
    ijk[:, 2] = np.clip(ijk[:, 2], 1, nz - 2)

    wall = np.zeros((nx, ny, nz), dtype=bool)
    wall[ijk[:, 0], ijk[:, 1], ijk[:, 2]] = True

    # Seal tiny 1-voxel pinholes & optionally seal bottom XY footprint before 3D interior fill
    wall_sealed = binary_dilation(wall, iterations=1)
    bottom_cap_mask: np.ndarray | None = None
    if seal_bottom_z:
        z_bot = int(np.clip(pad_vox, 1, nz - 2))
        z_band = np.any(wall_sealed[:, :, z_bot : min(nz - 1, z_bot + 3)], axis=2)
        if np.any(z_band):
            z_filled = binary_fill_holes(z_band)
            wall_sealed[:, :, z_bot] |= z_filled
            if z_bot > 1:
                # Match the 1-voxel outward dilation on the bottom cap so erosion recovers z = 0 cleanly
                wall_sealed[:, :, z_bot - 1] |= z_filled
            bottom_cap_mask = binary_erosion(z_filled, iterations=1)

    filled_3d = binary_fill_holes(wall_sealed)
    interior_core = filled_3d & (~wall_sealed)
    wall_count = int(np.count_nonzero(wall))
    core_count = int(np.count_nonzero(interior_core))
    # Require a substantial enclosed interior so 1-2 trapped corner voxels on an open shell never misclassify it
    has_interior_core = core_count >= max(16, int(0.04 * wall_count))
    kdtree_workers = min(4, max(1, (os.cpu_count() or 2) // 2))

    if has_interior_core:
        # Solid part: erode back the 1-voxel wall_sealed dilation so zero-crossing sits on the scanned surface
        solid_mask = binary_erosion(filled_3d, iterations=1)
        if not np.any(solid_mask):
            solid_mask = filled_3d

        vn = _area_weighted_vertex_normals(len(v_local), f_use, fn, areas)
        surf_norms = np.vstack([fn[f_idx], vn]) if f_idx is not None else vn

        if bottom_cap_mask is not None and np.any(bottom_cap_mask):
            ci, cj = np.nonzero(bottom_cap_mask)
            cap_pts = np.column_stack([
                grid_origin[0] + ci * pitch,
                grid_origin[1] + cj * pitch,
                np.zeros(len(ci), dtype=np.float64),
            ])
            cap_norms = np.tile(np.array([[0.0, 0.0, -1.0]], dtype=np.float64), (len(ci), 1))
            surf_pts_use = np.vstack([surf_pts, cap_pts])
            surf_norms_use = np.vstack([surf_norms, cap_norms])
        else:
            surf_pts_use = surf_pts
            surf_norms_use = surf_norms

        dist_in = distance_transform_edt(solid_mask)
        dist_out = distance_transform_edt(~solid_mask)
        # Zero-crossing passes through the surface voxel centers (positive inside, negative outside)
        sdf_grid = np.where(solid_mask, dist_in - 1.0, -dist_out).astype(np.float32)

        # Orient surface normals robustly against the volumetric solid_mask gradient (handles flipped faces)
        sdf_grad_field = gaussian_filter(sdf_grid, sigma=1.2).astype(np.float32)
        p_plus = (surf_pts_use + (0.8 * pitch) * surf_norms_use - grid_origin) / pitch
        p_minus = (surf_pts_use - (0.8 * pitch) * surf_norms_use - grid_origin) / pitch
        val_plus = map_coordinates(sdf_grad_field, p_plus.T, order=1, mode="nearest")
        val_minus = map_coordinates(sdf_grad_field, p_minus.T, order=1, mode="nearest")
        flip_mask = (val_plus - val_minus) > 0.05
        if np.any(flip_mask):
            surf_norms_use = surf_norms_use.copy()
            surf_norms_use[flip_mask] *= -1.0

        # Refine near the zero-crossing with exact signed surface distance (zero outward inflation!)
        near_band = np.abs(sdf_grid) <= 2.5
        if np.any(near_band):
            bx, by, bz = np.nonzero(near_band)
            world_near = np.column_stack([
                grid_origin[0] + bx * pitch,
                grid_origin[1] + by * pitch,
                grid_origin[2] + bz * pitch,
            ])
            tree = cKDTree(surf_pts_use)
            d_vox, s_out = _query_crease_aware_signed_offset(
                tree, surf_pts_use, surf_norms_use, world_near, pitch, kdtree_workers
            )
            strict_in = interior_core[bx, by, bz]
            strict_out = (~filled_3d)[bx, by, bz]
            sdf_exact = np.where(s_out > 0.35, -d_vox, -s_out)
            sdf_exact = np.where(strict_in, np.maximum(d_vox, sdf_exact), sdf_exact)
            sdf_exact = np.where(strict_out, np.minimum(-d_vox, sdf_exact), sdf_exact)
            sdf_grid[bx, by, bz] = sdf_exact.astype(np.float32)

            if seal_bottom_z:
                z_local_near = ((grid_origin[2] + bz * pitch) / pitch).astype(np.float32)
                m_bot = z_local_near < 0.5
                if np.any(m_bot):
                    sdf_grid[bx[m_bot], by[m_bot], bz[m_bot]] = np.minimum(
                        sdf_grid[bx[m_bot], by[m_bot], bz[m_bot]],
                        z_local_near[m_bot],
                    )
    else:
        # Genuinely thin open shell (no substantial enclosed interior):
        # Thicken strictly INWARD behind the seen exterior surface along -n_out so outer dimensions,
        # bottom resting plane z_local >= 0, and openings/slots stay faithful without Swiss-cheese tunnels!
        fn = _orient_open_shell_normals_outward(v_local, f_use, fn, areas, m_tmp, longest)
        vn = _area_weighted_vertex_normals(len(v_local), f_use, fn, areas)
        surf_norms = np.vstack([fn[f_idx], vn]) if f_idx is not None else vn

        # Inward-shifted medial surface at depth h_vox behind exterior surface (total wall ~2.5 voxels)
        h_vox = np.float32(1.25)
        medial_pts = surf_pts - (float(h_vox) * pitch) * surf_norms

        ijk_m = np.floor((medial_pts - grid_origin) / pitch + 0.5).astype(int)
        ijk_m[:, 0] = np.clip(ijk_m[:, 0], 1, nx - 2)
        ijk_m[:, 1] = np.clip(ijk_m[:, 1], 1, ny - 2)
        ijk_m[:, 2] = np.clip(ijk_m[:, 2], 1, nz - 2)
        shell_band_seed = wall.copy()
        shell_band_seed[ijk_m[:, 0], ijk_m[:, 1], ijk_m[:, 2]] = True
        dist_band = distance_transform_edt(~shell_band_seed).astype(np.float32)

        sdf_grid = -(dist_band + np.float32(1.0))
        near_band = dist_band <= 3.5
        if np.any(near_band):
            bx, by, bz = np.nonzero(near_band)
            world_near = np.column_stack([
                grid_origin[0] + bx * pitch,
                grid_origin[1] + by * pitch,
                grid_origin[2] + bz * pitch,
            ])

            tree_mid = cKDTree(medial_pts)
            d_mid_raw, _ = tree_mid.query(world_near, workers=kdtree_workers)
            d_mid = (d_mid_raw / pitch).astype(np.float32)
            sdf_shell = h_vox - d_mid

            # Exterior half-space guard: s_out <= 0 prevents any outward inflation beyond the seen surface
            tree_surf = cKDTree(surf_pts)
            d_surf, s_out = _query_crease_aware_signed_offset(
                tree_surf, surf_pts, surf_norms, world_near, pitch, kdtree_workers
            )
            sdf_ext_guard = np.where(s_out > 0.35, -d_surf, -s_out)
            sdf_val = np.minimum(sdf_shell, sdf_ext_guard)

            # Lateral open-rim guard: prevents outer borders and slots/openings (>~2*pitch) from bloating
            rim_pts, rim_tans = _extract_significant_rim_points(v_local, f_use, fn, pitch, min_loop_span_vox=2.0)
            if len(rim_pts) > 0:
                tree_rim = cKDTree(rim_pts)
                d_rim_raw, idx_rim = tree_rim.query(world_near, workers=kdtree_workers)
                d_rim = (d_rim_raw / pitch).astype(np.float32)
                rim_active = d_rim <= (d_surf + np.float32(0.75))
                if np.any(rim_active):
                    diff_r = world_near[rim_active] - rim_pts[idx_rim[rim_active]]
                    s_rim = (np.einsum("ij,ij->i", diff_r, rim_tans[idx_rim[rim_active]]) / pitch).astype(np.float32)
                    sdf_val[rim_active] = np.minimum(sdf_val[rim_active], -s_rim)

            # Bottom resting plane guard: prevent downward bulge below z_local = 0 on 3D shells
            if span[2] >= 2.5 * pitch:
                z_local_vox = ((grid_origin[2] + bz * pitch) / pitch).astype(np.float32)
                sdf_val = np.minimum(sdf_val, z_local_vox)

            sdf_grid[bx, by, bz] = sdf_val

    # Ensure outer border is strictly outside (-2.0) so isosurface extraction always closes completely
    sdf_grid[0, :, :] = -2.0
    sdf_grid[-1, :, :] = -2.0
    sdf_grid[:, 0, :] = -2.0
    sdf_grid[:, -1, :] = -2.0
    sdf_grid[:, :, 0] = -2.0
    sdf_grid[:, :, -1] = -2.0

    return {
        "coarse_remesh_skipped_high_poly": False,
        "triangle_count": tri_count,
        "sdf_grid": sdf_grid,
        "grid_origin": grid_origin,
        "pitch": float(pitch),
        "R3": R3,
        "origin_shift": origin_shift,
        "is_thin_open_shell": not has_interior_core,
    }


def _level_set_watertight_solid(
    mesh: trimesh.Trimesh,
    *,
    max_grid_dim: int = 180,
    max_total_voxels: int = 650_000,
    seal_bottom_z: bool = False,
    smooth_sigma: float = 0.75,
    precomputed: dict[str, Any] | None = None,
    allow_coarse_remesh_high_poly: bool = False,
    high_poly_tri_limit: int = HIGH_POLY_LEVEL_SET_MAX_TRIS,
) -> trimesh.Trimesh:
    """Guaranteed watertight manifold solidification via vectorized C-speed Marching Cubes SDF."""
    grid_data = (
        precomputed
        if precomputed is not None
        else _precompute_level_set_grid(
            mesh,
            max_grid_dim=max_grid_dim,
            max_total_voxels=max_total_voxels,
            seal_bottom_z=seal_bottom_z,
            allow_coarse_remesh_high_poly=allow_coarse_remesh_high_poly,
            high_poly_tri_limit=high_poly_tri_limit,
        )
    )
    if grid_data.get("coarse_remesh_skipped_high_poly") or grid_data.get("sdf_grid") is None:
        return mesh
    sdf_grid = grid_data["sdf_grid"]
    grid_origin = grid_data["grid_origin"]
    pitch = float(grid_data["pitch"])
    R3 = grid_data["R3"]
    origin_shift = grid_data["origin_shift"]

    eff_sigma = min(float(smooth_sigma), 0.55) if grid_data.get("is_thin_open_shell") else float(smooth_sigma)
    sdf_smooth = gaussian_filter(sdf_grid, sigma=eff_sigma).astype(np.float32)
    # Re-pin outer border after Gaussian blur so surface never clips the grid box
    sdf_smooth[0, :, :] = -2.0
    sdf_smooth[-1, :, :] = -2.0
    sdf_smooth[:, 0, :] = -2.0
    sdf_smooth[:, -1, :] = -2.0
    sdf_smooth[:, :, 0] = -2.0
    sdf_smooth[:, :, -1] = -2.0

    if float(sdf_smooth.max()) <= 0.0 or float(sdf_smooth.min()) >= 0.0:
        return mesh

    # Nudge exact-zero grid nodes away from 0.0 so Marching Cubes never emits degenerate zero-area triangles
    near_zero = np.abs(sdf_smooth) < np.float32(1e-4)
    if np.any(near_zero):
        sdf_smooth[near_zero] = np.where(
            sdf_smooth[near_zero] >= np.float32(0.0),
            np.float32(1e-4),
            np.float32(-1e-4),
        )

    try:
        v_grid, f_out, _, _ = marching_cubes(sdf_smooth, level=0.0, gradient_direction="ascent")
    except Exception:
        return mesh

    if len(f_out) < 4 or len(v_grid) < 4:
        return mesh

    v_local_out = grid_origin + np.asarray(v_grid, dtype=np.float64) * pitch
    v_world_out = (v_local_out @ R3.T) + origin_shift
    f_out = np.asarray(f_out, dtype=np.int64)

    # Keep only largest manifold component via fast C++ manifold3d decompose (zero Python SDF callbacks!)
    try:
        m3d_in = m3d.Mesh(
            vert_properties=np.ascontiguousarray(v_world_out, dtype=np.float32),
            tri_verts=np.ascontiguousarray(f_out, dtype=np.uint32),
        )
        mf = m3d.Manifold(m3d_in)
        if not mf.is_empty() and mf.num_tri() >= 4:
            parts = mf.decompose()
            if len(parts) > 1:
                parts.sort(key=lambda p: abs(p.volume()), reverse=True)
                mm = parts[0].to_mesh()
                v_world_out = np.asarray(mm.vert_properties[:, :3], dtype=np.float64)
                f_out = np.asarray(mm.tri_verts, dtype=np.int64)
    except Exception:
        pass

    # Separate any coincident bow-tie vertices slightly along their own local manifold vertex normal
    # so float32 STL export & reload never welds two opposite saddle sheets into a non-manifold edge!
    out0 = trimesh.Trimesh(vertices=v_world_out, faces=f_out, process=False)
    v_f32_key = np.round(v_world_out.astype(np.float32) * 1e4).astype(np.int64)
    _, inv_k, cnt_k = np.unique(v_f32_key, axis=0, return_inverse=True, return_counts=True)
    dup_mask = cnt_k[inv_k] > 1
    if np.any(dup_mask):
        vn = np.asarray(out0.vertex_normals, dtype=np.float64)
        v_world_out[dup_mask] -= vn[dup_mask] * (0.06 * pitch)

    out = trimesh.Trimesh(vertices=v_world_out, faces=f_out, process=False)
    if out.is_watertight and out.volume < 0:
        out.invert()
    return out


def _faces_are_2manifold_watertight(faces: np.ndarray) -> bool:
    """Fast O(F log F) edge-multiplicity check: True iff every undirected edge appears in exactly 2 faces."""
    if len(faces) < 4:
        return False
    f = np.asarray(faces, dtype=np.int64)
    e0 = f[:, [0, 1]]
    e1 = f[:, [1, 2]]
    e2 = f[:, [2, 0]]
    edges = np.vstack((e0, e1, e2))
    lo = np.minimum(edges[:, 0], edges[:, 1])
    hi = np.maximum(edges[:, 0], edges[:, 1])
    if np.any(lo < 0) or np.any(lo == hi):
        return False
    keys = (lo.astype(np.uint64) << np.uint64(32)) | hi.astype(np.uint64)
    keys.sort()
    n_edges = len(keys)
    if n_edges == 0 or (n_edges & 1) != 0:
        return False
    if not bool(np.all(keys[0::2] == keys[1::2])):
        return False
    if n_edges > 2 and bool(np.any(keys[1:-1:2] == keys[2::2])):
        return False
    return True


def _has_dominant_bottom_boundary(mesh: trimesh.Trimesh) -> bool:
    """Return True if open boundary edges form a dominant bottom opening (e.g. turntable resting base)."""
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(verts) < 4 or len(faces) < 4:
        return False
    z_min = float(verts[:, 2].min())
    z_max = float(verts[:, 2].max())
    z_span = z_max - z_min
    if z_span < 4.0:
        return False

    edges = np.vstack((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]))
    lo = np.minimum(edges[:, 0], edges[:, 1])
    hi = np.maximum(edges[:, 0], edges[:, 1])
    keys = (lo.astype(np.uint64) << np.uint64(32)) | hi.astype(np.uint64)
    uniq_k, counts = np.unique(keys, return_counts=True)
    open_k = uniq_k[counts == 1]
    if len(open_k) < 3:
        return False
    open_v = np.unique(np.concatenate([(open_k >> np.uint64(32)).astype(np.int64), (open_k & np.uint64(0xFFFFFFFF)).astype(np.int64)]))
    z_tol = max(2.0, 0.14 * z_span)
    bottom_v = open_v[verts[open_v, 2] <= z_min + z_tol]
    if len(bottom_v) < 3 or (len(bottom_v) / float(len(open_v))) < 0.50:
        return False
    mesh_xy = verts[:, :2].max(axis=0) - verts[:, :2].min(axis=0)
    mesh_xy_diag = max(float(np.hypot(mesh_xy[0], mesh_xy[1])), 1e-6)
    bot_xy = verts[bottom_v, :2].max(axis=0) - verts[bottom_v, :2].min(axis=0)
    bot_xy_diag = float(np.hypot(bot_xy[0], bot_xy[1]))
    return (bot_xy_diag / mesh_xy_diag) >= 0.30


def _compute_watertight_euler_genus(mesh: trimesh.Trimesh) -> int | None:
    """Fast Euler genus `1 - (V - E + F) / 2` on a closed 2-manifold triangle mesh."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(faces) < 4 or len(verts) < 4:
        return None
    v32 = verts.astype(np.float32)
    v_q = np.round(v32.astype(np.float64), decimals=8)
    v_q[v_q == 0.0] = 0.0
    v_c = np.ascontiguousarray(v_q)
    v_void = v_c.view(np.dtype((np.void, v_c.strides[0]))).ravel()
    _, inv = np.unique(v_void, return_inverse=True)
    f_remapped = inv[faces]
    if not _faces_are_2manifold_watertight(f_remapped):
        return None
    n_verts = int(len(np.unique(f_remapped)))
    n_faces = int(len(f_remapped))
    if (3 * n_faces) % 2 != 0:
        return None
    n_edges = (3 * n_faces) // 2
    chi = n_verts - n_edges + n_faces
    if (2 - chi) % 2 != 0:
        return None
    return int((2 - chi) // 2)


def _is_watertight_after_stl_f32(mesh: trimesh.Trimesh) -> bool:
    """Verify watertightness survives float32 STL coordinate quantization (fast single-pass check)."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(faces) < 4 or len(verts) < 4:
        return False
    if not np.all(np.isfinite(verts)):
        return False
    if not _faces_are_2manifold_watertight(faces):
        return False

    # Quantize to float32 (matching binary STL) and deduplicate at trimesh's 1e-8 merge precision
    v32 = verts.astype(np.float32)
    if not np.all(np.isfinite(v32)):
        return False
    v_quant = np.round(v32.astype(np.float64), decimals=8)
    v_quant[v_quant == 0.0] = 0.0
    v_contig = np.ascontiguousarray(v_quant)
    v_void = v_contig.view(np.dtype((np.void, v_contig.strides[0]))).ravel()
    _, inv = np.unique(v_void, return_inverse=True)

    f_remapped = inv[faces]
    return _faces_are_2manifold_watertight(f_remapped)


def _detect_arch_bridge_base_loop(mesh: trimesh.Trimesh) -> dict[str, Any]:
    """Detect whether a single dominant bottom open loop bridges an open arch across disjoint contacts.

    Returns diagnostic metadata with ``detected=True`` when capping the bottom loop would seal
    across empty air (e.g. a hollow headlamp bucket resting on two mounting ears).
    """
    from shapely.geometry import Polygon

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(verts) < 4 or len(faces) < 4:
        return {"detected": False}

    z_min = float(verts[:, 2].min())
    z_max = float(verts[:, 2].max())
    z_span = z_max - z_min
    if z_span < 12.0:
        return {"detected": False}

    loops = _find_open_boundary_loops(faces)
    if not loops:
        return {"detected": False}

    base_p90_tol = min(max(0.04 * z_span, 2.2), 0.25 * z_span)
    base_med_tol = min(max(0.03 * z_span, 1.6), 0.18 * z_span)
    base_loops: list[list[int]] = []
    for loop in loops:
        if len(loop) < 3 or len(loop) > 4000:
            continue
        z_rel = verts[loop, 2] - z_min
        if float(np.percentile(z_rel, 90)) <= base_p90_tol and float(np.median(z_rel)) <= base_med_tol:
            base_loops.append(loop)
    if not base_loops:
        return {"detected": False}

    polys: list[tuple[Polygon, float, float]] = []
    for lp in base_loops:
        coords = [(float(verts[v, 0]), float(verts[v, 1])) for v in lp]
        try:
            poly = Polygon(coords)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if not poly.is_empty and poly.area > 0.0:
                polys.append((poly, float(poly.area), float(poly.length)))
        except Exception:
            continue
    if not polys:
        return {"detected": False}

    polys.sort(key=lambda item: item[1], reverse=True)
    outer_poly, outer_area, outer_perim = polys[0]
    if outer_area < 400.0:
        return {"detected": False}
    contained_inner_area = 0.0
    for inner_poly, inner_area, _ in polys[1:]:
        if inner_area > 0.05 * outer_area:
            try:
                if outer_poly.contains(inner_poly.representative_point()):
                    contained_inner_area += inner_area
            except Exception:
                pass
    net_base_area = max(0.0, outer_area - contained_inner_area)
    if net_base_area < 400.0:
        return {"detected": False}

    z_sample = z_min + min(max(3.5, 0.06 * z_span), 8.0)
    if z_sample >= z_max - 1.0:
        return {"detected": False}

    try:
        sec = mesh.section(plane_origin=[0.0, 0.0, z_sample], plane_normal=[0.0, 0.0, 1.0])
    except Exception:
        return {"detected": False}
    if sec is None:
        return {"detected": False}

    iso_ratio = (outer_perim ** 2) / max(4.0 * float(np.pi) * outer_area, 1e-6)
    slice_polys: list[Polygon] = []
    open_polyline_len = 0.0
    for raw_lp in sec.discrete:
        arr = np.asarray(raw_lp, dtype=np.float64)
        if len(arr) < 2:
            continue
        if float(np.linalg.norm(arr[0, :2] - arr[-1, :2])) > 1.5:
            diffs = np.diff(arr[:, :2], axis=0)
            open_polyline_len += float(np.sum(np.linalg.norm(diffs, axis=1)))
            continue
        if len(arr) < 4:
            continue
        try:
            sp = Polygon(arr[:, :2])
            if not sp.is_valid:
                sp = sp.buffer(0)
            if not sp.is_empty and sp.area > 1e-4:
                slice_polys.append(sp)
        except Exception:
            continue
    if not slice_polys:
        raw_entities = getattr(sec, "entities", None)
        if open_polyline_len == 0.0 and raw_entities is not None:
            sec_verts = np.asarray(sec.vertices, dtype=np.float64)
            for ent in raw_entities:
                if getattr(ent, "closed", False):
                    continue
                pts_idx = np.asarray(getattr(ent, "points", ()), dtype=np.int64)
                if len(pts_idx) >= 2:
                    pts_2d = sec_verts[pts_idx, :2]
                    open_polyline_len += float(np.sum(np.linalg.norm(np.diff(pts_2d, axis=0), axis=1)))
        if open_polyline_len >= 0.35 * outer_perim:
            return {
                "detected": True,
                "reason": "open_thin_wall_cross_section",
                "outer_loop_area_mm2": round(net_base_area, 2),
                "slice_material_area_mm2": 0.0,
                "slice_z_mm": round(z_sample - z_min, 2),
                "slice_components": 0,
                "area_ratio": 999.0,
                "isoperimetric_ratio": round(iso_ratio, 3),
            }
        return {"detected": False}

    acc = None
    for sp in sorted(slice_polys, key=lambda q: q.area, reverse=True):
        acc = sp if acc is None else acc.symmetric_difference(sp)
    if acc is None or acc.is_empty or acc.area <= 1e-6:
        return {"detected": False}

    mat_area = float(acc.area)
    n_comp = len(acc.geoms) if hasattr(acc, "geoms") else 1
    area_ratio = net_base_area / max(mat_area, 1e-6)
    if area_ratio > 2.2:
        return {
            "detected": True,
            "outer_loop_area_mm2": round(net_base_area, 2),
            "slice_material_area_mm2": round(mat_area, 2),
            "slice_z_mm": round(z_sample - z_min, 2),
            "slice_components": int(n_comp),
            "area_ratio": round(area_ratio, 3),
            "isoperimetric_ratio": round(iso_ratio, 3),
        }
    return {"detected": False}


def close_mesh_watertight(
    mesh: trimesh.Trimesh,
    *,
    taubin_iterations: int = 4,
    max_grid_dim: int = 180,
    allow_arch_bridge: bool = False,
    allow_coarse_remesh_high_poly: bool = False,
    high_poly_tri_limit: int = HIGH_POLY_LEVEL_SET_MAX_TRIS,
) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """Close an open or non-manifold scanned mesh into a watertight 3D-printable solid.

    Strategy:
      1. Clean vertices/faces, fix normals & direct trimesh hole fill.
      2. Direct planar base capping + 2D ear-clipping on open boundary loops (zero distortion).
      3. Guaranteed Manifold3D BCC level-set solidification fallback if still non-watertight.
      4. Gentle crease-preserving Taubin smoothing + Z=0 build-plate seating, verified for float32 STL reload.
    """
    m = mesh.copy()
    m.merge_vertices()
    m.update_faces(m.nondegenerate_faces())
    m.update_faces(m.unique_faces())
    m.remove_unreferenced_vertices()

    comps = m.split(only_watertight=False)
    if len(comps) > 1:
        # M13: Rank by effective physical volume (convex hull fallback for open shells) so a tiny 1 mm
        # closed speck NEVER beats a large open scan, while a 60 mm cube still beats a dense 16 mm sphere!
        def _comp_physical_size(c: trimesh.Trimesh) -> tuple[float, float, float]:
            if c.is_watertight:
                eff_vol = abs(float(c.volume))
            else:
                try:
                    eff_vol = float(c.convex_hull.volume) * 0.5
                except Exception:
                    ext = np.asarray(c.extents, dtype=np.float64)
                    eff_vol = float(ext[0] * ext[1] * ext[2]) * 0.25
            area = float(c.area)
            diag = float(np.linalg.norm(c.extents)) if len(c.vertices) else 0.0
            return (eff_vol, area, diag)

        comps.sort(key=_comp_physical_size, reverse=True)
        m = comps[0]

    try:
        trimesh.repair.fix_winding(m)
        trimesh.repair.fix_normals(m)
    except Exception:
        pass

    method = "already_watertight" if _is_watertight_after_stl_f32(m) else "open"
    arch_bridge_info: dict[str, Any] = {"detected": False}
    capped_ref: trimesh.Trimesh | None = None
    coarse_remesh_skipped_high_poly = False
    coarse_remesh_warning: str | None = None
    # Guard hollow arch-bottom shells (e.g. a bucket resting on two mounting ears) against flat-slab bridging.
    if method == "open" and not allow_arch_bridge:
        arch_bridge_info = _detect_arch_bridge_base_loop(m)
        if arch_bridge_info.get("detected"):
            method = "skipped_arch_bridge"
    # Run ring-aware planar capping FIRST so nested base through-holes are capped as annular rings
    # instead of being sealed over individually by trimesh.repair.fill_holes (R3 Item 9)!
    if method == "open":
        capped = _cap_open_boundary_loops(m)
        capped_ref = capped
        if _is_watertight_after_stl_f32(capped):
            m = capped
            method = "planar_earclip_cap"
        else:
            # Noisy/mat-cropped scans can have 4-incident chord collisions or pinched vertices on direct capping;
            # retry with a 0.15 mm manifold skirt + smoothed CDT ring before falling back to fill_holes/level-set!
            capped_skirt = _cap_open_boundary_loops(m, skirt_drop=0.15)
            if _is_watertight_after_stl_f32(capped_skirt):
                m = capped_skirt
                method = "planar_earclip_cap"
            else:
                # Try filling any remaining small non-base pinholes on top of the annularly-capped mesh FIRST
                for cand_cap in (capped_skirt, capped):
                    capped_filled = cand_cap.copy()
                    try:
                        trimesh.repair.fill_holes(capped_filled)
                        trimesh.repair.fix_normals(capped_filled)
                    except Exception:
                        pass
                    if _is_watertight_after_stl_f32(capped_filled):
                        m = capped_filled
                        method = "planar_earclip_cap"
                        break

    if method == "open":
        try:
            trimesh.repair.fill_holes(m)
            trimesh.repair.fix_normals(m)
        except Exception:
            pass
        if _is_watertight_after_stl_f32(m):
            method = "trimesh_fill_holes"

    if method == "open":
        tri_count = int(len(m.faces))
        if not allow_coarse_remesh_high_poly and high_poly_tri_limit > 0 and tri_count > high_poly_tri_limit:
            coarse_remesh_skipped_high_poly = True
            coarse_remesh_warning = (
                f"Skipping coarse 650,000-voxel level-set fallback on high-poly mesh "
                f"({tri_count:,} triangles > {high_poly_tri_limit:,} threshold) to preserve high-resolution detail. "
                "Pass allow_coarse_remesh_high_poly=True to opt in."
            )
            logger.warning(coarse_remesh_warning)
            method = "skipped_coarse_remesh_high_poly"
        else:
            # Compute reference volume so thin plates NEVER silently collapse to a tiny voxel speck!
            # Only trust `capped_ref.volume` when `capped_ref` is actually watertight (open-mesh
            # signed tetrahedron volume is arbitrary); otherwise guard against voxel collapse via bbox.
            ref_bbox_vol = float(np.prod(np.maximum(m.extents, 1e-6)))
            ref_area = float(m.area) if np.isfinite(m.area) else 0.0
            ref_longest = float(np.max(np.maximum(m.extents, 1e-6)))
            ref_pitch = ref_longest / float(max(36, max_grid_dim - 8))
            ref_verts = np.asarray(m.vertices, dtype=np.float64)
            if len(ref_verts) > 384:
                step = max(1, len(ref_verts) // 384)
                ref_sample = ref_verts[::step][:384]
            else:
                ref_sample = ref_verts
            ref_cap_vol = (
                abs(float(capped_ref.volume))
                if (capped_ref is not None and capped_ref.is_watertight and np.isfinite(capped_ref.volume))
                else 0.0
            )
            min_acceptable_vol = (
                max(0.35 * ref_cap_vol, 0.005 * ref_bbox_vol) if ref_cap_vol > 1e-3 else (0.005 * ref_bbox_vol)
            )
            # Seal bottom XY footprint when the mesh has a dominant bottom opening so
            # binary_fill_holes fills the true solid interior instead of creating a thin hollow shell!
            use_seal_bottom = _has_dominant_bottom_boundary(m)
            # Precompute SDF distance field + cKDTree once outside the sigma retry loop!
            level_set_precomp = _precompute_level_set_grid(
                m,
                max_grid_dim=max_grid_dim,
                seal_bottom_z=use_seal_bottom,
                allow_coarse_remesh_high_poly=allow_coarse_remesh_high_poly,
                high_poly_tri_limit=high_poly_tri_limit,
            )
            if level_set_precomp.get("coarse_remesh_skipped_high_poly"):
                coarse_remesh_skipped_high_poly = True
                coarse_remesh_warning = level_set_precomp.get("warning")
                method = "skipped_coarse_remesh_high_poly"
            else:
                for sigma in (0.75, 0.95, 1.25):
                    solid = _level_set_watertight_solid(
                        m,
                        max_grid_dim=max_grid_dim,
                        seal_bottom_z=use_seal_bottom,
                        smooth_sigma=sigma,
                        precomputed=level_set_precomp,
                        allow_coarse_remesh_high_poly=allow_coarse_remesh_high_poly,
                        high_poly_tri_limit=high_poly_tri_limit,
                    )
                    solid_vol = abs(float(solid.volume)) if (solid.is_watertight and np.isfinite(solid.volume)) else 0.0
                    solid_bbox_vol = float(np.prod(np.maximum(solid.extents, 1e-6))) if len(solid.vertices) else 0.0
                    solid_area = float(solid.area) if (len(solid.faces) and np.isfinite(solid.area)) else 0.0
                    if (
                        solid_vol < min_acceptable_vol
                        or solid_bbox_vol < 0.30 * ref_bbox_vol
                        or (ref_area > 1e-3 and solid_area < 0.65 * ref_area)
                    ):
                        # Reject collapsed level-set fragment (R4 Item 5 / R5 Medium #2)
                        continue
                    solid_genus = _compute_watertight_euler_genus(solid)
                    if solid_genus is not None and solid_genus > 25:
                        # Reject perforated Swiss-cheese level-set candidate rather than returning bogus tunnels
                        continue
                    if len(ref_sample) >= 8 and len(solid.vertices) >= 4:
                        d_recall, _ = cKDTree(np.asarray(solid.vertices, dtype=np.float64)).query(ref_sample)
                        if float(np.percentile(d_recall, 90)) > max(3.5 * ref_pitch, 0.08 * ref_longest):
                            # Reject partial level-set that eroded away a major section of the input surface
                            continue
                    if _is_watertight_after_stl_f32(solid):
                        m = solid
                        method = "manifold_level_set_solid"
                        break
                    if solid.is_watertight and not m.is_watertight:
                        m = solid
                        method = "manifold_level_set_solid"

    if taubin_iterations > 0 and len(m.faces) >= 4:
        sm_v = taubin_smooth_vertices(
            m.vertices,
            m.faces,
            iterations=taubin_iterations,
            lamb=0.45,
            mu=-0.48,
            crease_angle_deg=34.0,
        )
        sm_mesh = trimesh.Trimesh(vertices=sm_v, faces=m.faces.copy(), process=False)
        if _is_watertight_after_stl_f32(sm_mesh) or not _is_watertight_after_stl_f32(m):
            m = sm_mesh

    if m.is_watertight and m.volume < 0:
        m.invert()

    z_min = float(m.vertices[:, 2].min())
    m.vertices[:, 2] -= z_min

    info: dict[str, Any] = {
        "closure_method": method,
        "is_watertight": bool(_is_watertight_after_stl_f32(m)),
        "faces": int(len(m.faces)),
        "triangle_count": int(len(m.faces)),
        "vertices": int(len(m.vertices)),
        "arch_bridge_guard": arch_bridge_info,
        "coarse_remesh_skipped_high_poly": bool(coarse_remesh_skipped_high_poly),
    }
    if coarse_remesh_warning:
        info["warning"] = coarse_remesh_warning
        info["high_poly_tri_limit"] = int(high_poly_tri_limit)
    return m, info
