# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared mesh I/O, scene concatenation, unit heuristics, and JSON serialization utilities."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import os

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
import trimesh

from meshkit.evidence import staged_outputs


def to_json_safe(obj: Any) -> Any:
    """Recursively convert numpy scalars, arrays, Paths, and sets into JSON-serializable types."""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        if isinstance(obj, float) and (np.isnan(obj) or np.isinf(obj)):
            return None
        return obj
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        val = float(obj)
        return None if (np.isnan(val) or np.isinf(val)) else val
    if isinstance(obj, np.ndarray):
        return [to_json_safe(item) for item in obj.tolist()]
    if isinstance(obj, dict):
        return {str(k): to_json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_json_safe(item) for item in obj]
    return str(obj)


def _scene_to_single_trimesh(scene: trimesh.Scene) -> trimesh.Trimesh:
    """Convert a trimesh.Scene into a single Trimesh while preserving scene transforms."""
    dumped = scene.dump(concatenate=True)
    if isinstance(dumped, trimesh.Trimesh):
        return dumped
    if isinstance(dumped, list):
        meshes = [m for m in dumped if isinstance(m, trimesh.Trimesh) and len(m.faces) > 0]
        if meshes:
            return trimesh.util.concatenate(meshes)
    meshes = [
        geom for geom in scene.geometry.values() if isinstance(geom, trimesh.Trimesh) and len(geom.faces) > 0
    ]
    if not meshes:
        raise ValueError("Loaded scene contains no triangle mesh geometry.")
    return meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)


def weld_by_position(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Merge vertices that share a position, ignoring texture coordinates and normals.

    `Trimesh.merge_vertices()` keeps vertices apart when their UVs differ, so a one-piece textured
    scan looks like dozens of open shells. Texture data is dropped because one UV per vertex cannot
    represent a welded seam, and because every copy or submesh would duplicate the decoded image.
    """
    if isinstance(mesh.visual, trimesh.visual.TextureVisuals):
        mesh = trimesh.Trimesh(
            vertices=np.array(mesh.vertices), faces=np.array(mesh.faces), process=False, metadata=dict(mesh.metadata)
        )
    if len(mesh.vertices) > 0:
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
    return mesh


def face_components(mesh: trimesh.Trimesh) -> tuple[int, np.ndarray]:
    """Count edge-connected components and label each face, without copying any geometry."""
    n_faces = len(mesh.faces)
    if n_faces == 0:
        return 0, np.empty(0, dtype=np.int64)
    edges = np.sort(np.asarray(mesh.faces)[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    _, edge_id = np.unique(edges[:, 0].astype(np.int64) * len(mesh.vertices) + edges[:, 1], return_inverse=True)
    face_id = np.repeat(np.arange(n_faces), 3)
    order = np.argsort(edge_id, kind="stable")
    e, f = edge_id[order], face_id[order]
    same = e[1:] == e[:-1]
    graph = coo_matrix((np.ones(int(same.sum()), dtype=bool), (f[:-1][same], f[1:][same])), shape=(n_faces, n_faces))
    count, labels = connected_components(graph, directed=False)
    return int(count), labels


def load_trimesh(
    path: str | Path | trimesh.Trimesh,
    process: bool = False,
    merge_vertices: bool = True,
    force_single: bool = True,
) -> trimesh.Trimesh:
    """Load an OBJ, STL, 3MF, PLY, or GLB into a single Trimesh.

    If `trimesh.load` returns a `trimesh.Scene` (common for `.3mf` and multi-group `.obj`),
    scene transforms are applied and geometries concatenated when `force_single=True`.
    When `merge_vertices=True`, vertices at the same position are welded (texture data is dropped) so
    topology checks see real gaps rather than UV seams. Pass `merge_vertices=False` to keep UVs.
    """
    if isinstance(path, trimesh.Trimesh):
        mesh = path if merge_vertices and isinstance(path.visual, trimesh.visual.TextureVisuals) else path.copy()
    else:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Mesh file not found: {p}")
        loaded = trimesh.load(str(p), process=process)
        if isinstance(loaded, trimesh.Scene):
            if force_single:
                mesh = _scene_to_single_trimesh(loaded)
            else:
                geoms = [
                    g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0
                ]
                if not geoms:
                    raise ValueError(f"No triangle meshes found in scene: {p}")
                mesh = geoms[0]
        elif isinstance(loaded, trimesh.Trimesh):
            mesh = loaded
        else:
            raise TypeError(f"Unsupported object returned by trimesh.load for {p}: {type(loaded)}")

    return weld_by_position(mesh) if merge_vertices else mesh


def export_trimesh(mesh: trimesh.Trimesh, path: str | Path) -> dict[str, Any]:
    """Export a Trimesh to .stl (binary), .3mf, .obj, or .ply and reload-verify it."""
    out_path = Path(path)
    ext = out_path.suffix.lower()
    if ext not in {".stl", ".3mf", ".obj", ".ply"}:
        raise ValueError(f"Unsupported mesh export extension '{ext}' for {out_path}")
    with staged_outputs([out_path]) as staged:
        tmp = staged.path(out_path)
        mesh.export(str(tmp), **({"file_type": "stl"} if ext == ".stl" else {}))
        reloaded = load_trimesh(tmp, process=False, merge_vertices=True)
        staged.commit()
    size_bytes = os.path.getsize(out_path)
    return to_json_safe(
        {
            "path": str(out_path),
            "format": ext.lstrip("."),
            "size_bytes": size_bytes,
            "vertices": len(reloaded.vertices),
            "faces": len(reloaded.faces),
            "is_watertight": bool(reloaded.is_watertight),
            "is_winding_consistent": bool(reloaded.is_winding_consistent),
            "volume_cm3": float(reloaded.volume / 1000.0) if reloaded.is_watertight else None,
            "extents_mm": reloaded.extents.tolist(),
        }
    )


def _detect_companions(path: Path) -> dict[str, Any]:
    """Detect companion .mtl and texture image files alongside an .obj mesh."""
    companions: dict[str, Any] = {"mtl": [], "textures": []}
    if not path.exists():
        return companions
    parent = path.parent
    stem = path.stem

    mtl_candidates = sorted(parent.glob(f"{stem}*.mtl"))
    if not mtl_candidates and path.suffix.lower() == ".obj":
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as fh:
                for _ in range(50):
                    line = fh.readline()
                    if not line:
                        break
                    if line.lower().startswith("mtllib "):
                        ref = line.split(None, 1)[1].strip()
                        ref_path = parent / ref
                        if ref_path.exists():
                            mtl_candidates.append(ref_path)
        except OSError:
            pass

    seen_mtl: list[str] = []
    tex_paths: list[str] = []
    for mtl in mtl_candidates:
        s = str(mtl)
        if s not in seen_mtl:
            seen_mtl.append(s)
        try:
            with mtl.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    stripped = line.strip()
                    if stripped.lower().startswith("map_"):
                        parts = stripped.split(None, 1)
                        if len(parts) == 2:
                            tp = parent / parts[1].strip()
                            if tp.exists() and str(tp) not in tex_paths:
                                tex_paths.append(str(tp))
        except OSError:
            pass

    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        cand = parent / f"{stem}{ext}"
        if cand.exists() and str(cand) not in tex_paths:
            tex_paths.append(str(cand))

    companions["mtl"] = seen_mtl
    companions["textures"] = tex_paths
    return companions


def inspect_mesh_summary(
    path_or_mesh: str | Path | trimesh.Trimesh,
    auto_detect_units: bool = True,
) -> dict[str, Any]:
    """Return a structured summary of mesh geometry, topology, suspected units, and companions."""
    src_path: Path | None = None
    if not isinstance(path_or_mesh, trimesh.Trimesh):
        src_path = Path(path_or_mesh)
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)

    extents = np.asarray(mesh.extents, dtype=float) if len(mesh.vertices) > 0 else np.zeros(3)
    max_ext = float(extents.max()) if extents.size else 0.0
    bounds = mesh.bounds if len(mesh.vertices) > 0 else np.zeros((2, 3))
    centroid = mesh.centroid if len(mesh.vertices) > 0 else np.zeros(3)

    suspected_units = "mm"
    recommended_scale = 1.0
    if auto_detect_units and len(mesh.vertices) > 0:
        if 0.02 < max_ext < 1.5:
            suspected_units = "m"
            recommended_scale = 1000.0
        elif 1.5 <= max_ext <= 25.0:
            # Could be small part in mm or inches; flag conservatively if < 15
            suspected_units = "mm_or_in"
            recommended_scale = 1.0

    is_wt = bool(mesh.is_watertight)
    vol_mm3 = float(mesh.volume) if is_wt else None
    vol_cm3 = float(mesh.volume / 1000.0) if is_wt else None

    components, _ = face_components(mesh)

    summary: dict[str, Any] = {
        "path": str(src_path) if src_path is not None else None,
        "vertices": int(len(mesh.vertices)),
        "faces": int(len(mesh.faces)),
        "bounds_min": bounds[0].tolist(),
        "bounds_max": bounds[1].tolist(),
        "extents": extents.tolist(),
        "centroid": np.asarray(centroid, dtype=float).tolist(),
        "volume_mm3": vol_mm3,
        "volume_cm3": vol_cm3,
        "area_mm2": float(mesh.area),
        "is_watertight": is_wt,
        "is_winding_consistent": bool(mesh.is_winding_consistent),
        "euler_number": int(mesh.euler_number) if len(mesh.faces) > 0 else 0,
        "connected_components": components,
        "suspected_units": suspected_units,
        "recommended_scale_to_mm": recommended_scale,
        "companions": _detect_companions(src_path) if src_path is not None else {"mtl": [], "textures": []},
    }
    return to_json_safe(summary)


# ---------------------------------------------------------------------------
# Memory-safe ray casting
# ---------------------------------------------------------------------------

# Rays per trimesh call in the fallback path. trimesh's pure-Python ray engine (used when embree is
# absent) materializes every (ray, candidate-triangle) pair from each ray's bounding box; oblique
# rays across a large mesh overlap thousands of triangles each, so a single call with ~1e5-1e6 rays
# can allocate tens of GB. Small chunks keep the peak bounded.
_TRIMESH_FALLBACK_CHUNK = 256


def raycast_first_hit(
    mesh: trimesh.Trimesh,
    origins: np.ndarray,
    directions: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """First hit of each ray against `mesh`, with bounded memory for any ray count.

    Uses libigl's C++ AABB tree (`igl.AABB.intersect_ray_first`: exact float64, ~1e6 rays/0.1 s,
    O(rays) memory). Falls back to trimesh in small chunks if libigl is unavailable.

    Returns `(ray_index, triangle_index, locations)` for the rays that hit, matching the layout of
    `trimesh.ray.intersects_id(..., multiple_hits=False, return_locations=True)` (ray, tri swapped).
    Only hits at positive distance along the ray are returned.
    """
    o = np.ascontiguousarray(origins, dtype=np.float64).reshape(-1, 3)
    d = np.ascontiguousarray(directions, dtype=np.float64).reshape(-1, 3)
    if len(o) == 0 or len(mesh.faces) == 0:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64), np.empty((0, 3), dtype=np.float64)

    try:
        import igl
    except ImportError:  # pragma: no cover - libigl is a core dependency
        igl = None

    if igl is not None and hasattr(igl, "AABB"):
        V = np.ascontiguousarray(mesh.vertices, dtype=np.float64)
        F = np.ascontiguousarray(mesh.faces, dtype=np.int64)
        tree = igl.AABB()
        tree.init(V, F)
        fid, t, _ = tree.intersect_ray_first(V, F, o, d)
        fid = np.asarray(fid, dtype=np.int64)
        t = np.asarray(t, dtype=np.float64)
        hit = (fid >= 0) & np.isfinite(t) & (t > 0.0)
        ray_idx = np.flatnonzero(hit)
        return ray_idx, fid[hit], o[hit] + t[hit, None] * d[hit]

    rays_out: list[np.ndarray] = []
    tris_out: list[np.ndarray] = []
    locs_out: list[np.ndarray] = []
    for start in range(0, len(o), _TRIMESH_FALLBACK_CHUNK):
        sl = slice(start, start + _TRIMESH_FALLBACK_CHUNK)
        tri, ray, loc = mesh.ray.intersects_id(o[sl], d[sl], multiple_hits=False, return_locations=True)
        if len(ray):
            rays_out.append(np.asarray(ray, dtype=np.int64) + start)
            tris_out.append(np.asarray(tri, dtype=np.int64))
            locs_out.append(np.asarray(loc, dtype=np.float64))
    if not rays_out:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64), np.empty((0, 3), dtype=np.float64)
    ray_idx = np.concatenate(rays_out)
    order = np.argsort(ray_idx, kind="stable")
    return ray_idx[order], np.concatenate(tris_out)[order], np.concatenate(locs_out)[order]
