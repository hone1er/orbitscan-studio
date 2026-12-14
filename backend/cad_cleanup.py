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

from pathlib import Path
from typing import Any

import manifold3d as m3d
import numpy as np
from scipy.sparse import csr_matrix
import trimesh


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

        # Simple greedy peak clustering by coordinate proximity (bin ~0.6 mm)
        order = np.argsort(coords)
        sorted_idx = aligned_idx[order]
        sorted_coords = coords[order]
        sorted_areas = areas[order]

        clusters: list[list[int]] = []
        current_cluster = [0]
        for i in range(1, len(sorted_coords)):
            if sorted_coords[i] - sorted_coords[current_cluster[-1]] <= max(dist_tol_mm * 1.5, 0.5):
                current_cluster.append(i)
            else:
                clusters.append(current_cluster)
                current_cluster = [i]
        clusters.append(current_cluster)

        for cl in clusters:
            cl_areas = sorted_areas[cl]
            cl_area_sum = float(np.sum(cl_areas))
            if cl_area_sum < min_area_fraction * total_area:
                continue
            cl_coords = sorted_coords[cl]
            plane_level = float(np.sum(cl_coords * cl_areas) / cl_area_sum)

            cl_faces = sorted_idx[cl]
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


def detect_vertical_metric_holes(
    mesh: trimesh.Trimesh,
    *,
    hole_tol_mm: float = 0.45,
    max_circularity_err: float = 0.14,
) -> list[dict[str, Any]]:
    """
    Slice horizontal planes through `mesh`, locate circular interior bores, and
    match them to standard metric clearance hole sizes (M2..M8).
    """
    z_min, z_max = float(mesh.bounds[0][2]), float(mesh.bounds[1][2])
    height = z_max - z_min
    if height < 0.8:
        return []

    slice_fracs = [0.22, 0.50, 0.78]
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
            # Ensure closed loop (drop duplicate closing point if present)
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
        # Require presence in at least 2 slices if height >= 3 mm
        if height >= 3.0 and len(cl) < 2:
            continue
        cx = float(np.mean([d[0] for d in cl]))
        cy = float(np.mean([d[1] for d in cl]))
        meas_d = float(np.mean([d[2] for d in cl]))
        circ_err = float(np.mean([d[3] for d in cl]))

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
    """Cleanly re-bore exact circular cylinders for matched metric holes."""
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
        bore_h = (z_max - z_min) + 2.0

        cyls = []
        for h in holes:
            cx, cy = h["center_xy_mm"]
            r = float(h["target_diameter_mm"]) / 2.0
            c = _make_m3d_cylinder(bore_h, r, segments=64).translate([cx, cy, z_min - 1.0])
            cyls.append(c)

        cutter = (
            cyls[0]
            if len(cyls) == 1
            else m3d.Manifold.batch_boolean(cyls, m3d.OpType.Add)
        )
        res = mf - cutter
        if res.status() != m3d.Error.NoError or res.volume() <= 1e-3:
            return mesh, 0

        mm = res.to_mesh()
        out = trimesh.Trimesh(
            vertices=np.asarray(mm.vert_properties[:, :3], dtype=np.float64),
            faces=np.asarray(mm.tri_verts, dtype=np.int64),
            process=False,
        )
        return out, len(holes)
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
    rebore_metric_holes: bool = True,
    hole_tol_mm: float = 0.45,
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
    }
