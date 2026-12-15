# SPDX-License-Identifier: AGPL-3.0-or-later
"""Print-readiness checks on one exported mesh: topology, wall thickness, body count, banding, and where defects are."""

from __future__ import annotations

import gc
import math
from pathlib import Path
import tempfile
from typing import Any, Mapping, Sequence

import numpy as np
import pymeshlab
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
import trimesh

from meshkit.evidence import set_aside, set_verdict
from meshkit.io_utils import face_components, load_trimesh, raycast_first_hit, to_json_safe

# The coarse "default" weld (0.01 % of the bounding-box diagonal) merges features up to ~0.03 mm apart. It finds
# fragile seams but also flags healthy dense meshes, so by user decision it warns and never blocks.
WARN_ONLY_WELDS = ("default",)

THICKNESS_TOL_MM = 0.01  # tessellation/rounding allowance on the minimum wall, reported in every result
OPPOSED_COS = -0.85  # entry and exit faces within ~32 deg of parallel count as the two sides of a wall
DECLARED_MAX_SHARE = 0.10  # a declared thin feature is one feature, not a tenth of the part
DECLARED_FLOOR_MM = 0.8  # two 0.4 mm lines
PARALLEL_COS = -math.cos(math.radians(5.0))  # within 5 deg: a constant-thickness section, never an edge effect
EDGE_PROBE_WALLS = 1.25  # an edge is excused when the solid is a full wall wide this many walls in from it
EDGE_REACH_WALLS = 1.03  # ...and the edge is within this many walls; the 3% lets a CAD or scan-fit 45 deg chamfer that comes
# out at 44.5-44.9 deg pass like 45 does (measured: 44.0 passes, 43.5 fails)
SHARP_EDGE_DEG = math.degrees(2 * math.atan(0.5))  # 53.1 deg: sharper, the tip stays under one wall wide for more than a wall's depth
SHARP_TIP_MM = 0.4  # a tip narrower than one 0.4 mm line is a knife edge, not a flat
SLIT_MM = 0.01  # faces closer than this inside the solid are a hairline slit; the slicer fuses it
SLIT_STEP_MM = 1e-5  # how far past a face a continuing ray starts (Magnum v7's slits are 0.7 and 1.1 um wide)
DEFECT_CLUSTER_MM = 3.0
MAX_DEFECTS = 12


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def edge_counts(faces: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return unique sorted undirected edges and their incident face counts."""
    if len(faces) == 0:
        return np.empty((0, 2), dtype=np.int64), np.empty((0,), dtype=np.int64)
    edges = np.vstack([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    edges_sorted = np.sort(edges, axis=1)
    return np.unique(edges_sorted, axis=0, return_counts=True)


def cluster_points(points: np.ndarray, radius: float) -> np.ndarray:
    """Label points so that chains of points closer than about `radius` share a label; memory stays bounded."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    if len(pts) == 0:
        return np.empty(0, dtype=np.int64)
    _, cell = np.unique(np.floor(pts / (radius / 2.0)).astype(np.int64), axis=0, return_inverse=True)
    cell = cell.reshape(-1)
    n = int(cell.max()) + 1
    counts = np.bincount(cell)
    reps = np.column_stack([np.bincount(cell, weights=pts[:, k]) / counts for k in range(3)])
    pairs = cKDTree(reps).query_pairs(radius, output_type="ndarray")
    graph = coo_matrix((np.ones(len(pairs), dtype=bool), (pairs[:, 0], pairs[:, 1])), shape=(n, n))
    _, labels = connected_components(graph, directed=False)
    return labels[cell]


def in_region(points: np.ndarray, region: Sequence[float]) -> np.ndarray:
    """Mask of points inside an axis-aligned box `[xmin, ymin, zmin, xmax, ymax, zmax]` in model coordinates."""
    r = np.asarray(region, dtype=np.float64)
    return np.all((points >= r[:3]) & (points <= r[3:]), axis=1)


def _defect_clusters(points: np.ndarray, kind: str, severity: str, detail: str = "") -> list[dict[str, Any]]:
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    labels = cluster_points(pts, DEFECT_CLUSTER_MM)
    out = []
    for lab in np.unique(labels):
        c = pts[labels == lab]
        lo, hi = c.min(axis=0), c.max(axis=0)
        out.append(
            {
                "kind": kind,
                "severity": severity,
                "xyz_mm": np.round((lo + hi) / 2, 2).tolist(),
                "size_mm": round(float(np.linalg.norm(hi - lo)), 2),
                "count": int(len(c)),
                **({"detail": detail} if detail else {}),
            }
        )
    return sorted(out, key=lambda d: -d["count"])


def _cap_defects(defects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the list short but show every kind: round-robin over kinds, blocking kinds first."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for d in defects:
        groups.setdefault((d["severity"], d["kind"]), []).append(d)
    ordered = [groups[k] for k in sorted(groups, key=lambda k: (k[0] != "blocking", k[1]))]
    out: list[dict[str, Any]] = []
    for severity in ("blocking", "warning"):
        lists = [g for g in ordered if g[0]["severity"] == severity]
        for rank in range(max((len(g) for g in lists), default=0)):
            for g in lists:
                if rank < len(g) and len(out) < MAX_DEFECTS:
                    out.append(g[rank])
    return out


# ---------------------------------------------------------------------------
# Topology
# ---------------------------------------------------------------------------


def _weld_label(threshold: float | int | str | None) -> str:
    if threshold is None:
        return "none"
    return threshold if isinstance(threshold, str) else f"{float(threshold):g}"


def _prepare_pymeshlab_source(path_or_mesh: str | Path | trimesh.Trimesh, mesh: trimesh.Trimesh, tmp_dir: Path) -> Path:
    """Return a mesh path pymeshlab can load (an STL/PLY/OBJ as is, anything else through a temporary PLY)."""
    if not isinstance(path_or_mesh, trimesh.Trimesh):
        p = Path(path_or_mesh)
        if p.exists() and p.suffix.lower() in {".stl", ".ply"}:
            return p
    tmp_ply = tmp_dir / "qa_input.ply"
    mesh.export(str(tmp_ply))
    return tmp_ply


def _run_weld_sweep(
    source_path: Path, weld_thresholds: Sequence[float | str | None]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Topology and self-intersection counts at each weld threshold, plus where the problems are."""
    sweeps: dict[str, dict[str, Any]] = {}
    defects: list[dict[str, Any]] = []
    located: set[str] = set()
    for thr in weld_thresholds:
        label = _weld_label(thr)
        ms = pymeshlab.MeshSet()
        ms.load_new_mesh(str(source_path))
        if isinstance(thr, str) and thr.lower() == "default":
            ms.meshing_merge_close_vertices()
        elif thr is not None:
            ms.meshing_merge_close_vertices(threshold=pymeshlab.PureValue(float(thr)))

        topo = ms.get_topological_measures()
        self_intersections = 0
        if ms.current_mesh().face_number() > 0:
            try:
                ms.compute_selection_by_self_intersections_per_face()
                self_intersections = int(ms.current_mesh().selected_face_number())
            except Exception:
                self_intersections = -1

        sweeps[label] = {
            "threshold": thr,
            "vertices": int(topo.get("vertices_number", 0)),
            "faces": int(topo.get("faces_number", 0)),
            "genus": int(topo["genus"]) if "genus" in topo else None,
            "is_two_manifold": bool(topo.get("is_mesh_two_manifold", False)),
            "non_two_manifold_edges": int(topo.get("non_two_manifold_edges", 0)),
            "non_two_manifold_vertices": int(topo.get("non_two_manifold_vertices", 0)),
            "boundary_edges": int(topo.get("boundary_edges", 0)),
            "connected_components": int(topo.get("connected_components_number", 0)),
            "self_intersections": self_intersections,
        }

        severity = "warning" if label in WARN_ONLY_WELDS else "blocking"
        kinds = {
            "self_intersection": self_intersections > 0,
            "non_manifold_edge": sweeps[label]["non_two_manifold_edges"] > 0 and severity == "warning",
        }
        wanted = {k for k, hit in kinds.items() if hit and f"{severity}:{k}" not in located}
        if wanted:
            cm = ms.current_mesh()
            V, F = cm.vertex_matrix(), np.asarray(cm.face_matrix(), dtype=np.int64)
            detail = f"after {label} weld"
            if "self_intersection" in wanted:
                sel = np.asarray(cm.face_selection_array(), dtype=bool)
                defects += _defect_clusters(V[F[sel]].mean(axis=1), "self_intersection", severity, detail)
            if "non_manifold_edge" in wanted:
                e, n = edge_counts(F)
                defects += _defect_clusters(V[e[n > 2]].mean(axis=1), "non_manifold_edge", severity, detail)
            located |= {f"{severity}:{k}" for k in wanted}
    return sweeps, defects


SMALL_BODY_SHARE = 0.01  # a separate body under 1 % of the volume is a chip; the real multi-body parts here are 16 % or more


def _body_table(mesh: trimesh.Trimesh, labels: np.ndarray, components: int) -> list[dict[str, Any]]:
    """Volume (enclosed, from the divergence theorem per body), share, extent and centre of each body, largest first."""
    tri = mesh.triangles
    signed = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])) / 6.0
    vols = np.abs(np.bincount(labels, weights=signed, minlength=components))
    total = float(vols.sum()) or 1.0
    out = []
    for c in np.argsort(-vols):
        v = mesh.vertices[np.unique(mesh.faces[labels == c])]
        lo, hi = v.min(axis=0), v.max(axis=0)
        out.append(
            {
                "volume_mm3": round(float(vols[c]), 2),
                "share": round(float(vols[c] / total), 5),
                "extent_mm": np.round(hi - lo, 2).tolist(),
                "center_mm": np.round((lo + hi) / 2, 2).tolist(),
            }
        )
    return out


def strict_mesh_qa(
    path_or_mesh: str | Path | trimesh.Trimesh,
    weld_thresholds: Sequence[float | str | None] = (None, 1e-4, 1e-3, "default"),
    knife_angle_deg: float = 150.0,
    degen_area: float = 1e-6,
    expected_bodies: int = 1,
    small_bodies: int = 0,
    small_region: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Topology gate: watertight, winding, body count, weld sweeps, self-intersections and knife folds.

    `passed` is the verdict; `blocking` and `warnings` hold the reasons and `defects` says where they are.
    The coarse "default" weld only warns. `ready_to_print` and `issues` are aliases of `passed` and `blocking`.
    `bodies` lists each body's volume, share and extent. A body under SMALL_BODY_SHARE of the total volume is a chip
    or fragment and blocks, even when the count matches, unless `small_bodies` declares that many (and, with
    `small_region`, it lies inside that box: a chip elsewhere still blocks).
    """
    src_path = None if isinstance(path_or_mesh, trimesh.Trimesh) else str(Path(path_or_mesh))
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)

    n_verts = int(len(mesh.vertices))
    n_faces = int(len(mesh.faces))
    is_watertight = bool(mesh.is_watertight) if n_faces > 0 else False
    is_winding_consistent = bool(mesh.is_winding_consistent) if n_faces > 0 else False
    components, labels = face_components(mesh)

    edges, counts = edge_counts(np.asarray(mesh.faces, dtype=np.int64))
    boundary_edges = int(np.sum(counts == 1))
    nonmanifold_edges = int(np.sum(counts > 2))

    volume_cm3 = float(mesh.volume / 1000.0) if (n_faces > 0 and is_watertight) else None
    extents_mm = mesh.extents.tolist() if n_verts > 0 else [0.0, 0.0, 0.0]

    angles = np.asarray(mesh.face_adjacency_angles, dtype=np.float64) if n_faces > 0 else np.empty(0)
    convex = np.asarray(mesh.face_adjacency_convex, dtype=bool) if n_faces > 0 else np.empty(0, dtype=bool)
    knife = angles > math.radians(knife_angle_deg)
    knife_edges = int(np.sum(knife))
    sharp_convex_120 = int(np.sum((angles > math.radians(120.0)) & convex)) if len(convex) == len(angles) else 0
    max_dihedral_deg = float(np.degrees(np.max(angles))) if len(angles) > 0 else 0.0

    areas = np.asarray(mesh.area_faces, dtype=np.float64) if n_faces > 0 else np.empty(0)
    degenerate_faces = int(np.sum(areas < degen_area)) if len(areas) > 0 else 0
    min_face_area = float(np.min(areas)) if len(areas) > 0 else 0.0

    weld_sweeps: dict[str, dict[str, Any]] = {}
    weld_defects: list[dict[str, Any]] = []
    if n_faces > 0:
        with tempfile.TemporaryDirectory() as td:
            weld_sweeps, weld_defects = _run_weld_sweep(_prepare_pymeshlab_source(path_or_mesh, mesh, Path(td)), weld_thresholds)

    blocking: list[str] = []
    warnings: list[str] = []
    defects: list[dict[str, Any]] = []
    mid = mesh.vertices[edges].mean(axis=1) if n_faces else np.empty((0, 3))

    if n_faces == 0:
        blocking.append("Mesh contains zero faces.")
    if not is_watertight:
        blocking.append("Mesh is not watertight (trimesh).")
    if not is_winding_consistent:
        blocking.append("Face winding is inconsistent (trimesh).")
    if components != int(expected_bodies):
        plural = "components" if expected_bodies != 1 else "component"
        blocking.append(f"Expected {expected_bodies} connected {plural}, found {components}.")
        comp_area = np.bincount(labels, weights=areas, minlength=components) if n_faces else np.empty(0)
        for c in np.argsort(-comp_area)[int(expected_bodies) :][:MAX_DEFECTS]:
            v = mesh.vertices[np.unique(mesh.faces[labels == c])]
            defects.append(
                {
                    "kind": "extra_body",
                    "severity": "blocking",
                    "xyz_mm": np.round((v.min(axis=0) + v.max(axis=0)) / 2, 2).tolist(),
                    "size_mm": round(float(np.linalg.norm(np.ptp(v, axis=0))), 2),
                    "count": int(np.sum(labels == c)),
                }
            )
    body_table = _body_table(mesh, labels, components) if n_faces else []
    small = [b for b in body_table if b["share"] < SMALL_BODY_SHARE]
    if small_region is not None:
        astray = [b for b in small if not in_region(np.array([b["center_mm"]]), small_region)[0]]
        small = [b for b in small if b not in astray]
        if astray:
            b = astray[0]
            blocking.append(
                f"{len(astray)} body(ies) under {SMALL_BODY_SHARE:.0%} of the volume outside the declared small_bodies region "
                f"({b['volume_mm3']:g} mm^3, {b['extent_mm']} mm at {b['center_mm']}): a chip or fragment, not the declared body."
            )
            defects += [
                {"kind": "small_body", "severity": "blocking", "xyz_mm": b["center_mm"], "size_mm": round(float(np.linalg.norm(b["extent_mm"])), 2),
                 "count": 1, "detail": f"{b['volume_mm3']:g} mm^3, outside the declared region"}
                for b in astray[:MAX_DEFECTS]
            ]  # fmt: skip
    if len(small) > int(small_bodies):
        b = small[0]
        blocking.append(
            f"{len(small)} body(ies) under {SMALL_BODY_SHARE:.0%} of the volume ({b['volume_mm3']:g} mm^3, {b['extent_mm']} mm at "
            f"{b['center_mm']}): a chip or fragment, not a part. Remove it, or declare it in the spec (small_bodies)."
        )
        defects += [
            {"kind": "small_body", "severity": "blocking", "xyz_mm": b["center_mm"], "size_mm": round(float(np.linalg.norm(b["extent_mm"])), 2),
             "count": 1, "detail": f"{b['volume_mm3']:g} mm^3, {b['share']:.2%} of the volume"}
            for b in small[:MAX_DEFECTS]
        ]  # fmt: skip
    if boundary_edges > 0:
        blocking.append(f"Mesh has {boundary_edges} boundary edges (open holes).")
        defects += _defect_clusters(mid[counts == 1], "hole", "blocking")
    if nonmanifold_edges > 0:
        blocking.append(f"Mesh has {nonmanifold_edges} non-manifold edges.")
        defects += _defect_clusters(mid[counts > 2], "non_manifold_edge", "blocking")
    if volume_cm3 is not None and volume_cm3 <= 0:
        blocking.append(f"Mesh has non-positive signed volume ({volume_cm3:.4f} cm^3; inverted normals).")
    if knife_edges > 0:
        blocking.append(f"Mesh has {knife_edges} knife-edge folds exceeding {knife_angle_deg:g} deg.")
        defects += _defect_clusters(mesh.vertices[mesh.face_adjacency_edges[knife]].mean(axis=1), "knife_fold", "blocking")
    if degenerate_faces > 0:
        warnings.append(f"Mesh has {degenerate_faces} degenerate faces (area < {degen_area:g} mm^2).")

    for label, sweep in weld_sweeps.items():
        target = warnings if label in WARN_ONLY_WELDS else blocking
        if sweep["boundary_edges"] > 0:
            target.append(f"Weld sweep '{label}' has {sweep['boundary_edges']} boundary edges.")
        if sweep["non_two_manifold_edges"] > 0:
            target.append(f"Weld sweep '{label}' has {sweep['non_two_manifold_edges']} non-2-manifold edges.")
        if sweep["non_two_manifold_vertices"] > 0:
            target.append(f"Weld sweep '{label}' has {sweep['non_two_manifold_vertices']} non-2-manifold vertices.")
        if sweep["self_intersections"] < 0:
            blocking.append(f"Weld sweep '{label}': the self-intersection check could not run.")
        elif sweep["self_intersections"] > 0:
            target.append(f"Weld sweep '{label}' has {sweep['self_intersections']} self-intersecting faces.")
    defects += weld_defects

    rep = {
        "path": src_path,
        "vertices": n_verts,
        "faces": n_faces,
        "is_watertight": is_watertight,
        "is_winding_consistent": is_winding_consistent,
        "connected_components": components,
        "expected_bodies": int(expected_bodies),
        "bodies": body_table,
        "boundary_edges": boundary_edges,
        "nonmanifold_edges": nonmanifold_edges,
        "volume_cm3": volume_cm3,
        "extents_mm": extents_mm,
        "area_mm2": float(mesh.area) if n_faces > 0 else 0.0,
        "knife_angle_deg": float(knife_angle_deg),
        "knife_edges": knife_edges,
        "max_dihedral_deg": max_dihedral_deg,
        "sharp_convex_120": sharp_convex_120,
        "degen_area_threshold": float(degen_area),
        "degenerate_faces": degenerate_faces,
        "min_face_area": min_face_area,
        "weld_sweeps": weld_sweeps,
        "ready_to_print": not blocking,
    }
    set_verdict(rep, blocking, warnings)
    rep["issues"] = rep["blocking"]
    rep["defect_count"] = len(defects)
    rep["defects"] = _cap_defects(defects)
    return to_json_safe(rep)


# ---------------------------------------------------------------------------
# Wall thickness
# ---------------------------------------------------------------------------


def _cast(mesh: trimesh.Trimesh, origins: np.ndarray, dirs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Distance to the first hit (inf on a miss) and whether that hit leaves the solid (the ray started inside)."""
    dist = np.full(len(origins), np.inf)
    leaves = np.zeros(len(origins), dtype=bool)
    ray, tri, loc = raycast_first_hit(mesh, origins, dirs)
    dist[ray] = np.linalg.norm(loc - origins[ray], axis=1)
    leaves[ray] = np.einsum("ij,ij->i", mesh.face_normals[tri], dirs[ray]) > 0
    return dist, leaves


def _gap_to_opposed_face(
    mesh: trimesh.Trimesh, points: np.ndarray, face_normals: np.ndarray, dirs: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """Gap from each surface point, out through its face along `dirs` (default: the face normal), to the next face, and
    whether that face looks back at it (normals opposed): the two sides of a slit, not a neighbour across a crease."""
    dirs = face_normals if dirs is None else dirs
    gap = np.full(len(points), np.inf)
    facing = np.zeros(len(points), dtype=bool)
    ray, tri, loc = raycast_first_hit(mesh, points + dirs * SLIT_STEP_MM, dirs)
    gap[ray] = np.linalg.norm(loc - points[ray], axis=1)
    facing[ray] = np.einsum("ij,ij->i", mesh.face_normals[tri], face_normals[ray]) < OPPOSED_COS
    return gap, facing


def _width(mesh: trimesh.Trimesh, centres: np.ndarray, axes: np.ndarray) -> np.ndarray:
    """Width of the solid through each centre along its axis; inf when the centre is not inside the solid."""
    d, leaves = _cast(mesh, np.vstack([centres, centres]), np.vstack([axes, -axes]))
    n = len(centres)
    inside = leaves[:n] & leaves[n:]
    return np.where(inside, d[:n] + d[n:], np.inf)


def audit_wall_thickness(
    path_or_mesh: str | Path | trimesh.Trimesh,
    min_thickness_mm: float = 2.0,
    samples: int = 80000,
    seed: int = 42,
    cluster_distance_mm: float = 5.0,
    thin_features: Sequence[Mapping[str, Any]] = (),
    tolerance_mm: float = THICKNESS_TOL_MM,
) -> dict[str, Any]:
    """Measure wall thickness by casting rays inward from surface samples to the opposite wall.

    Opposed faces (within ~32 deg): the ray length is the thickness. Faces meeting at a steeper angle (a wedge, a fin,
    a corner): the width across the wedge's bisector at the middle of the ray. A short reading is excused only at an
    edge of a full wall: the two faces are not parallel, an edge is within one required wall in the direction where
    they meet, and 1.25 required walls further from that edge the solid is at least the required wall wide. So
    parallel-sided bars, ribs, lips and beads always count, and so does a fin or wedge sharper than about 45 deg. An excused edge sharper than 53 deg whose tip is narrower than one 0.4 mm line is a sharp edge: it
    warns (`sharp_edges`, with location and angle) and never blocks. `thin_features` (`{name, region, min_mm,
    reason}`) set a lower minimum inside a box. `samples` is a floor: large parts get one sample per mm^2 (to 500k).
    """
    src_path = None if isinstance(path_or_mesh, trimesh.Trimesh) else str(Path(path_or_mesh))
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    if len(mesh.faces) == 0:
        raise ValueError("Cannot audit wall thickness on an empty mesh.")

    n_samples = max(1, int(samples), int(min(500_000, mesh.area)))
    pts, face_idx = trimesh.sample.sample_surface(mesh, count=n_samples, seed=int(seed))
    normals = np.asarray(mesh.face_normals[face_idx], dtype=np.float64)
    ray, tri, loc = raycast_first_hit(mesh, pts - 1e-3 * normals, -normals)
    pts, normals = pts[ray], normals[ray]
    chord = np.linalg.norm(loc - pts, axis=1)
    far = np.asarray(mesh.face_normals[tri], dtype=np.float64)
    general = float(min_thickness_mm)

    # Hairline slits: the slicer fuses faces under SLIT_MM apart, so a wall is measured across its slit, and a sample on
    # a slit face (an opposed face looks at it across the gap) is inside the wall, not one of its sides.
    inner = np.zeros(len(pts), dtype=bool)
    slit_at: list[np.ndarray] = []
    slit_gaps: list[np.ndarray] = []
    cand = np.flatnonzero(chord < general)
    if len(cand):
        gap, facing = _gap_to_opposed_face(mesh, pts[cand], normals[cand])
        on_face = (gap < SLIT_MM) & facing
        inner[cand[on_face]] = True
        slit_at.append(pts[cand[on_face]])
        slit_gaps.append(gap[on_face])
        k = cand[~on_face]
        gap, facing = _gap_to_opposed_face(mesh, loc[k], far[k], -normals[k])
        cross = (gap < SLIT_MM) & facing
        d = -normals[k]
        if np.any(cross):
            k, d, gap = k[cross], d[cross], gap[cross]
            back_in = loc[k] + d * gap[:, None]
            r2, t2, l2 = raycast_first_hit(mesh, back_in + d * SLIT_STEP_MM, d)
            k, gap = k[r2], gap[r2]
            slit_at.append(loc[k])
            slit_gaps.append(gap)
            chord[k] = np.linalg.norm(l2 - pts[k], axis=1)
            far[k] = mesh.face_normals[t2]
    cos = np.einsum("ij,ij->i", far, normals)
    opposed = (cos < OPPOSED_COS) & ~inner

    # Required minimum per sample: the general wall, or the lowest declared feature minimum covering it.
    required = np.full(len(pts), general)
    feature_of = np.full(len(pts), -1)
    for i, feat in enumerate(thin_features):
        mask = in_region(pts, feat["region"]) & (float(feat["min_mm"]) < required)
        required[mask] = float(feat["min_mm"])
        feature_of[mask] = i

    # Wall axis and thickness: the ray itself on opposed faces, the bisector width on a wedge or corner.
    centre = pts - normals * (chord[:, None] / 2.0)
    axis = normals.copy()
    thickness = chord.copy()
    wedge = np.flatnonzero(~opposed & ~inner & (chord < 2.0 * general))
    if len(wedge):
        m = normals[wedge] - far[wedge]
        axis[wedge] = m / np.linalg.norm(m, axis=1, keepdims=True)
        thickness[wedge] = _width(mesh, centre[wedge], axis[wedge])
    measured = opposed.copy()
    measured[wedge] = True
    short = measured & (thickness < required - tolerance_mm)

    # Excuse a short reading at a bevelled or rounded edge of a full wall, and nothing else.
    excused = np.zeros(len(pts), dtype=bool)
    sharp = np.zeros(len(pts), dtype=bool)
    angle = np.full(len(pts), np.nan)
    idx = np.flatnonzero(short & (cos > PARALLEL_COS))
    if len(idx):
        tip = normals[idx] + far[idx]  # where the two faces meet: towards the edge of a bevel, rounding or corner
        tip /= np.linalg.norm(tip, axis=1, keepdims=True)
        to_edge, _ = _cast(mesh, centre[idx], tip)
        deeper = _width(mesh, centre[idx] - tip * (EDGE_PROBE_WALLS * required[idx, None]), axis[idx])
        excused[idx] = (to_edge < EDGE_REACH_WALLS * required[idx]) & (deeper >= required[idx] - tolerance_mm)
        # Sharp edge: the two faces meet at a knife edge (not a flat or a rounding) at under SHARP_EDGE_DEG.
        angle[idx] = np.degrees(np.arccos(np.clip(-cos[idx], -1.0, 1.0)))
        near_tip = centre[idx] + tip * np.clip(np.where(np.isfinite(to_edge), to_edge, 0.0) - SHARP_TIP_MM / 2, 0.0, None)[:, None]
        tip_width = _width(mesh, near_tip, axis[idx])  # measured 0.2 mm inside where the solid ends
        sharp[idx] = excused[idx] & (angle[idx] < SHARP_EDGE_DEG) & (tip_width < SHARP_TIP_MM)
    wall = measured & ~excused
    thin = short & ~excused

    blocking: list[str] = []
    warnings: list[str] = []
    if len(ray) == 0:
        blocking.append("No inward ray hit anything: the mesh is open or inverted, so thickness is unknown.")
    elif not np.any(wall):
        warnings.append("No wall could be measured, so thickness is unknown.")

    clusters: list[dict[str, Any]] = []
    if np.any(thin):
        t_pts, t_val, t_req = pts[thin], thickness[thin], required[thin]
        labels = cluster_points(t_pts, float(cluster_distance_mm))
        for lab in np.unique(labels):
            m = labels == lab
            clusters.append(
                {
                    "count": int(m.sum()),
                    "fraction_of_hits": float(m.sum() / len(pts)),
                    "centroid_mm": t_pts[m].mean(axis=0).tolist(),
                    "size_mm": round(float(np.linalg.norm(np.ptp(t_pts[m], axis=0))), 2),
                    "min_thickness_mm": float(t_val[m].min()),
                    "mean_thickness_mm": float(t_val[m].mean()),
                    "required_mm": float(t_req[m].max()),
                }
            )
        # Regions of several samples first, so the headline names the real feature, not a lone reading at a pointed corner.
        clusters.sort(key=lambda c: (c["count"] == 1, c["min_thickness_mm"], -c["count"]))
        for i, c in enumerate(clusters, start=1):
            c["cluster_id"] = i
        w = clusters[0]
        blocking.append(
            f"{len(clusters)} thin wall region(s); worst at {np.round(w['centroid_mm'], 1).tolist()}: "
            f"{w['count']} sample(s), thinnest {w['min_thickness_mm']:.2f} mm (needs {w['required_mm']:g})"
            + (f"; {lone} other region(s) are single samples at corners" if w["count"] > 1 and (lone := sum(c["count"] == 1 for c in clusters)) else "")
            + "."
        )

    sharp_edges: list[dict[str, Any]] = []
    if np.any(sharp):
        s_pts, s_ang = pts[sharp], angle[sharp]
        labels = cluster_points(s_pts, float(cluster_distance_mm))
        for lab in np.unique(labels):
            m = labels == lab
            sharp_edges.append(
                {
                    "count": int(m.sum()),
                    "centroid_mm": np.round(s_pts[m].mean(axis=0), 2).tolist(),
                    "size_mm": round(float(np.linalg.norm(np.ptp(s_pts[m], axis=0))), 2),
                    "angle_deg": round(float(np.median(s_ang[m])), 1),
                }
            )
        sharp_edges.sort(key=lambda e: (e["angle_deg"], -e["count"]))
        e = sharp_edges[0]
        warnings.append(
            f"Sharp edge: {len(sharp_edges)} region(s) where faces meet at under {SHARP_EDGE_DEG:.0f} deg in a knife edge; the tip "
            f"prints rounded and weak (not blocking). Sharpest {e['angle_deg']:g} deg at {np.round(e['centroid_mm'], 1).tolist()}."
        )

    slits: list[dict[str, Any]] = []
    s_pts = np.vstack(slit_at) if slit_at else np.zeros((0, 3))
    if len(s_pts):
        s_gap = np.concatenate(slit_gaps)
        labels = cluster_points(s_pts, float(cluster_distance_mm))
        for lab in np.unique(labels):
            m = labels == lab
            slits.append(
                {
                    "count": int(m.sum()),
                    "centroid_mm": np.round(s_pts[m].mean(axis=0), 2).tolist(),
                    "size_mm": round(float(np.linalg.norm(np.ptp(s_pts[m], axis=0))), 2),
                    "max_gap_mm": round(float(s_gap[m].max()), 5),
                }
            )
        slits.sort(key=lambda e: -e["count"])
        e = slits[0]
        warnings.append(
            f"Hairline slit: {len(slits)} region(s) where two faces inside the solid are under {SLIT_MM:g} mm apart (widest "
            f"{max(x['max_gap_mm'] for x in slits):.4f} mm); walls are measured across it. The slicer fuses it, so it prints "
            f"(not blocking), but close it in a rebuild: largest at {np.round(e['centroid_mm'], 1).tolist()}."
        )

    declared = []
    for i, feat in enumerate(thin_features):
        used = wall & (feature_of == i) & (thickness < general - tolerance_mm)
        declared.append(
            {
                "name": feat["name"],
                "min_mm": float(feat["min_mm"]),
                "reason": feat["reason"],
                "thin_samples_allowed": int(np.sum(used & ~thin)),
                "measured_min_mm": round(float(thickness[used].min()), 3) if np.any(used) else None,
                "surface_share": round(float(np.mean(in_region(pts, feat["region"]))), 4) if len(pts) else 0.0,
            }
        )
        d = declared[-1]
        if d["surface_share"] > DECLARED_MAX_SHARE:
            warnings.append(
                f"Declared thin feature '{d['name']}' covers {d['surface_share']:.0%} of the surface: a box that large is a "
                "lower wall in disguise. Use one tight box per feature."
            )
        if d["min_mm"] < DECLARED_FLOOR_MM:
            warnings.append(f"Declared thin feature '{d['name']}' allows {d['min_mm']:g} mm, under the {DECLARED_FLOOR_MM:g} mm (two lines) floor.")

    vals = thickness[wall]
    q = [float(x) for x in np.quantile(vals, [0.001, 0.01, 0.05, 0.5])] if len(vals) else [None] * 4
    n_thin = int(np.sum(thin))
    rep = {
        "path": src_path,
        "min_thickness_mm": float(min_thickness_mm),
        "tolerance_mm": float(tolerance_mm),
        "samples_requested": n_samples,
        "samples_hit": int(len(pts)),
        "hit_rate": float(len(pts) / n_samples),
        "not_a_wall": int(np.sum(~measured)),
        "excused_at_edges": int(np.sum(excused)),
        "sharp_edges": sharp_edges,
        "slits": slits,
        "p0_1": q[0],
        "p1": q[1],
        "p5": q[2],
        "p50": q[3],
        "measured_min_mm": float(vals.min()) if len(vals) else None,
        "fraction_below_min": float(n_thin / len(pts)) if len(pts) else 1.0,
        "below_min_count": n_thin,
        "thin_cluster_count": len(clusters),
        "thin_clusters": clusters,
        "declared_thin_features": declared,
    }
    return to_json_safe(set_verdict(rep, blocking, warnings))


# ---------------------------------------------------------------------------
# Banding: visible flat strips on surfaces meant to be smooth
# ---------------------------------------------------------------------------

BANDING_MAX_STEP_DEG = 5.0
BANDING_CREASE_DEG = 25.0
BANDING_MIN_AREA_MM2 = 20.0  # smaller patches are feature corners, not a surface anyone would call banded
BANDING_MIN_STRIP_MM = 0.8  # two 0.4 mm lines; narrower strips cannot be printed as flats


def audit_banding(
    path_or_mesh: str | Path | trimesh.Trimesh,
    max_step_deg: float = BANDING_MAX_STEP_DEG,
    regions: Sequence[Sequence[float]] = (),
    blocking: bool = False,
) -> dict[str, Any]:
    """Find runs of flat strips that each turn by more than `max_step_deg`, as a too-coarse curve does.

    Faces are grouped into flats, then a flat counts as a band strip when it is at least 0.8 mm wide and turns
    the same way, by a similar angle, on opposite sides. Two neighbouring strips (three steps in a row) are
    needed, so a single designed crease, a chamfer or a shallow roof is not banding. Angles of 25 deg or more
    are creases. `regions` limits the check to boxes; without it the whole mesh is checked.
    """
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    if not 0.0 < max_step_deg < BANDING_CREASE_DEG:
        raise ValueError(f"max_step_deg must be between 0 and {BANDING_CREASE_DEG:g}, got {max_step_deg}")
    adj, ang = mesh.face_adjacency, np.degrees(mesh.face_adjacency_angles)
    n_faces = len(mesh.faces)
    bands: list[dict[str, Any]] = []
    if len(adj):
        flat = ang < 0.4 * max_step_deg
        n_flat, flat_of = connected_components(
            coo_matrix((np.ones(int(flat.sum()), dtype=bool), (adj[flat, 0], adj[flat, 1])), shape=(n_faces, n_faces)), directed=False
        )
        a, b = flat_of[adj[:, 0]], flat_of[adj[:, 1]]
        edge_v = mesh.vertices[mesh.face_adjacency_edges]
        length = np.linalg.norm(edge_v[:, 1] - edge_v[:, 0], axis=1)
        step = (a != b) & (length > 1e-9)
        # Combine all mesh edges between the same two flats into one boundary, weighted by length.
        lo, hi = np.minimum(a, b)[step].astype(np.int64), np.maximum(a, b)[step].astype(np.int64)
        _, pair = np.unique(lo * n_flat + hi, return_inverse=True)
        pair = pair.reshape(-1)
        n_pair = int(pair.max()) + 1 if len(pair) else 0
        L = length[step]
        signed = ang[step] * np.where(mesh.face_adjacency_convex[step], 1.0, -1.0)
        p_len = np.bincount(pair, weights=L, minlength=n_pair)
        p_ang = np.bincount(pair, weights=L * signed, minlength=n_pair) / np.maximum(p_len, 1e-12)
        mids = edge_v[step].mean(axis=1)
        p_mid = np.column_stack([np.bincount(pair, weights=L * mids[:, k], minlength=n_pair) for k in range(3)]) / np.maximum(p_len, 1e-12)[:, None]
        p_lo, p_hi = np.zeros(n_pair, dtype=np.int64), np.zeros(n_pair, dtype=np.int64)
        p_lo[pair], p_hi[pair] = lo, hi

        area = np.bincount(flat_of, weights=mesh.area_faces, minlength=n_flat)
        center = np.column_stack(
            [np.bincount(flat_of, weights=mesh.area_faces * mesh.triangles_center[:, k], minlength=n_flat) for k in range(3)]
        ) / np.maximum(area, 1e-12)[:, None]

        ok = (np.abs(p_ang) >= max_step_deg) & (np.abs(p_ang) < BANDING_CREASE_DEG)
        strip = np.concatenate([p_lo[ok], p_hi[ok]])
        s_ang, s_len = np.tile(p_ang[ok], 2), np.tile(p_len[ok], 2)
        s_dir = np.tile(p_mid[ok], (2, 1)) - center[strip]
        s_dist = np.linalg.norm(s_dir, axis=1)
        s_dir /= np.maximum(s_dist, 1e-12)[:, None]
        width = np.zeros(n_flat)
        longest = np.zeros(n_flat)
        np.maximum.at(longest, strip, s_len)
        has = longest > 0
        width[has] = area[has] / longest[has]

        is_band = np.zeros(n_flat, dtype=bool)
        turn = np.zeros(n_flat)
        order = np.argsort(strip, kind="stable")
        strip, s_ang, s_len, s_dir = strip[order], s_ang[order], s_len[order], s_dir[order]
        starts = np.flatnonzero(np.r_[True, strip[1:] != strip[:-1]]) if len(strip) else np.empty(0, dtype=np.int64)
        ends = np.r_[starts[1:], len(strip)]
        for s0, s1 in zip(starts, ends, strict=False):
            f = strip[s0]
            if s1 - s0 < 2 or width[f] < BANDING_MIN_STRIP_MM:
                continue
            keep = s_len[s0:s1] > 0.3 * longest[f]
            an, dr = s_ang[s0:s1][keep], s_dir[s0:s1][keep]
            same = (np.sign(an)[:, None] == np.sign(an)[None]) & (np.abs(an)[:, None] < 3.0 * np.abs(an)[None]) & (np.abs(an)[None] < 3.0 * np.abs(an)[:, None])
            hit = same & (dr @ dr.T < -0.3)
            if hit.any():
                is_band[f] = True
                turn[f] = float(np.max(np.abs(an[hit.any(axis=1)])))

        # Keep strips that touch another strip of similar width, and report each connected run once. The width
        # test leaves out the broad flat between two fillets, which also turns the same way on both sides.
        both = ok & is_band[p_lo] & is_band[p_hi] & (width[p_lo] < 4.0 * width[p_hi]) & (width[p_hi] < 4.0 * width[p_lo])
        _, run = connected_components(coo_matrix((np.ones(int(both.sum()), dtype=bool), (p_lo[both], p_hi[both])), shape=(n_flat, n_flat)), directed=False)
        in_run = np.zeros(n_flat, dtype=bool)
        in_run[p_lo[both]] = in_run[p_hi[both]] = True
        if regions:
            in_run &= np.any([in_region(center, r) for r in regions], axis=0)
        face_run = np.where(in_run[flat_of], run[flat_of], -1)
        for r in np.unique(run[in_run]):
            f_ids = np.flatnonzero(in_run & (run == r))
            if len(f_ids) < 2:
                continue
            v = mesh.vertices[np.unique(mesh.faces[face_run == r])]
            t, w = float(np.median(turn[f_ids])), float(np.median(width[f_ids]))
            bands.append(
                {
                    "xyz_mm": np.round(np.average(center[f_ids], axis=0, weights=area[f_ids]), 2).tolist(),
                    "size_mm": round(float(np.linalg.norm(np.ptp(v, axis=0))), 1),
                    "area_mm2": round(float(area[f_ids].sum()), 1),
                    "strips": int(len(f_ids)),
                    "median_step_deg": round(t, 2),
                    "max_step_deg": round(float(turn[f_ids].max()), 2),
                    "strip_width_mm": round(w, 2),
                    "depth_mm": round(w * math.radians(t) / 8.0, 4),
                }
            )
    bands = [b for b in bands if b["area_mm2"] >= BANDING_MIN_AREA_MM2]
    bands.sort(key=lambda d: -d["area_mm2"] * d["median_step_deg"])
    msgs = [
        f"Banding: {b['strips']} flat strips about {b['strip_width_mm']:g} mm wide turning {b['median_step_deg']:g} deg each at {b['xyz_mm']} "
        f"({b['area_mm2']:g} mm^2). These are real facets; export with a finer chord if the surface should be smooth."
        for b in bands[:3]
    ]
    rep = {
        "max_step_deg": float(max_step_deg),
        "crease_deg": BANDING_CREASE_DEG,
        "regions": [list(r) for r in regions],
        "band_count": len(bands),
        "banded_area_mm2": round(sum(b["area_mm2"] for b in bands), 1),
        "bands": bands[:MAX_DEFECTS],
    }
    return to_json_safe(set_verdict(rep, msgs if blocking else [], [] if blocking else msgs))


# ---------------------------------------------------------------------------
# Preflight: one verdict for one mesh
# ---------------------------------------------------------------------------

EXTENT_TOL_MM = 0.5


def preflight(
    path: str | Path,
    spec: Mapping[str, Any] | None = None,
    min_thickness_mm: float | None = None,
    overhang_deg: float = 45.0,
    samples: int = 40000,
    closeup_png: str | Path | None = None,
) -> dict[str, Any]:
    """Run every print-readiness check on an exported mesh and return one verdict with reasons and locations."""
    from meshkit.qa_dfam import analyze_fdm_dfam

    if closeup_png is not None:
        set_aside(closeup_png)
    spec = spec or {}
    min_wall = float(min_thickness_mm if min_thickness_mm is not None else spec.get("min_wall_mm", 2.0))
    bodies = int(spec.get("expected_bodies", 1))
    small_ok = int((spec.get("small_bodies") or {}).get("count", 0))
    small_region = (spec.get("small_bodies") or {}).get("region")
    thin_features = spec.get("thin_features", [])
    smooth = spec.get("smooth_surfaces") or {}

    # Load once: each load of a 1M-face 3MF leaves over 1 GB of parser garbage behind.
    mesh = load_trimesh(path, process=False, merge_vertices=True)
    gc.collect()
    qa = strict_mesh_qa(mesh, expected_bodies=bodies, small_bodies=small_ok, small_region=small_region)
    if qa["faces"] == 0:
        return to_json_safe(
            set_verdict({"path": str(Path(path)), "faces": 0, "ready_to_print": False}, qa["blocking"], qa["warnings"])
        )
    gc.collect()
    wall = audit_wall_thickness(mesh, min_thickness_mm=min_wall, samples=samples, thin_features=thin_features)
    gc.collect()
    band = audit_banding(
        mesh,
        max_step_deg=float(smooth.get("max_step_deg", BANDING_MAX_STEP_DEG)),
        regions=smooth.get("regions") or (),
        blocking=bool(smooth.get("blocking", False)),
    )
    gc.collect()
    dfam = analyze_fdm_dfam(mesh, overhang_deg=overhang_deg)

    size_errors = []
    for d in spec.get("dimensions", []):
        if "extent_axis" in d:
            got = float(qa["extents_mm"]["xyz".index(d["extent_axis"])])
            tol = float(d.get("tolerance_mm", EXTENT_TOL_MM))
            if abs(got - float(d["value_mm"])) > tol:
                size_errors.append(f"Dimension '{d['name']}': model is {got:.2f} mm along {d['extent_axis']}, spec says {d['value_mm']:g} +/- {tol:g}.")

    defects = list(qa["defects"])
    defects += [
        {
            "kind": "thin_wall",
            "severity": "blocking",
            "xyz_mm": np.round(c["centroid_mm"], 2).tolist(),
            "size_mm": c["size_mm"],
            "count": c["count"],
            "detail": f"{c['min_thickness_mm']:.2f} mm, needs {c['required_mm']:g}",
        }
        for c in wall["thin_clusters"]
    ]
    defects += [
        {"kind": "sharp_edge", "severity": "warning", "xyz_mm": e["centroid_mm"], "size_mm": e["size_mm"], "count": e["count"],
         "detail": f"{e['angle_deg']:g} deg knife edge"}
        for e in wall["sharp_edges"]
    ] + [
        {"kind": "slit", "severity": "warning", "xyz_mm": e["centroid_mm"], "size_mm": e["size_mm"], "count": e["count"],
         "detail": f"faces {e['max_gap_mm']:.4f} mm apart inside the solid"}
        for e in wall["slits"]
    ]  # fmt: skip
    defects += [
        {
            "kind": "banding",
            "severity": "blocking" if smooth.get("blocking") else "warning",
            "xyz_mm": b["xyz_mm"],
            "size_mm": b["size_mm"],
            "count": b["strips"],
            "detail": f"{b['median_step_deg']:g} deg per {b['strip_width_mm']:g} mm strip",
        }
        for b in band["bands"]
    ]
    exceptions = [{"kind": "thin_feature", **f} for f in wall["declared_thin_features"]]
    if bodies != 1:
        exceptions.append({"kind": "expected_bodies", "count": bodies, "reason": spec.get("bodies_reason", "")})
    if small_ok:
        exceptions.append({"kind": "small_bodies", **spec["small_bodies"]})

    rep: dict[str, Any] = {
        "path": str(Path(path)),
        "ready_to_print": False,
        "vertices": qa["vertices"],
        "faces": qa["faces"],
        "extents_mm": qa["extents_mm"],
        "volume_cm3": qa["volume_cm3"],
        "bodies": qa["connected_components"],
        "body_table": qa["bodies"],
        "declared_exceptions": exceptions,
        "defect_count": qa["defect_count"] + wall["thin_cluster_count"] + band["band_count"],
        "defects": _cap_defects(defects),
        "wall_thickness": {
            "min_req_mm": min_wall,
            **{k: wall[k] for k in ("tolerance_mm", "p0_1", "p1", "p5", "p50", "measured_min_mm", "fraction_below_min", "thin_cluster_count")},
            "excused_at_edges": wall["excused_at_edges"],
            "not_a_wall": wall["not_a_wall"],
            "thin_regions": [
                {"xyz_mm": np.round(c["centroid_mm"], 2).tolist(), "size_mm": c["size_mm"], "count": c["count"], "min_mm": round(c["min_thickness_mm"], 3)}
                for c in wall["thin_clusters"]
            ],
            "sharp_edges": wall["sharp_edges"],
            "slits": wall["slits"],
            "passed": wall["passed"],
        },
        "dfam": {
            "bed_contact_area_mm2": dfam["bed_contact_area_mm2"],
            "bed_flatness_residual_mm": dfam["bed_flatness_residual_mm"],
            "projected_xy_footprint_mm2": dfam["projected_xy_footprint_mm2"],
            "height_mm": dfam["height_mm"],
            "stability_ratio": dfam["stability_ratio"],
            "overhang_area_mm2": dfam["overhang_area_mm2"],
            "overhang_fraction": dfam["overhang_fraction_of_surface"],
            "top_overhang_clusters": dfam["overhang_clusters"][:3],
        },
    }
    set_verdict(
        rep,
        qa["blocking"] + wall["blocking"] + size_errors + band["blocking"],
        qa["warnings"] + wall["warnings"] + band["warnings"],
    )
    if closeup_png is not None and rep["defects"]:
        from meshkit.render_judge import render_closeup_sheet

        boxes = {}
        for i, d in enumerate(rep["defects"][:6], start=1):
            half = max(4.0, 0.75 * d["size_mm"])
            c = np.asarray(d["xyz_mm"])
            boxes[f"{i} {d['kind']}"] = [c - half, c + half]
        rep["closeup_png"] = render_closeup_sheet(mesh, boxes, closeup_png)["out_png"]
    return to_json_safe(rep)
