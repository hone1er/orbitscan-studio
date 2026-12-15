# SPDX-License-Identifier: AGPL-3.0-or-later
"""FDM orientation analysis, mesh print-defect repair, slicer simplification, and FreeCAD STEP export.

The print-readiness gates live in `meshkit.mesh_checks`, the fit checks in `meshkit.fit`; both are re-exported here."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import warnings
from typing import Any

import manifold3d
import numpy as np
import pymeshlab
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components as csgraph_connected_components
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation
from shapely.geometry import MultiPoint
import trimesh

from meshkit.evidence import staged_outputs
from meshkit.fit import audit_mating_fit  # noqa: F401  (re-exported)
from meshkit.io_utils import export_trimesh, load_trimesh, to_json_safe
from meshkit.mesh_checks import audit_wall_thickness, edge_counts, strict_mesh_qa

try:
    import igl
except ImportError:  # pragma: no cover - igl is installed in the project venv
    igl = None

__all__ = [
    "strict_mesh_qa",
    "audit_wall_thickness",
    "audit_mating_fit",
    "analyze_fdm_dfam",
    "rank_print_orientations",
    "repair_mesh_print_defects",
    "collapse_short_edges_safe",
    "repair_mesh_local",
    "simplify_for_slicer",
    "export_and_verify_step",
]

DEFAULT_FREECADCMD = "/Applications/FreeCAD.app/Contents/Resources/bin/freecadcmd"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _triangle_areas(vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Compute per-face triangle areas without mutating a Trimesh cache."""
    if len(faces) == 0:
        return np.empty((0,), dtype=np.float64)
    tris = vertices[faces]
    cross = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    return 0.5 * np.linalg.norm(cross, axis=1)


def _build_vertex_adjacency(faces: np.ndarray, n_verts: int) -> list[set[int]]:
    adj: list[set[int]] = [set() for _ in range(n_verts)]
    for a, b, c in faces:
        ia, ib, ic = int(a), int(b), int(c)
        adj[ia].add(ib)
        adj[ia].add(ic)
        adj[ib].add(ia)
        adj[ib].add(ic)
        adj[ic].add(ia)
        adj[ic].add(ib)
    return adj


def _clean_compact_mesh(vertices: np.ndarray, faces: np.ndarray) -> trimesh.Trimesh:
    """Drop degenerate index-repeated faces and unreferenced vertices."""
    if len(faces) == 0:
        return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    valid = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 2] != faces[:, 0])
    faces = faces[valid]
    if len(faces) == 0:
        return trimesh.Trimesh(vertices=np.empty((0, 3)), faces=np.empty((0, 3), dtype=np.int64), process=False)
    used, inverse = np.unique(faces.reshape(-1), return_inverse=True)
    new_verts = vertices[used]
    new_faces = inverse.reshape(-1, 3)
    mesh = trimesh.Trimesh(vertices=new_verts, faces=new_faces, process=False)
    mesh.merge_vertices()
    return mesh


def _collapse_edge_if_safe(
    vertices: np.ndarray,
    faces: np.ndarray,
    u: int,
    v: int,
    keep_u_pos: bool = False,
) -> tuple[np.ndarray, np.ndarray, bool]:
    """Collapse edge (u, v) -> u when it satisfies the manifold link condition."""
    if u == v:
        return vertices, faces, False
    # Check incident faces and common neighbors
    mask_u = np.any(faces == u, axis=1)
    mask_v = np.any(faces == v, axis=1)
    shared_faces = mask_u & mask_v
    shared_count = int(np.sum(shared_faces))
    if shared_count == 0 or shared_count > 2:
        return vertices, faces, False

    neigh_u = set(np.unique(faces[mask_u]).tolist()) - {u, v}
    neigh_v = set(np.unique(faces[mask_v]).tolist()) - {u, v}
    common_neighbors = neigh_u & neigh_v
    if len(common_neighbors) != shared_count:
        return vertices, faces, False

    new_verts = vertices.copy()
    if not keep_u_pos:
        new_verts[u] = 0.5 * (vertices[u] + vertices[v])

    new_faces = faces.copy()
    new_faces[new_faces == v] = u
    valid = (
        (new_faces[:, 0] != new_faces[:, 1])
        & (new_faces[:, 1] != new_faces[:, 2])
        & (new_faces[:, 2] != new_faces[:, 0])
    )
    new_faces = new_faces[valid]
    return new_verts, new_faces, True


def _flip_shared_edge(
    faces: np.ndarray,
    f0_idx: int,
    f1_idx: int,
    a: int,
    b: int,
) -> tuple[np.ndarray, bool]:
    """Flip shared edge (a, b) between triangles f0_idx and f1_idx -> (c, d) preserving winding."""
    f0 = faces[f0_idx].tolist()
    f1 = faces[f1_idx].tolist()
    opp0 = [x for x in f0 if x not in (a, b)]
    opp1 = [x for x in f1 if x not in (a, b)]
    if len(opp0) != 1 or len(opp1) != 1:
        return faces, False
    c = opp0[0]
    d = opp1[0]
    if c == d:
        return faces, False

    # Prevent duplicate edge (c, d)
    edge_cd = (min(c, d), max(c, d))
    e0 = np.sort(faces[:, [0, 1]], axis=1)
    e1 = np.sort(faces[:, [1, 2]], axis=1)
    e2 = np.sort(faces[:, [2, 0]], axis=1)
    all_e = np.vstack([e0, e1, e2])
    if np.any((all_e[:, 0] == edge_cd[0]) & (all_e[:, 1] == edge_cd[1])):
        return faces, False

    # Determine directed order of (a, b) in f0
    pos_a = f0.index(a)
    if f0[(pos_a + 1) % 3] == b:
        # f0 is (a, b, c) and f1 is (b, a, d)
        new_f0 = [a, d, c]
        new_f1 = [d, b, c]
    else:
        # f0 is (b, a, c) and f1 is (a, b, d)
        new_f0 = [b, d, c]
        new_f1 = [d, a, c]

    new_faces = faces.copy()
    new_faces[f0_idx] = new_f0
    new_faces[f1_idx] = new_f1
    return new_faces, True


def _repair_degenerate_triangles(
    mesh: trimesh.Trimesh,
    degen_area: float = 1e-6,
    max_passes: int = 5,
) -> tuple[trimesh.Trimesh, dict[str, int]]:
    """Collapse needle short edges and flip cap long edges on triangles with area < degen_area."""
    stats = {"collapsed_needles": 0, "flipped_caps": 0}
    verts = np.asarray(mesh.vertices, dtype=np.float64).copy()
    faces = np.asarray(mesh.faces, dtype=np.int64).copy()

    for _ in range(max_passes):
        if len(faces) == 0:
            break
        areas = _triangle_areas(verts, faces)
        degen_idxs = np.where(areas < degen_area)[0]
        if len(degen_idxs) == 0:
            break

        changed = False
        # Process worst (smallest area) first
        order = degen_idxs[np.argsort(areas[degen_idxs])]
        for fi in order:
            if fi >= len(faces):
                continue
            tri_idx = faces[fi]
            if len({int(tri_idx[0]), int(tri_idx[1]), int(tri_idx[2])}) < 3:
                continue
            p0, p1, p2 = verts[tri_idx[0]], verts[tri_idx[1]], verts[tri_idx[2]]
            area = 0.5 * float(np.linalg.norm(np.cross(p1 - p0, p2 - p0)))
            if area >= degen_area:
                continue

            edge_pairs = [
                (int(tri_idx[0]), int(tri_idx[1]), float(np.linalg.norm(p1 - p0))),
                (int(tri_idx[1]), int(tri_idx[2]), float(np.linalg.norm(p2 - p1))),
                (int(tri_idx[2]), int(tri_idx[0]), float(np.linalg.norm(p0 - p2))),
            ]
            edge_pairs.sort(key=lambda item: item[2])
            short_u, short_v, short_len = edge_pairs[0]
            long_u, long_v, long_len = edge_pairs[2]

            # Classify needle vs cap
            is_needle = long_len <= 1e-12 or (short_len / long_len) < 0.25 or short_len < 1e-3
            if is_needle:
                verts2, faces2, ok = _collapse_edge_if_safe(verts, faces, short_u, short_v, keep_u_pos=False)
                if ok:
                    verts, faces = verts2, faces2
                    stats["collapsed_needles"] += 1
                    changed = True
                    break
            else:
                # Cap triangle: flip longest edge with its unique opposing face
                inc = np.where(
                    np.any(faces == long_u, axis=1) & np.any(faces == long_v, axis=1)
                )[0]
                others = [int(idx) for idx in inc if int(idx) != int(fi)]
                if len(others) == 1:
                    fj = others[0]
                    faces2, ok = _flip_shared_edge(faces, int(fi), fj, long_u, long_v)
                    if ok:
                        new_a = _triangle_areas(verts, faces2[[int(fi), fj]])
                        if float(new_a.min()) > area:
                            faces = faces2
                            stats["flipped_caps"] += 1
                            changed = True
                            break
                # Fallback: try collapsing shortest edge safely
                verts2, faces2, ok = _collapse_edge_if_safe(verts, faces, short_u, short_v, keep_u_pos=False)
                if ok:
                    verts, faces = verts2, faces2
                    stats["collapsed_needles"] += 1
                    changed = True
                    break

        if not changed:
            break

    return _clean_compact_mesh(verts, faces), stats


def _unfold_knife_edges(
    mesh: trimesh.Trimesh,
    knife_angle_deg: float = 150.0,
    max_passes: int = 8,
) -> tuple[trimesh.Trimesh, dict[str, int]]:
    """Collapse or flip folded-over triangle pairs whose dihedral angle exceeds knife_angle_deg."""
    stats = {"collapsed_knife_folds": 0, "flipped_knife_folds": 0}
    knife_rad = math.radians(knife_angle_deg)
    cur = mesh.copy()

    for _ in range(max_passes):
        if len(cur.faces) == 0:
            break
        angles = cur.face_adjacency_angles
        if len(angles) == 0:
            break
        bad_pairs = np.where(angles > knife_rad)[0]
        if len(bad_pairs) == 0:
            break

        # Order worst dihedral angle / smallest triangle first
        adj = cur.face_adjacency[bad_pairs]
        adj_edges = cur.face_adjacency_edges[bad_pairs]
        areas = cur.area_faces
        pair_min_area = np.minimum(areas[adj[:, 0]], areas[adj[:, 1]])
        order = np.lexsort((-angles[bad_pairs], pair_min_area))

        verts = np.asarray(cur.vertices, dtype=np.float64).copy()
        faces = np.asarray(cur.faces, dtype=np.int64).copy()
        changed = False

        for k in order:
            f0, f1 = int(adj[k, 0]), int(adj[k, 1])
            ea, eb = int(adj_edges[k, 0]), int(adj_edges[k, 1])
            smaller_f = f0 if areas[f0] <= areas[f1] else f1
            tri = faces[smaller_f]
            opp_list = [int(v) for v in tri if int(v) not in (ea, eb)]
            if len(opp_list) != 1:
                continue
            opp = opp_list[0]

            # Candidate 1: collapse shortest edge of the smaller folded face toward the larger face's vertex
            edges_small = [
                (ea, opp, float(np.linalg.norm(verts[opp] - verts[ea]))),
                (eb, opp, float(np.linalg.norm(verts[opp] - verts[eb]))),
                (ea, eb, float(np.linalg.norm(verts[eb] - verts[ea]))),
            ]
            edges_small.sort(key=lambda x: x[2])
            collapsed = False
            for u, v, _ in edges_small:
                # Keep the vertex on the shared ridge/larger face fixed when collapsing opp -> ridge
                keep_u = u in (ea, eb) and v == opp
                verts2, faces2, ok = _collapse_edge_if_safe(verts, faces, u, v, keep_u_pos=keep_u)
                if ok:
                    cand = _clean_compact_mesh(verts2, faces2)
                    cand_bad = int(np.sum(cand.face_adjacency_angles > knife_rad)) if len(cand.face_adjacency_angles) else 0
                    if cand_bad < len(bad_pairs):
                        cur = cand
                        stats["collapsed_knife_folds"] += 1
                        changed = True
                        collapsed = True
                        break
            if collapsed:
                break

            # Candidate 2: flip shared edge (ea, eb) if it reduces folded count
            faces2, ok = _flip_shared_edge(faces, f0, f1, ea, eb)
            if ok:
                cand = _clean_compact_mesh(verts, faces2)
                cand_bad = int(np.sum(cand.face_adjacency_angles > knife_rad)) if len(cand.face_adjacency_angles) else 0
                if cand_bad < len(bad_pairs):
                    cur = cand
                    stats["flipped_knife_folds"] += 1
                    changed = True
                    break

        if not changed:
            break

    return cur, stats


def _strip_nonmanifold_fin_faces(mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, int]:
    """Remove dangling fin faces that touch both a non-manifold edge and a boundary edge."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(faces) == 0:
        return mesh, 0
    uniq_e, counts = edge_counts(faces)
    nm_set = {tuple(e) for e in uniq_e[counts > 2].tolist()}
    bnd_set = {tuple(e) for e in uniq_e[counts == 1].tolist()}
    if not nm_set or not bnd_set:
        return mesh, 0

    keep = np.ones(len(faces), dtype=bool)
    removed = 0
    for i, (a, b, c) in enumerate(faces):
        tri_edges = [
            (min(int(a), int(b)), max(int(a), int(b))),
            (min(int(b), int(c)), max(int(b), int(c))),
            (min(int(c), int(a)), max(int(c), int(a))),
        ]
        if any(e in nm_set for e in tri_edges) and any(e in bnd_set for e in tri_edges):
            keep[i] = False
            removed += 1
    if removed == 0:
        return mesh, 0
    return _clean_compact_mesh(np.asarray(mesh.vertices, dtype=np.float64), faces[keep]), removed


def _pymeshlab_repair_pass(
    mesh: trimesh.Trimesh,
    remove_degenerate: bool = True,
    fix_nonmanifold: bool = True,
    unfold_knife_edges: bool = True,
) -> tuple[trimesh.Trimesh, list[str]]:
    """Run pymeshlab non-manifold, self-intersection, and hole-closing cleanup."""
    ops: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        in_ply = Path(td) / "in.ply"
        out_ply = Path(td) / "out.ply"
        mesh.export(str(in_ply))

        ms = pymeshlab.MeshSet()
        ms.load_new_mesh(str(in_ply))

        ms.meshing_remove_duplicate_faces()
        ms.meshing_remove_duplicate_vertices()
        if remove_degenerate:
            ms.meshing_remove_null_faces()
            ops.append("remove_null_faces")

        topo = ms.get_topological_measures()
        if fix_nonmanifold and topo.get("non_two_manifold_edges", 0) > 0:
            # Prefer removing extra faces if boundary edges exist or single-body repair works;
            # fall back to vertex-splitting if removing leaves open topology.
            ms.meshing_repair_non_manifold_edges(method=0)
            ops.append("repair_non_manifold_edges_remove_faces")
            topo = ms.get_topological_measures()

        if fix_nonmanifold and topo.get("non_two_manifold_vertices", 0) > 0:
            ms.meshing_repair_non_manifold_vertices(vertdispratio=0.0)
            ops.append("repair_non_manifold_vertices")
            topo = ms.get_topological_measures()

        if unfold_knife_edges:
            try:
                ms.compute_selection_by_self_intersections_per_face()
                n_si = int(ms.current_mesh().selected_face_number())
                if n_si > 0 and n_si < ms.current_mesh().face_number():
                    ms.meshing_remove_selected_faces()
                    ms.meshing_remove_unreferenced_vertices()
                    ops.append(f"remove_self_intersecting_faces({n_si})")
                    topo = ms.get_topological_measures()
            except Exception:
                pass

        if topo.get("boundary_edges", 0) > 0:
            try:
                ms.meshing_close_holes(maxholesize=200, selfintersection=True)
                ops.append("close_holes")
            except Exception:
                try:
                    ms.meshing_close_holes(maxholesize=200, selfintersection=False)
                    ops.append("close_holes_noselfint")
                except Exception:
                    pass

        ms.meshing_remove_unreferenced_vertices()
        ms.save_current_mesh(str(out_ply))
        repaired = load_trimesh(out_ply, process=False, merge_vertices=True)

    # Ensure consistent outward winding and positive volume when watertight
    if len(repaired.faces) > 0:
        if not repaired.is_winding_consistent:
            trimesh.repair.fix_winding(repaired)
            ops.append("fix_winding")
        if repaired.is_watertight and repaired.volume < 0:
            repaired.invert()
            ops.append("invert_negative_volume")

    return repaired, ops


def _projected_xy_area(mesh: trimesh.Trimesh) -> float:
    """Compute projected XY footprint area in mm^2."""
    if len(mesh.faces) == 0:
        return 0.0
    try:
        poly = trimesh.path.polygons.projected(mesh, normal=[0.0, 0.0, 1.0])
        if poly is not None and not poly.is_empty:
            return float(poly.area)
    except Exception:
        pass
    try:
        hull = MultiPoint(mesh.vertices[:, :2]).convex_hull
        return float(hull.area)
    except Exception:
        ext = mesh.extents
        return float(ext[0] * ext[1])


def _min_footprint_width_2d(xy_points: np.ndarray) -> float:
    """Return the shorter edge of the 2D minimum rotated bounding rectangle."""
    if len(xy_points) < 2:
        return 0.0
    try:
        geom = MultiPoint(xy_points).minimum_rotated_rectangle
        if geom.geom_type == "Polygon":
            coords = np.asarray(geom.exterior.coords, dtype=np.float64)
            edge_lens = np.linalg.norm(np.diff(coords[:4], axis=0), axis=1)
            return float(np.min(edge_lens)) if len(edge_lens) > 0 else 0.0
        if geom.geom_type == "LineString":
            return 0.0
    except Exception:
        pass
    span = np.ptp(xy_points, axis=0)
    return float(np.min(span))


def _bidirectional_surface_deviation(
    mesh_a: trimesh.Trimesh,
    mesh_b: trimesh.Trimesh,
    samples: int = 30000,
    seed: int = 42,
) -> dict[str, Any]:
    """Measure bidirectional cKDTree + exact point-to-surface Hausdorff/p99/mean deviation."""
    pts_a, _ = trimesh.sample.sample_surface(mesh_a, int(samples), seed=int(seed))
    pts_b, _ = trimesh.sample.sample_surface(mesh_b, int(samples), seed=int(seed) + 1)

    if len(mesh_a.vertices) <= 50000:
        pts_a = np.vstack([pts_a, np.asarray(mesh_a.vertices, dtype=np.float64)])
    if len(mesh_b.vertices) <= 50000:
        pts_b = np.vstack([pts_b, np.asarray(mesh_b.vertices, dtype=np.float64)])

    # Bidirectional cKDTree point-cloud distances
    tree_a = cKDTree(pts_a)
    tree_b = cKDTree(pts_b)
    d_a2b_kd, _ = tree_b.query(pts_a, workers=-1)
    d_b2a_kd, _ = tree_a.query(pts_b, workers=-1)

    # Refine to exact point-to-triangle distance via libigl when available so flat faces
    # do not incur tangential sampling-spacing bias.
    if igl is not None:
        va = np.asarray(mesh_a.vertices, dtype=np.float64)
        fa = np.asarray(mesh_a.faces, dtype=np.int64)
        vb = np.asarray(mesh_b.vertices, dtype=np.float64)
        fb = np.asarray(mesh_b.faces, dtype=np.int64)
        sqr_a2b, _, _ = igl.point_mesh_squared_distance(pts_a, vb, fb)
        sqr_b2a, _, _ = igl.point_mesh_squared_distance(pts_b, va, fa)
        d_a2b = np.minimum(d_a2b_kd, np.sqrt(np.maximum(sqr_a2b, 0.0)))
        d_b2a = np.minimum(d_b2a_kd, np.sqrt(np.maximum(sqr_b2a, 0.0)))
    else:
        d_a2b = d_a2b_kd
        d_b2a = d_b2a_kd

    both = np.concatenate([d_a2b, d_b2a])
    return {
        "hausdorff_mm": float(np.max(both)),
        "max_dev_mm": float(np.max(both)),
        "p99_mm": float(np.quantile(both, 0.99)),
        "p95_mm": float(np.quantile(both, 0.95)),
        "mean_mm": float(np.mean(both)),
        "orig_to_simp_max_mm": float(np.max(d_a2b)),
        "simp_to_orig_max_mm": float(np.max(d_b2a)),
        "ckdtree_raw_max_mm": float(max(np.max(d_a2b_kd), np.max(d_b2a_kd))),
        "samples_per_mesh": int(len(pts_a)),
    }


# ---------------------------------------------------------------------------
# 3. analyze_fdm_dfam & rank_print_orientations
# ---------------------------------------------------------------------------


def analyze_fdm_dfam(
    path_or_mesh: str | Path | trimesh.Trimesh,
    overhang_deg: float = 45.0,
    bed_tol_mm: float = 0.5,
) -> dict[str, Any]:
    """Analyze FDM bed contact, flatness, projected XY footprint, stability, and overhangs."""
    src_path = None if isinstance(path_or_mesh, trimesh.Trimesh) else str(Path(path_or_mesh))
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    if len(mesh.faces) == 0:
        raise ValueError("Cannot run FDM DFAM analysis on an empty mesh.")

    bounds = np.asarray(mesh.bounds, dtype=np.float64)
    z_min = float(bounds[0, 2])
    z_max = float(bounds[1, 2])
    extents = np.asarray(mesh.extents, dtype=np.float64)
    height_mm = float(extents[2])

    centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)

    # Bed contact: downward-facing faces in the Z = z_min + bed_tol_mm band
    bed_contact_mask = (centers[:, 2] <= z_min + bed_tol_mm) & (normals[:, 2] < -0.9)
    bed_contact_area_mm2 = float(np.sum(areas[bed_contact_mask]))

    # Bed flatness residual: p95 of (z - z_min) among bottom-most band faces
    bottom_band_mask = (centers[:, 2] <= z_min + bed_tol_mm) & (normals[:, 2] < -0.5)
    if not np.any(bottom_band_mask):
        bottom_band_mask = centers[:, 2] <= z_min + bed_tol_mm
    if np.any(bottom_band_mask):
        z_residuals = np.maximum(centers[bottom_band_mask, 2] - z_min, 0.0)
        bed_flatness_residual_mm = float(np.quantile(z_residuals, 0.95))
    else:
        bed_flatness_residual_mm = 0.0

    # Projected XY footprint and bed-contact stability ratio
    projected_xy_footprint_mm2 = _projected_xy_area(mesh)
    bed_face_indices = np.where(bed_contact_mask)[0]
    if len(bed_face_indices) == 0:
        bed_face_indices = np.where(bottom_band_mask)[0]
    if len(bed_face_indices) > 0:
        bed_verts_xy = mesh.vertices[np.unique(mesh.faces[bed_face_indices].reshape(-1)), :2]
        min_bed_footprint_width_mm = _min_footprint_width_2d(bed_verts_xy)
    else:
        min_bed_footprint_width_mm = 0.0

    stability_ratio = (
        float(height_mm / min_bed_footprint_width_mm)
        if min_bed_footprint_width_mm > 1e-3
        else None
    )

    # Overhang detection: downward-facing faces above the build plate band
    nz_thresh = -math.cos(math.radians(overhang_deg))
    overhang_mask = (normals[:, 2] < nz_thresh) & (centers[:, 2] > z_min + bed_tol_mm)
    overhang_indices = np.where(overhang_mask)[0]
    overhang_area_mm2 = float(np.sum(areas[overhang_mask]))
    overhang_fraction = float(overhang_area_mm2 / mesh.area) if mesh.area > 0 else 0.0

    # Cluster actionable overhang regions via connected components on face adjacency
    overhang_clusters: list[dict[str, Any]] = []
    if len(overhang_indices) > 0:
        local_id = np.full(len(mesh.faces), -1, dtype=np.int64)
        local_id[overhang_indices] = np.arange(len(overhang_indices), dtype=np.int64)
        adj = mesh.face_adjacency
        if len(adj) > 0:
            a_loc = local_id[adj[:, 0]]
            b_loc = local_id[adj[:, 1]]
            both_ov = (a_loc >= 0) & (b_loc >= 0)
            rows = a_loc[both_ov]
            cols = b_loc[both_ov]
        else:
            rows = np.empty(0, dtype=np.int64)
            cols = np.empty(0, dtype=np.int64)

        n_ov = len(overhang_indices)
        graph = csr_matrix(
            (np.ones(len(rows), dtype=np.int8), (rows, cols)),
            shape=(n_ov, n_ov),
        )
        n_comp, comp_labels = csgraph_connected_components(graph, directed=False)

        for comp_id in range(n_comp):
            c_faces = overhang_indices[comp_labels == comp_id]
            c_areas = areas[c_faces]
            total_a = float(np.sum(c_areas))
            c_centers = centers[c_faces]
            centroid = (
                np.average(c_centers, axis=0, weights=c_areas)
                if total_a > 0
                else np.mean(c_centers, axis=0)
            )
            min_nz = float(np.min(normals[c_faces, 2]))
            # Angle from vertical (0 deg = vertical wall, 90 deg = horizontal ceiling)
            angle_from_down_deg = math.degrees(math.acos(float(np.clip(-min_nz, -1.0, 1.0))))
            max_overhang_angle_deg = float(90.0 - angle_from_down_deg)
            overhang_clusters.append(
                {
                    "cluster_id": comp_id + 1,
                    "face_count": int(len(c_faces)),
                    "area_mm2": total_a,
                    "centroid_mm": centroid.tolist(),
                    "z_min_mm": float(np.min(c_centers[:, 2])),
                    "z_max_mm": float(np.max(c_centers[:, 2])),
                    "max_overhang_angle_deg": max_overhang_angle_deg,
                }
            )
        overhang_clusters.sort(key=lambda item: -item["area_mm2"])
        for new_id, item in enumerate(overhang_clusters, start=1):
            item["cluster_id"] = new_id

    return to_json_safe(
        {
            "path": src_path,
            "overhang_deg": float(overhang_deg),
            "bed_tol_mm": float(bed_tol_mm),
            "z_min_mm": z_min,
            "z_max_mm": z_max,
            "extents_mm": extents.tolist(),
            "height_mm": height_mm,
            "bed_contact_area_mm2": bed_contact_area_mm2,
            "bed_contact_face_count": int(np.sum(bed_contact_mask)),
            "bed_flatness_residual_mm": bed_flatness_residual_mm,
            "projected_xy_footprint_mm2": projected_xy_footprint_mm2,
            "min_bed_footprint_width_mm": min_bed_footprint_width_mm,
            "stability_ratio": stability_ratio,
            "overhang_area_mm2": overhang_area_mm2,
            "overhang_face_count": int(len(overhang_indices)),
            "overhang_fraction_of_surface": overhang_fraction,
            "overhang_cluster_count": len(overhang_clusters),
            "overhang_clusters": overhang_clusters,
        }
    )


def _rotation_matrix_align_vector(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Return a deterministic 4x4 rotation transform aligning unit vector `src` to `dst`."""
    s = np.asarray(src, dtype=np.float64)
    d = np.asarray(dst, dtype=np.float64)
    s = s / np.linalg.norm(s)
    d = d / np.linalg.norm(d)
    dot = float(np.clip(np.dot(s, d), -1.0, 1.0))
    if dot > 1.0 - 1e-9:
        return np.eye(4, dtype=np.float64)
    if dot < -1.0 + 1e-9:
        # 180-deg rotation around a canonical axis orthogonal to `s`
        axis = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        if abs(np.dot(s, axis)) > 0.9:
            axis = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        axis = axis - np.dot(axis, s) * s
        axis = axis / np.linalg.norm(axis)
        return trimesh.transformations.rotation_matrix(math.pi, axis)
    return trimesh.geometry.align_vectors(s, d)


def rank_print_orientations(
    path_or_mesh: str | Path | trimesh.Trimesh,
    overhang_deg: float = 45.0,
    bed_tol_mm: float = 0.5,
    max_stability_ratio: float = 5.0,
) -> dict[str, Any]:
    """Evaluate 6 principal axis orientations + top planar face normals and rank for FDM printing.

    Ranking key: `(not stable, overhang_area_mm2, -bed_contact_area_mm2, height_mm)`, where a pose is
    `stable` when `stability_ratio` (height / narrowest bed-footprint width) <= `max_stability_ratio`.
    Without the stability tier, minimum-overhang poses that balance a tall part on a thin edge
    (ratios > 20 seen on real covers) would rank first.
    """
    src_path = None if isinstance(path_or_mesh, trimesh.Trimesh) else str(Path(path_or_mesh))
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    if len(mesh.faces) == 0:
        raise ValueError("Cannot rank orientations on an empty mesh.")

    # Each candidate is (name, up_vector_in_source_frame, rotation_4x4)
    # Note: aligning `up_vec` to +Z is equivalent to aligning `-up_vec` (bed normal) to -Z.
    candidates_spec: list[tuple[str, np.ndarray, np.ndarray]] = []
    principal_axes = [
        ("+Z_up", np.array([0.0, 0.0, 1.0])),
        ("-Z_up", np.array([0.0, 0.0, -1.0])),
        ("+X_up", np.array([1.0, 0.0, 0.0])),
        ("-X_up", np.array([-1.0, 0.0, 0.0])),
        ("+Y_up", np.array([0.0, 1.0, 0.0])),
        ("-Y_up", np.array([0.0, -1.0, 0.0])),
    ]
    seen_down_normals: list[np.ndarray] = []
    for name, up_vec in principal_axes:
        rot = _rotation_matrix_align_vector(up_vec, np.array([0.0, 0.0, 1.0]))
        candidates_spec.append((name, -up_vec, rot))
        seen_down_normals.append(-up_vec)

    # Top planar face candidates: up to 4 largest coplanar facets rotated so their normal faces -Z
    try:
        facets_area = np.asarray(mesh.facets_area, dtype=np.float64)
        facets_normal = np.asarray(mesh.facets_normal, dtype=np.float64)
        if len(facets_area) > 0:
            order = np.argsort(-facets_area)
            added_planar = 0
            cos_dedup = math.cos(math.radians(5.0))
            for idx in order:
                if added_planar >= 4:
                    break
                n_down = facets_normal[idx]
                norm_val = float(np.linalg.norm(n_down))
                if norm_val < 1e-9:
                    continue
                n_down = n_down / norm_val
                if any(float(np.dot(n_down, prev)) > cos_dedup for prev in seen_down_normals):
                    continue
                rot = _rotation_matrix_align_vector(n_down, np.array([0.0, 0.0, -1.0]))
                added_planar += 1
                candidates_spec.append((f"planar_{added_planar}", n_down, rot))
                seen_down_normals.append(n_down)
    except Exception:
        pass

    evaluated: list[dict[str, Any]] = []
    for name, down_normal, rot4 in candidates_spec:
        rotated = mesh.copy()
        rotated.apply_transform(rot4)
        z_shift = -float(rotated.bounds[0, 2])
        t_seat = np.eye(4, dtype=np.float64)
        t_seat[2, 3] = z_shift
        full_transform = t_seat @ rot4
        rotated.apply_translation([0.0, 0.0, z_shift])

        dfam = analyze_fdm_dfam(rotated, overhang_deg=overhang_deg, bed_tol_mm=bed_tol_mm)
        with warnings.catch_warnings():
            # 90/180-degree candidate orientations are exactly gimbal-locked; scipy warns but the
            # returned angles are still a valid decomposition (third angle set to zero).
            warnings.simplefilter("ignore", UserWarning)
            euler_xyz_deg = Rotation.from_matrix(rot4[:3, :3]).as_euler("xyz", degrees=True).tolist()

        evaluated.append(
            {
                "name": name,
                "bed_normal_source": down_normal.tolist(),
                "transform_4x4": full_transform.tolist(),
                "rotation_4x4": rot4.tolist(),
                "euler_xyz_deg": euler_xyz_deg,
                "overhang_area_mm2": dfam["overhang_area_mm2"],
                "bed_contact_area_mm2": dfam["bed_contact_area_mm2"],
                "bed_flatness_residual_mm": dfam["bed_flatness_residual_mm"],
                "projected_xy_footprint_mm2": dfam["projected_xy_footprint_mm2"],
                "height_mm": dfam["height_mm"],
                "stability_ratio": dfam["stability_ratio"],
                "overhang_cluster_count": dfam["overhang_cluster_count"],
                "extents_mm": dfam["extents_mm"],
            }
        )

    for c in evaluated:
        ratio = c.get("stability_ratio")
        c["stable"] = bool(ratio is not None and float(ratio) <= float(max_stability_ratio))
    evaluated.sort(
        key=lambda c: (
            not c["stable"],
            round(float(c["overhang_area_mm2"]), 6),
            -round(float(c["bed_contact_area_mm2"]), 6),
            round(float(c["height_mm"]), 6),
        )
    )
    for rank_idx, item in enumerate(evaluated, start=1):
        item["rank"] = rank_idx

    return to_json_safe(
        {
            "path": src_path,
            "overhang_deg": float(overhang_deg),
            "bed_tol_mm": float(bed_tol_mm),
            "max_stability_ratio": float(max_stability_ratio),
            "stable_candidate_count": int(sum(c["stable"] for c in evaluated)),
            "candidate_count": len(evaluated),
            "best": evaluated[0],
            "candidates": evaluated,
        }
    )


# ---------------------------------------------------------------------------
# 4. repair_mesh_print_defects
# ---------------------------------------------------------------------------


def repair_mesh_print_defects(
    path_or_mesh: str | Path | trimesh.Trimesh,
    out_path: str | Path | None = None,
    remove_degenerate: bool = True,
    unfold_knife_edges: bool = True,
    knife_angle_deg: float = 150.0,
    fix_nonmanifold: bool = True,
) -> dict[str, Any]:
    """Repair degenerate needle/cap faces, knife-edge folds, non-manifold edges, holes, and self-intersections."""
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    before_qa = strict_mesh_qa(mesh, knife_angle_deg=knife_angle_deg)

    cur = mesh.copy()
    stats: dict[str, Any] = {
        "collapsed_needles": 0,
        "flipped_caps": 0,
        "collapsed_knife_folds": 0,
        "flipped_knife_folds": 0,
        "stripped_nonmanifold_fins": 0,
        "pymeshlab_ops": [],
    }

    # 1. Strip dangling non-manifold fin faces before local surgery
    if fix_nonmanifold:
        cur, removed_fins = _strip_nonmanifold_fin_faces(cur)
        stats["stripped_nonmanifold_fins"] += removed_fins

    # 2. Needle short-edge collapse + cap long-edge flip (area < 1e-6)
    if remove_degenerate:
        cur, degen_stats = _repair_degenerate_triangles(cur, degen_area=1e-6)
        stats["collapsed_needles"] += degen_stats["collapsed_needles"]
        stats["flipped_caps"] += degen_stats["flipped_caps"]

    # 3. Folded-over triangle collapse/flip (dihedral > knife_angle_deg)
    if unfold_knife_edges:
        cur, knife_stats = _unfold_knife_edges(cur, knife_angle_deg=knife_angle_deg)
        stats["collapsed_knife_folds"] += knife_stats["collapsed_knife_folds"]
        stats["flipped_knife_folds"] += knife_stats["flipped_knife_folds"]

    # 4. pymeshlab non-manifold, self-intersection, and hole repair if defects remain
    needs_ml = (
        not cur.is_watertight
        or not cur.is_winding_consistent
        or int(np.sum(edge_counts(np.asarray(cur.faces, dtype=np.int64))[1] > 2)) > 0
        or any(
            s["non_two_manifold_edges"] > 0
            or s["non_two_manifold_vertices"] > 0
            or s["boundary_edges"] > 0
            or s["self_intersections"] != 0
            for s in before_qa["weld_sweeps"].values()
        )
    )
    if needs_ml:
        cur, ml_ops = _pymeshlab_repair_pass(
            cur,
            remove_degenerate=remove_degenerate,
            fix_nonmanifold=fix_nonmanifold,
            unfold_knife_edges=unfold_knife_edges,
        )
        stats["pymeshlab_ops"].extend(ml_ops)

        # Follow-up degenerate & fold cleanup if hole-closing introduced slivers/folds
        if remove_degenerate:
            cur, degen_stats2 = _repair_degenerate_triangles(cur, degen_area=1e-6)
            stats["collapsed_needles"] += degen_stats2["collapsed_needles"]
            stats["flipped_caps"] += degen_stats2["flipped_caps"]
        if unfold_knife_edges:
            cur, knife_stats2 = _unfold_knife_edges(cur, knife_angle_deg=knife_angle_deg)
            stats["collapsed_knife_folds"] += knife_stats2["collapsed_knife_folds"]
            stats["flipped_knife_folds"] += knife_stats2["flipped_knife_folds"]

    export_info = None
    if out_path is not None:
        export_info = export_trimesh(cur, out_path)
        after_qa = strict_mesh_qa(out_path, knife_angle_deg=knife_angle_deg)
    else:
        after_qa = strict_mesh_qa(cur, knife_angle_deg=knife_angle_deg)

    return to_json_safe(
        {
            "repaired_path": str(Path(out_path)) if out_path is not None else None,
            "export_info": export_info,
            "stats": stats,
            "before": before_qa,
            "after": after_qa,
            "ready_to_print": bool(after_qa["ready_to_print"]),
            "improved": bool(
                len(after_qa["issues"]) < len(before_qa["issues"])
                or after_qa["degenerate_faces"] < before_qa["degenerate_faces"]
                or after_qa["knife_edges"] < before_qa["knife_edges"]
            ),
        }
    )


# ---------------------------------------------------------------------------
# 4b. Memory-safe local defect repair (for high-poly replicas / CSG remeshes)
# ---------------------------------------------------------------------------


def collapse_short_edges_safe(
    vertices: np.ndarray,
    faces: np.ndarray,
    tol: float = 0.02,
    max_normal_turn_deg: float = 60.0,
    max_iter: int = 20,
) -> tuple[np.ndarray, np.ndarray, dict[str, int]]:
    """Collapse edges shorter than `tol` (mm) when the manifold link condition holds and
    no adjacent face flips or turns by more than `max_normal_turn_deg`."""
    from collections import defaultdict

    V = np.asarray(vertices, dtype=np.float64).copy()
    F = np.asarray(faces, dtype=np.int64).copy()
    if len(F) == 0:
        return V, F, {"collapsed": 0, "skipped_link": 0, "skipped_flip": 0}

    alive = np.ones(len(F), dtype=bool)
    stats = {"collapsed": 0, "skipped_link": 0, "skipped_flip": 0}
    cos_lim = math.cos(math.radians(float(max_normal_turn_deg)))

    for _ in range(int(max_iter)):
        vf: dict[int, set[int]] = defaultdict(set)
        alive_idx = np.flatnonzero(alive)
        if len(alive_idx) == 0:
            break
        for fi in alive_idx:
            a, b, c = int(F[fi, 0]), int(F[fi, 1]), int(F[fi, 2])
            vf[a].add(int(fi))
            vf[b].add(int(fi))
            vf[c].add(int(fi))

        fa = F[alive]
        edges = np.sort(np.vstack([fa[:, [0, 1]], fa[:, [1, 2]], fa[:, [2, 0]]]), axis=1)
        edges = np.unique(edges, axis=0)
        lens = np.linalg.norm(V[edges[:, 0]] - V[edges[:, 1]], axis=1)
        short_mask = lens < float(tol)
        if not np.any(short_mask):
            break
        short_edges = edges[short_mask]
        order = np.argsort(lens[short_mask])
        cand = short_edges[order]

        touched: set[int] = set()
        done = 0
        for u_raw, v_raw in cand:
            u, v = int(u_raw), int(v_raw)
            if u in touched or v in touched or not vf[u] or not vf[v]:
                continue
            fu, fv = vf[u], vf[v]
            shared = fu & fv
            if len(shared) != 2:
                stats["skipped_link"] += 1
                continue
            nu = {int(w) for f in fu for w in F[f]} - {u}
            nv = {int(w) for f in fv for w in F[f]} - {v}
            opp = {int(w) for f in shared for w in F[f]} - {u, v}
            if (nu & nv) != opp:
                stats["skipped_link"] += 1
                continue
            p = 0.5 * (V[u] + V[v])
            ok = True
            for f in (fu | fv) - shared:
                tri = F[f]
                a, b, c = V[tri[0]], V[tri[1]], V[tri[2]]
                n0 = np.cross(b - a, c - a)
                pn = np.array([p if int(w) in (u, v) else V[int(w)] for w in tri])
                n1 = np.cross(pn[1] - pn[0], pn[2] - pn[0])
                l0, l1 = float(np.linalg.norm(n0)), float(np.linalg.norm(n1))
                if l1 < 1e-14 or (l0 > 1e-14 and float(np.dot(n0, n1)) / (l0 * l1) < cos_lim):
                    ok = False
                    break
            if not ok:
                stats["skipped_flip"] += 1
                continue
            V[u] = p
            for f in list(fv - shared):
                F[f][F[f] == v] = u
                fu.add(f)
            for f in list(shared):
                alive[f] = False
                fu.discard(f)
                for w in F[f]:
                    vf[int(w)].discard(f)
            vf[v] = set()
            touched |= {u, v} | opp
            done += 1

        stats["collapsed"] += done
        if done == 0:
            break

    F = F[alive]
    used = np.unique(F)
    remap = np.full(len(V), -1, dtype=np.int64)
    remap[used] = np.arange(len(used), dtype=np.int64)
    return V[used], remap[F], stats


def _find_local_defect_seeds(
    V: np.ndarray,
    F: np.ndarray,
    knife_angle_deg: float = 150.0,
    weld_tol: float = 0.036,
) -> tuple[np.ndarray, dict[str, int]]:
    """Locate 3D seed points of strict-QA defects (knife folds, self-intersections, sub-weld edges/pairs)."""
    Vr = np.round(np.asarray(V, dtype=np.float64), 6)
    tm = trimesh.Trimesh(Vr, F, process=False)
    seeds: list[np.ndarray] = []
    counts: dict[str, int] = {}

    angles = np.asarray(tm.face_adjacency_angles, dtype=np.float64)
    k_mask = np.degrees(angles) > float(knife_angle_deg) if len(angles) else np.zeros(0, dtype=bool)
    counts["knife"] = int(np.sum(k_mask))
    if counts["knife"] > 0:
        seeds.append(Vr[tm.face_adjacency_edges[k_mask]].reshape(-1, 3))

    ms = pymeshlab.MeshSet()
    ms.add_mesh(pymeshlab.Mesh(Vr, np.asarray(F, dtype=np.int32)))
    ms.compute_selection_by_self_intersections_per_face()
    sel = np.asarray(ms.current_mesh().face_selection_array(), dtype=bool)
    counts["self_int_faces"] = int(np.sum(sel))
    if counts["self_int_faces"] > 0:
        seeds.append(Vr[np.asarray(F)[sel]].mean(axis=1))

    edges = tm.edges_unique
    elens = np.linalg.norm(Vr[edges[:, 0]] - Vr[edges[:, 1]], axis=1) if len(edges) else np.empty(0)
    short_m = elens < float(weld_tol)
    counts["short_edges"] = int(np.sum(short_m))
    if counts["short_edges"] > 0:
        seeds.append(Vr[edges[short_m]].mean(axis=1))

    pairs = cKDTree(Vr).query_pairs(float(weld_tol), output_type="ndarray")
    if len(pairs) > 0:
        edge_set = set(map(tuple, np.sort(edges, axis=1).tolist()))
        non_adj = [p for p in np.sort(pairs, axis=1).tolist() if tuple(p) not in edge_set]
        pairs = np.asarray(non_adj, dtype=np.int64).reshape(-1, 2) if non_adj else np.empty((0, 2), dtype=np.int64)
    counts["close_pairs"] = int(len(pairs))
    if len(pairs) > 0:
        seeds.append(Vr[pairs].mean(axis=1))

    if not seeds:
        return np.empty((0, 3), dtype=np.float64), counts
    return np.vstack([s.reshape(-1, 3) for s in seeds]), counts


def repair_mesh_local(
    path_or_mesh: str | Path | trimesh.Trimesh,
    out_path: str | Path | None = None,
    weld_tol: float = 0.036,
    knife_angle_deg: float = 150.0,
    fair_radius_mm: float = 1.5,
    smooth_steps: int = 3,
    max_rounds: int = 6,
    reproject_to_source: bool = True,
    max_shift_mm: float | None = None,
) -> dict[str, Any]:
    """Memory-safe local defect repair for dense meshes (avoids global remeshing RAM spikes).

    Iteratively smooths only vertices within `fair_radius_mm` of strict-QA defect seeds,
    collapses sub-weld short edges safely, unfolds knife edges, and optionally reprojects
    displaced vertices back onto the original surface wherever the local patch stays defect-free.
    When `max_shift_mm` is set, smoothed vertices are clamped within that distance of the input surface.
    """
    orig = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    if len(orig.faces) == 0:
        raise ValueError("Cannot repair an empty mesh.")

    V_orig = np.asarray(orig.vertices, dtype=np.float64).copy()
    F_orig = np.asarray(orig.faces, dtype=np.int64).copy()
    V = V_orig.copy()
    F = F_orig.copy()

    history: list[dict[str, Any]] = []
    for rnd in range(int(max_rounds)):
        seeds, counts = _find_local_defect_seeds(V, F, knife_angle_deg=knife_angle_deg, weld_tol=weld_tol)
        history.append({"round": rnd, **counts})
        if len(seeds) == 0:
            break

        near = np.zeros(len(V), dtype=bool)
        for idxs in cKDTree(V).query_ball_point(seeds, float(fair_radius_mm)):
            near[idxs] = True
        if np.any(near):
            V_prev = V.copy()
            ms = pymeshlab.MeshSet()
            ms.add_mesh(pymeshlab.Mesh(V, F.astype(np.int32), v_scalar_array=near.astype(np.float64)))
            ms.compute_selection_by_condition_per_vertex(condselect="q > 0.5")
            ms.apply_coord_laplacian_smoothing(
                stepsmoothnum=int(smooth_steps),
                cotangentweight=False,
                selected=True,
            )
            cm = ms.current_mesh()
            V = np.asarray(cm.vertex_matrix(), dtype=np.float64)
            F = np.asarray(cm.face_matrix(), dtype=np.int64)
            if max_shift_mm is not None and len(V) == len(V_prev):
                delta = V - V_prev
                step_d = np.linalg.norm(delta, axis=1)
                cap = float(max_shift_mm) / max(1, int(max_rounds))
                over = step_d > cap
                if np.any(over):
                    V[over] = V_prev[over] + delta[over] * (cap / step_d[over])[:, None]

        V, F, _ = collapse_short_edges_safe(V, F, tol=max(0.02, float(weld_tol)))
        t_unfolded, _ = _unfold_knife_edges(trimesh.Trimesh(V, F, process=False), knife_angle_deg=knife_angle_deg)
        V = np.asarray(t_unfolded.vertices, dtype=np.float64)
        F = np.asarray(t_unfolded.faces, dtype=np.int64)

    reproj_clusters: list[dict[str, Any]] = []
    if reproject_to_source and len(history) > 1 and len(V) > 0:
        if igl is not None:
            sqr_d, _, closest_pts = igl.point_mesh_squared_distance(V, V_orig, F_orig)
            dist = np.sqrt(np.maximum(sqr_d, 0.0))
            target = np.asarray(closest_pts, dtype=np.float64)
        else:
            target = np.zeros_like(V)
            dist = np.zeros(len(V), dtype=np.float64)
            for a in range(0, len(V), 100000):
                cp, d, _ = trimesh.proximity.closest_point(orig, V[a : a + 100000])
                target[a : a + 100000] = cp
                dist[a : a + 100000] = d

        moved_ids = np.flatnonzero(dist > 0.02)
        if len(moved_ids) > 0:
            ftree = cKDTree(V[F].mean(axis=1))
            v_to_f: list[list[int]] = [[] for _ in range(len(V))]
            for fi, (a, b, c) in enumerate(F):
                v_to_f[int(a)].append(fi)
                v_to_f[int(b)].append(fi)
                v_to_f[int(c)].append(fi)
            pairs = cKDTree(V[moved_ids]).query_pairs(2.0, output_type="ndarray")
            if len(pairs):
                row = np.concatenate([pairs[:, 0], pairs[:, 1]])
                col = np.concatenate([pairs[:, 1], pairs[:, 0]])
                g = csr_matrix((np.ones(len(row)), (row, col)), shape=(len(moved_ids), len(moved_ids)))
            else:
                g = csr_matrix((len(moved_ids), len(moved_ids)))
            nc, lab = csgraph_connected_components(g, directed=False)
            for cid in range(nc):
                vi = moved_ids[lab == cid]
                pts = V[vi]
                # Collect exact 2-ring incident faces (handles arbitrarily long triangles)
                # plus nearby faces within 3 mm for non-adjacent self-intersection checks.
                ring1_f: set[int] = set()
                for v_idx in vi:
                    ring1_f.update(v_to_f[int(v_idx)])
                ring2_f: set[int] = set(ring1_f)
                if ring1_f:
                    ring1_verts = np.unique(F[list(ring1_f)])
                    for v_idx in ring1_verts:
                        ring2_f.update(v_to_f[int(v_idx)])
                for lst in ftree.query_ball_point(pts, 3.0):
                    ring2_f.update(int(fi) for fi in lst)
                fl = np.fromiter(ring2_f, dtype=np.int64)
                if len(fl) == 0:
                    continue
                fl_faces = F[fl]
                used = np.unique(fl_faces)
                remap = np.full(len(V), -1, dtype=np.int64)
                remap[used] = np.arange(len(used), dtype=np.int64)
                best_alpha = None
                for al in (1.0, 0.75, 0.5, 0.25):
                    vt = V[used].copy()
                    vt[remap[vi]] = pts + al * (target[vi] - pts)
                    _, cnt = _find_local_defect_seeds(vt, remap[fl_faces], knife_angle_deg=knife_angle_deg, weld_tol=weld_tol)
                    if sum(cnt.values()) == 0:
                        best_alpha = al
                        break
                if best_alpha is not None:
                    V[vi] = pts + best_alpha * (target[vi] - pts)
                reproj_clusters.append(
                    {
                        "centroid_mm": np.round(pts.mean(axis=0), 2).tolist(),
                        "vertices": int(len(vi)),
                        "max_off_before_mm": round(float(dist[vi].max()), 4),
                        "alpha": best_alpha,
                    }
                )

    repaired = trimesh.Trimesh(V, F, process=False)
    repaired.merge_vertices()
    if len(repaired.faces) > 0 and repaired.is_watertight and repaired.volume < 0:
        repaired.invert()

    export_info = None
    if out_path is not None:
        export_info = export_trimesh(repaired, out_path)
        after_qa = strict_mesh_qa(out_path, knife_angle_deg=knife_angle_deg)
    else:
        after_qa = strict_mesh_qa(repaired, knife_angle_deg=knife_angle_deg)

    return to_json_safe(
        {
            "repaired_path": str(Path(out_path)) if out_path is not None else None,
            "export_info": export_info,
            "rounds": history,
            "reprojected_clusters": len(reproj_clusters),
            "after_qa": after_qa,
            "ready_to_print": bool(after_qa["ready_to_print"]),
        }
    )


# ---------------------------------------------------------------------------
# 5. simplify_for_slicer
# ---------------------------------------------------------------------------


def _quadric_decimate_pymeshlab(orig_mesh: trimesh.Trimesh, target_faces: int) -> trimesh.Trimesh:
    with tempfile.TemporaryDirectory() as td:
        in_ply = Path(td) / "orig.ply"
        out_ply = Path(td) / "simp.ply"
        orig_mesh.export(str(in_ply))
        ms = pymeshlab.MeshSet()
        ms.load_new_mesh(str(in_ply))
        ms.meshing_decimation_quadric_edge_collapse(
            targetfacenum=max(4, int(target_faces)),
            preservetopology=True,
            preservenormal=True,
            planarquadric=True,
            optimalplacement=True,
            autoclean=True,
        )
        ms.save_current_mesh(str(out_ply))
        return load_trimesh(out_ply, process=False, merge_vertices=True)


def _cleanup_simplified_mesh(simp_mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, bool]:
    cleaned = False
    knife_cnt = (
        int(np.sum(simp_mesh.face_adjacency_angles > math.radians(150.0)))
        if len(simp_mesh.face_adjacency_angles) > 0
        else 0
    )
    degen_cnt = int(np.sum(simp_mesh.area_faces < 1e-6)) if len(simp_mesh.faces) > 0 else 0
    if knife_cnt > 0 or degen_cnt > 0 or not simp_mesh.is_watertight:
        if degen_cnt > 0:
            simp_mesh, _ = _repair_degenerate_triangles(simp_mesh, degen_area=1e-6)
        if knife_cnt > 0:
            simp_mesh, _ = _unfold_knife_edges(simp_mesh, knife_angle_deg=150.0)
        if not simp_mesh.is_watertight or not simp_mesh.is_winding_consistent:
            simp_mesh, _ = _pymeshlab_repair_pass(simp_mesh)
        cleaned = True
    return simp_mesh, cleaned


def simplify_for_slicer(
    path_or_mesh: str | Path | trimesh.Trimesh,
    out_path: str | Path,
    tolerance_mm: float = 0.02,
    target_faces: int | None = None,
    max_dev_mm: float = 0.08,
    expected_bodies: int = 1,
) -> dict[str, Any]:
    """Simplify a mesh for slicing via manifold3d (with automatic error-bounded PyMeshLab
    quadric fallback when manifold3d exceeds the deviation budget), clean micro-folds,
    export, QA-check, and verify bidirectional deviation."""
    orig_mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    if len(orig_mesh.faces) == 0:
        raise ValueError("Cannot simplify an empty mesh.")

    orig_faces = int(len(orig_mesh.faces))
    method = "manifold3d_simplify"
    fallback_reason: str | None = None
    simp_mesh: trimesh.Trimesh
    cleaned = False

    if target_faces is not None:
        method = "pymeshlab_quadric_decimation"
        simp_mesh = _quadric_decimate_pymeshlab(orig_mesh, int(target_faces))
        simp_mesh, cleaned = _cleanup_simplified_mesh(simp_mesh)
    else:
        m_in = manifold3d.Mesh(
            vert_properties=np.asarray(orig_mesh.vertices, dtype=np.float64),
            tri_verts=np.asarray(orig_mesh.faces, dtype=np.uint32),
        )
        m = manifold3d.Manifold(m_in)
        if m.status() == manifold3d.Error.NoError and m.num_tri() > 0:
            m_simp = m.simplify(float(tolerance_mm))
            out_m = m_simp.to_mesh64() if hasattr(m_simp, "to_mesh64") else m_simp.to_mesh()
            simp_mesh = trimesh.Trimesh(
                vertices=np.asarray(out_m.vert_properties[:, :3], dtype=np.float64),
                faces=np.asarray(out_m.tri_verts, dtype=np.int64),
                process=False,
            )
            simp_mesh.merge_vertices()
            simp_mesh, cleaned = _cleanup_simplified_mesh(simp_mesh)

            # Guard against manifold3d greedy edge-collapse spikes on thin corners/pins:
            # if max deviation exceeds budget (or topology broke), adaptively switch to
            # quadric edge collapse which preserves sharp corners tightly.
            quick_dev = _bidirectional_surface_deviation(orig_mesh, simp_mesh)
            if quick_dev["max_dev_mm"] > float(max_dev_mm) or not simp_mesh.is_watertight:
                fallback_reason = (
                    f"manifold3d.simplify({tolerance_mm:g}) max_dev={quick_dev['max_dev_mm']:.4f} mm "
                    f"(budget {max_dev_mm:g} mm, watertight={simp_mesh.is_watertight})"
                )
                best_mesh = simp_mesh
                best_dev = quick_dev["max_dev_mm"]
                best_cleaned = cleaned
                base_tf = min(int(orig_faces * 0.45), max(4000, int(len(simp_mesh.faces) * 1.15)))
                cand_targets = sorted(
                    {
                        max(100, min(orig_faces - 1, base_tf)),
                        max(100, min(orig_faces - 1, int(orig_faces * 0.60))),
                        max(100, min(orig_faces - 1, int(orig_faces * 0.80))),
                    }
                )
                for tf in cand_targets:
                    if tf >= orig_faces:
                        continue
                    q_mesh = _quadric_decimate_pymeshlab(orig_mesh, tf)
                    q_mesh, q_cleaned = _cleanup_simplified_mesh(q_mesh)
                    q_dev = _bidirectional_surface_deviation(orig_mesh, q_mesh)
                    if q_mesh.is_watertight and q_dev["max_dev_mm"] < best_dev:
                        best_mesh = q_mesh
                        best_dev = q_dev["max_dev_mm"]
                        best_cleaned = q_cleaned
                        method = "pymeshlab_quadric_budget_fallback"
                    if q_mesh.is_watertight and q_dev["max_dev_mm"] <= float(max_dev_mm):
                        break
                simp_mesh = best_mesh
                cleaned = best_cleaned
        else:
            method = "pymeshlab_quadric_fallback"
            fallback_reason = f"manifold3d input status={m.status()}"
            simp_mesh = _quadric_decimate_pymeshlab(orig_mesh, max(4, int(orig_faces * 0.5)))
            simp_mesh, cleaned = _cleanup_simplified_mesh(simp_mesh)

    export_info = export_trimesh(simp_mesh, out_path)
    qa = strict_mesh_qa(out_path, expected_bodies=expected_bodies)
    reloaded_simp = load_trimesh(out_path, process=False, merge_vertices=True)

    # If decimation left micro-folds or weld-sweep self-intersections, run a quick
    # safe short-edge collapse + clamped local repair and keep it when within budget.
    if not qa["ready_to_print"] and reloaded_simp.is_watertight:
        diag = float(np.linalg.norm(orig_mesh.extents))
        auto_weld = max(0.02, diag * 1.15e-4)
        with tempfile.TemporaryDirectory() as td:
            # Stage A: zero-smoothing safe short-edge collapse + knife unfold
            V_c, F_c, _ = collapse_short_edges_safe(reloaded_simp.vertices, reloaded_simp.faces, tol=auto_weld)
            cand_a, _ = _cleanup_simplified_mesh(trimesh.Trimesh(V_c, F_c, process=False))
            cand_a_path = Path(td) / f"cand_a{Path(out_path).suffix or '.stl'}"
            export_trimesh(cand_a, cand_a_path)
            qa_a = strict_mesh_qa(cand_a_path, expected_bodies=expected_bodies)
            dev_a = _bidirectional_surface_deviation(orig_mesh, load_trimesh(cand_a_path, process=False, merge_vertices=True))
            if (
                dev_a["max_dev_mm"] <= float(max_dev_mm)
                and (qa_a["ready_to_print"] or len(qa_a["issues"]) < len(qa["issues"]))
            ):
                export_info = export_trimesh(cand_a, out_path)
                qa = qa_a
                reloaded_simp = load_trimesh(out_path, process=False, merge_vertices=True)
                cleaned = True

            # Stage B: clamped local defect repair if still not ready_to_print
            if not qa["ready_to_print"] and reloaded_simp.is_watertight:
                cand_b_path = Path(td) / f"cand_b{Path(out_path).suffix or '.stl'}"
                repair_mesh_local(
                    reloaded_simp,
                    out_path=cand_b_path,
                    weld_tol=auto_weld,
                    fair_radius_mm=0.6,
                    smooth_steps=2,
                    max_rounds=5,
                    reproject_to_source=True,
                    max_shift_mm=max(0.01, float(max_dev_mm) * 0.6),
                )
                cand_b = load_trimesh(cand_b_path, process=False, merge_vertices=True)
                qa_b = strict_mesh_qa(cand_b_path, expected_bodies=expected_bodies)
                dev_b = _bidirectional_surface_deviation(orig_mesh, cand_b)
                if (
                    dev_b["max_dev_mm"] <= float(max_dev_mm)
                    and (
                        (qa_b["ready_to_print"] and not qa["ready_to_print"])
                        or len(qa_b["issues"]) < len(qa["issues"])
                    )
                ):
                    export_info = export_trimesh(cand_b, out_path)
                    qa = strict_mesh_qa(out_path, expected_bodies=expected_bodies)
                    reloaded_simp = load_trimesh(out_path, process=False, merge_vertices=True)
                    cleaned = True

    # Stage C: if manifold3d simplification still fails strict_mesh_qa (e.g. self-intersections on extruded fillets),
    # fall back to error-bounded PyMeshLab quadric decimation from orig_mesh.
    if not qa["ready_to_print"] and target_faces is None and orig_faces > 1000:
        cand_targets = sorted(
            {
                max(4000, min(orig_faces - 1, int(orig_faces * 0.20))),
                max(4000, min(orig_faces - 1, int(orig_faces * 0.35))),
                max(4000, min(orig_faces - 1, int(orig_faces * 0.50))),
            }
        )
        with tempfile.TemporaryDirectory() as td:
            for tf in cand_targets:
                if tf >= orig_faces:
                    continue
                q_mesh = _quadric_decimate_pymeshlab(orig_mesh, tf)
                q_mesh, q_cleaned = _cleanup_simplified_mesh(q_mesh)
                cand_c_path = Path(td) / f"cand_c_{tf}{Path(out_path).suffix or '.stl'}"
                export_trimesh(q_mesh, cand_c_path)
                qa_c = strict_mesh_qa(cand_c_path, expected_bodies=expected_bodies)
                cand_c = load_trimesh(cand_c_path, process=False, merge_vertices=True)
                dev_c = _bidirectional_surface_deviation(orig_mesh, cand_c)
                if dev_c["max_dev_mm"] <= float(max_dev_mm) and qa_c["ready_to_print"]:
                    fallback_reason = (
                        f"{method} failed strict_mesh_qa ({'; '.join(qa['issues'][:2])}); "
                        f"switched to quadric decimation ({tf} faces, max_dev={dev_c['max_dev_mm']:.4f} mm)"
                    )
                    method = "pymeshlab_quadric_qa_fallback"
                    export_info = export_trimesh(cand_c, out_path)
                    qa = strict_mesh_qa(out_path, expected_bodies=expected_bodies)
                    reloaded_simp = load_trimesh(out_path, process=False, merge_vertices=True)
                    cleaned = bool(q_cleaned)
                    break

    deviation = _bidirectional_surface_deviation(orig_mesh, reloaded_simp)
    within_budget = bool(deviation["max_dev_mm"] <= float(max_dev_mm))

    return to_json_safe(
        {
            "out_path": str(Path(out_path)),
            "method": method,
            "fallback_reason": fallback_reason,
            "tolerance_mm": float(tolerance_mm) if target_faces is None else None,
            "target_faces": int(target_faces) if target_faces is not None else None,
            "max_dev_budget_mm": float(max_dev_mm),
            "orig_faces": orig_faces,
            "simplified_faces": int(len(reloaded_simp.faces)),
            "reduction_ratio": float(1.0 - (len(reloaded_simp.faces) / orig_faces)) if orig_faces > 0 else 0.0,
            "post_cleanup_applied": cleaned,
            "export_info": export_info,
            "deviation": deviation,
            "within_budget": within_budget,
            "qa": qa,
            "ready_to_print": bool(qa["ready_to_print"]),
        }
    )


# ---------------------------------------------------------------------------
# 6. export_and_verify_step
# ---------------------------------------------------------------------------


def export_and_verify_step(
    mesh_path: str | Path | trimesh.Trimesh,
    step_path: str | Path,
    sew_tol: float = 0.01,
    max_facets: int = 350000,
    expected_bodies: int = 1,
    freecadcmd: str = DEFAULT_FREECADCMD,
) -> dict[str, Any]:
    """Convert a triangle mesh to a B-Rep solid STEP file via headless freecadcmd and reload-verify."""
    fc_path = Path(freecadcmd)
    if not fc_path.is_file():
        raise FileNotFoundError(f"FreeCAD CLI not found at: {fc_path}")

    out_step = Path(step_path).resolve()

    mesh = load_trimesh(mesh_path, process=False, merge_vertices=True)
    source_faces = int(len(mesh.faces))
    if source_faces == 0:
        raise ValueError("Cannot export STEP from an empty mesh.")

    decimated = False
    with tempfile.TemporaryDirectory() as td, staged_outputs([out_step]) as staged:
        td_path = Path(td)
        tmp_step = staged.path(out_step)
        if source_faces > int(max_facets):
            # Decimate oversized mesh before B-Rep sewing
            raw_ply = td_path / "raw.ply"
            mesh.export(str(raw_ply))
            ms = pymeshlab.MeshSet()
            ms.load_new_mesh(str(raw_ply))
            ms.meshing_decimation_quadric_edge_collapse(
                targetfacenum=int(max_facets),
                preservetopology=True,
                preservenormal=True,
                planarquadric=True,
                optimalplacement=True,
                autoclean=True,
            )
            stl_input = td_path / "input_decimated.stl"
            ms.save_current_mesh(str(stl_input))
            exported_faces = int(ms.current_mesh().face_number())
            decimated = True
        elif (
            isinstance(mesh_path, trimesh.Trimesh)
            or Path(mesh_path).suffix.lower() != ".stl"
        ):
            stl_input = td_path / "input.stl"
            mesh.export(str(stl_input), file_type="stl")
            exported_faces = source_faces
        else:
            stl_input = Path(mesh_path).resolve()
            exported_faces = source_faces

        sentinel = "MESHKIT_STEP_RESULT:"
        fc_script = f"""
import json, sys
import Mesh, Part

stl_path = {str(stl_input)!r}
step_path = {str(tmp_step)!r}
sew_tol = {float(sew_tol)!r}

m = Mesh.Mesh(stl_path)
made = []
for body in m.getSeparateComponents():
    shape = Part.Shape()
    shape.makeShapeFromMesh(body.Topology, sew_tol)
    solid = Part.makeSolid(Part.makeShell(shape.Faces))
    if solid.Volume < 0:
        solid.reverse()
    made.append(solid)
(made[0] if len(made) == 1 else Part.makeCompound(made)).exportStep(step_path)

reloaded = Part.read(step_path)
solids = reloaded.Solids
bb = reloaded.BoundBox
res = {{
    "solids": int(len(solids)),
    "shells": int(len(reloaded.Shells)),
    "faces": int(len(reloaded.Faces)),
    "is_valid": bool(solids) and all(s.isValid() for s in solids),
    "is_closed": bool(solids) and all(s.isClosed() for s in solids),
    "volume_cm3": float(sum(s.Volume for s in solids) / 1000.0),
    "bbox": {{
        "min_mm": [float(bb.XMin), float(bb.YMin), float(bb.ZMin)],
        "max_mm": [float(bb.XMax), float(bb.YMax), float(bb.ZMax)],
        "extents_mm": [float(bb.XLength), float(bb.YLength), float(bb.ZLength)],
    }},
}}
print({sentinel!r} + json.dumps(res))
"""
        script_file = td_path / "convert_step.py"
        script_file.write_text(fc_script, encoding="utf-8")

        proc = subprocess.run(
            [str(fc_path), str(script_file)],
            capture_output=True,
            text=True,
            check=False,
        )

        parsed: dict[str, Any] | None = None
        for line in proc.stdout.splitlines():
            if line.startswith(sentinel):
                parsed = json.loads(line[len(sentinel) :])
                break

        if proc.returncode != 0 or parsed is None:
            raise RuntimeError(
                f"FreeCAD STEP export/verification failed (rc={proc.returncode}).\n"
                f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2000:]}"
            )

        size_bytes = os.path.getsize(tmp_step) if tmp_step.is_file() else 0
        verified = bool(
            parsed["solids"] == int(expected_bodies)
            and parsed["is_valid"]
            and parsed["is_closed"]
            and parsed["volume_cm3"] > 0.0
            and size_bytes > 0
        )
        if verified:
            staged.commit()

    return to_json_safe(
        {
            "mesh_path": None if isinstance(mesh_path, trimesh.Trimesh) else str(Path(mesh_path)),
            "step_path": str(out_step),
            "size_bytes": int(size_bytes),
            "sew_tol": float(sew_tol),
            "source_faces": source_faces,
            "exported_mesh_faces": exported_faces,
            "decimated": decimated,
            "solids": parsed["solids"],
            "shells": parsed["shells"],
            "faces": parsed["faces"],
            "is_valid": parsed["is_valid"],
            "is_closed": parsed["is_closed"],
            "volume_cm3": parsed["volume_cm3"],
            "bbox": parsed["bbox"],
            "verified": verified,
        }
    )
