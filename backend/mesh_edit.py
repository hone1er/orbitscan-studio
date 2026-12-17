# SPDX-License-Identifier: AGPL-3.0-or-later
"""Edit a scanned mesh directly: remove a circled area, cut flat, drill, add a simple shape, smooth.

Every operation is plain geometry on the model the user sees. See docs/MESH_EDIT.md for the format.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

import manifold3d as m3d
import numpy as np
import trimesh

from backend.cad_cleanup import _is_watertight_after_stl_f32, close_mesh_watertight

MAX_OPERATIONS = 10
MAX_POLYGON_POINTS = 512
MIN_SIZE_MM, MAX_SIZE_MM = 0.2, 2000.0
MAX_COORD_MM = 100_000.0
# Loose bits smaller than this share of the part are dropped after a cut
CRUMB_FRACTION = 0.01
FLAT_FACE_WARP = 0.01


class MeshEditError(ValueError):
    """The edit cannot be done. The message is shown to the user as it is."""


# ── Checking the request ─────────────────────────────────────────────────────


def _number(raw: Any, name: str, low: float, high: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise MeshEditError(f"{name} must be a number.")
    if not low <= raw <= high:
        raise MeshEditError(f"{name} must be between {low:g} and {high:g}.")
    return float(raw)


def _vector(raw: Any, name: str) -> List[float]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise MeshEditError(f"{name} must be three numbers.")
    return [_number(v, name, -MAX_COORD_MM, MAX_COORD_MM) for v in raw]


def _direction(raw: Any, name: str) -> List[float]:
    v = np.array(_vector(raw, name))
    length = float(np.linalg.norm(v))
    if length < 1e-6:
        raise MeshEditError(f"{name} has no length.")
    return (v / length).tolist()


def validate_selection(raw: Any, *, kind: Optional[str] = None) -> Dict[str, Any]:
    """Check one selection from the 3D view. `kind` limits it to `lasso` or `point`."""
    if not isinstance(raw, dict) or raw.get("kind") not in ("lasso", "point") or (kind and raw["kind"] != kind):
        raise MeshEditError("Circle an area on the part first." if kind == "lasso" else "Pick a place on the part first.")
    if raw["kind"] == "point":
        return {"kind": "point", "point": _vector(raw.get("point"), "point"), "normal": _direction(raw.get("normal"), "normal")}

    polygon = raw.get("polygon")
    if not isinstance(polygon, (list, tuple)) or not 3 <= len(polygon) <= MAX_POLYGON_POINTS:
        raise MeshEditError(f"The circled area needs 3 to {MAX_POLYGON_POINTS} points.")
    points = []
    for p in polygon:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise MeshEditError("Each point of the circled area needs two numbers.")
        points.append([_number(v, "polygon", -10.0, 10.0) for v in p])
    matrix = raw.get("view_proj")
    if not isinstance(matrix, (list, tuple)) or len(matrix) != 16:
        raise MeshEditError("view_proj must be 16 numbers.")
    matrix = [_number(v, "view_proj", -1e9, 1e9) for v in matrix]
    if abs(np.linalg.det(np.array(matrix).reshape(4, 4))) < 1e-15:
        raise MeshEditError("view_proj cannot be used: it has no inverse.")
    depth = raw.get("depth", "through")
    if depth not in ("through", "front"):
        raise MeshEditError("depth must be 'through' or 'front'.")
    return {"kind": "lasso", "polygon": points, "view_proj": matrix, "depth": depth}


def _validate_remove(raw: Dict[str, Any]) -> Dict[str, Any]:
    return {"selection": validate_selection(raw.get("selection"), kind="lasso")}


def _validate_cut(raw: Dict[str, Any]) -> Dict[str, Any]:
    return {"point": _vector(raw.get("point"), "point"), "normal": _direction(raw.get("normal"), "normal")}


def _validate_hole(raw: Dict[str, Any]) -> Dict[str, Any]:
    depth = raw.get("depth_mm")
    return {
        "point": _vector(raw.get("point"), "point"),
        "direction": _direction(raw.get("direction"), "direction"),
        "diameter_mm": _number(raw.get("diameter_mm"), "The hole diameter in mm", MIN_SIZE_MM, MAX_SIZE_MM),
        "depth_mm": None if depth is None else _number(depth, "The hole depth in mm", MIN_SIZE_MM, MAX_SIZE_MM),
    }


def _validate_add(raw: Dict[str, Any]) -> Dict[str, Any]:
    shape = raw.get("shape")
    if shape not in ("cylinder", "box"):
        raise MeshEditError("The added shape must be a cylinder or a box.")
    size, count = raw.get("size_mm"), 2 if shape == "cylinder" else 3
    if not isinstance(size, (list, tuple)) or len(size) != count:
        raise MeshEditError("A cylinder needs a diameter and a height." if count == 2 else "A box needs a length, a width and a height.")
    return {
        "shape": shape,
        "point": _vector(raw.get("point"), "point"),
        "direction": _direction(raw.get("direction"), "direction"),
        "size_mm": [_number(v, "The size in mm", MIN_SIZE_MM, MAX_SIZE_MM) for v in size],
        "embed_mm": _number(raw.get("embed_mm", 1.0), "embed_mm", 0.0, 100.0),
    }


def _validate_smooth(raw: Dict[str, Any]) -> Dict[str, Any]:
    return {**_validate_remove(raw), "strength": _number(raw.get("strength", 0.5), "strength", 0.0, 1.0)}


def validate_operations(raw: Any) -> List[Dict[str, Any]]:
    """Return clean operations holding only known fields, or raise MeshEditError."""
    if not isinstance(raw, (list, tuple)) or not raw:
        raise MeshEditError("There is nothing to do yet.")
    if len(raw) > MAX_OPERATIONS:
        raise MeshEditError(f"That is more than {MAX_OPERATIONS} changes at once. Split it into smaller edits.")
    clean = []
    for item in raw:
        op = item.get("op") if isinstance(item, dict) else None
        if not isinstance(op, str) or op not in _OPERATIONS:
            raise MeshEditError(f"Unknown change. Use one of: {', '.join(_OPERATIONS)}.")
        clean.append({"op": op, **_OPERATIONS[op][0](item)})
    return clean


# ── Meshes ───────────────────────────────────────────────────────────────────


def _to_manifold(mesh: trimesh.Trimesh) -> Optional[m3d.Manifold]:
    try:
        solid = m3d.Manifold(m3d.Mesh(np.asarray(mesh.vertices, dtype=np.float32), np.asarray(mesh.faces, dtype=np.uint32)))
    except (m3d.ManifoldError, RuntimeError, ValueError):
        return None
    if solid.is_empty():
        return None
    return solid


def _to_trimesh(solid: m3d.Manifold) -> trimesh.Trimesh:
    out = solid.to_mesh()
    return trimesh.Trimesh(vertices=np.asarray(out.vert_properties)[:, :3], faces=np.asarray(out.tri_verts), process=False)


def _load(path: Path) -> trimesh.Trimesh:
    mesh = trimesh.load(str(path), force="mesh")
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) < 4:
        raise MeshEditError("This model is empty.")
    return mesh


def _load_solid(path: Path) -> Tuple[m3d.Manifold, List[str]]:
    mesh = _load(path)
    if mesh.is_watertight and mesh.volume < 0:
        mesh.invert()
    solid = _to_manifold(mesh)
    if solid is not None:
        return solid, []
    z0 = float(mesh.bounds[0, 2])
    closed, info = close_mesh_watertight(mesh, taubin_iterations=0)
    closed.apply_translation([0.0, 0.0, z0])  # closing sets the part on Z = 0, but selections use the original frame
    solid = _to_manifold(closed)
    if solid is None:
        raise MeshEditError("This model has gaps that could not be closed, so it cannot be edited.")
    if info["closure_method"] == "manifold_level_set_solid":
        return solid, ["The model had gaps, so its whole surface was rebuilt and lost some detail."]
    return solid, ["Small gaps in the model were closed first."]


# ── Selections ───────────────────────────────────────────────────────────────


def _project(selection: Dict[str, Any], points: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """STL points to normalized device coordinates, and which of them are in front of the viewer."""
    matrix = np.array(selection["view_proj"]).reshape(4, 4).T
    clip = np.c_[points, np.ones(len(points))] @ matrix.T
    in_front = clip[:, 3] > 1e-9
    return clip[:, :3] / np.where(in_front, clip[:, 3], 1.0)[:, None], in_front


def _lasso_prism(selection: Dict[str, Any], solid: m3d.Manifold) -> m3d.Manifold:
    """The space behind the drawn loop, as deep as the part."""
    ndc, in_front = _project(selection, _to_trimesh(solid).vertices)
    if not in_front.any():
        raise MeshEditError("The circled area does not touch the part.")
    z = ndc[in_front, 2]
    pad = 0.02 * max(float(np.ptp(z)), 1e-6)
    z_near, z_far = float(z.min()) - pad, float(z.max()) + pad

    polygon = np.array(selection["polygon"])
    x, y = polygon.T
    if np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y) < 0:
        polygon = polygon[::-1]  # only loops that run counter-clockwise count as filled
    loop = m3d.CrossSection([polygon])
    if loop.is_empty() or loop.area() < 1e-7:
        raise MeshEditError("The circled area is too small.")
    block = _to_trimesh(m3d.Manifold.extrude(loop, 1.0))
    # Straight lines stay straight in a perspective view, so moving the corners is exact
    corners = np.c_[block.vertices[:, :2], z_near + block.vertices[:, 2] * (z_far - z_near), np.ones(len(block.vertices))]
    world = corners @ np.linalg.inv(np.array(selection["view_proj"]).reshape(4, 4).T).T
    if np.any(np.abs(world[:, 3]) < 1e-12) or np.any(np.sign(world[:, 3]) != np.sign(world[0, 3])):
        raise MeshEditError("Zoom out a little and circle the area again.")
    prism = trimesh.Trimesh(vertices=world[:, :3] / world[:, 3:], faces=block.faces, process=False)
    if prism.volume < 0:
        prism.invert()
    result = _to_manifold(prism)
    if result is None:
        raise MeshEditError("The circled area could not be used. Draw it again as one simple loop.")
    return result


def _covered_pieces(selection: Dict[str, Any], solid: m3d.Manifold) -> List[m3d.Manifold]:
    """What the loop covers: everything behind it, or only the piece nearest the viewer."""
    pieces = [p for p in (solid ^ _lasso_prism(selection, solid)).decompose() if p.volume() > 1e-6]
    if not pieces:
        raise MeshEditError("The circled area does not touch the part.")
    if selection["depth"] == "through":
        return pieces
    # Crumbs from a rough surface can sit in front, so they do not count as the nearest piece
    largest = max(p.volume() for p in pieces)
    solid_pieces = [p for p in pieces if p.volume() >= 0.02 * largest]
    return [min(solid_pieces, key=lambda p: float(_project(selection, _to_trimesh(p).vertices)[0][:, 2].min()))]


def _in_polygon(points: np.ndarray, polygon: np.ndarray) -> np.ndarray:
    inside = np.zeros(len(points), dtype=bool)
    x, y = points[:, 0], points[:, 1]
    for (x1, y1), (x2, y2) in zip(polygon, np.roll(polygon, -1, axis=0), strict=True):
        crosses = (y1 > y) != (y2 > y)
        if y1 != y2:
            inside ^= crosses & (x < (x2 - x1) * (y - y1) / (y2 - y1) + x1)
    return inside


def _visible_faces(selection: Dict[str, Any], mesh: trimesh.Trimesh, front: m3d.Manifold) -> np.ndarray:
    """Faces inside the loop, turned to the viewer, on the nearest piece."""
    corners, in_front = _project(selection, mesh.vertices)
    tri = corners[mesh.faces][:, :, :2]
    # The sign of a triangle's area on screen says which way it faces
    a, b = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    area = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    seen = _in_polygon(tri.mean(axis=1), np.array(selection["polygon"])) & in_front[mesh.faces].all(axis=1) & (area > 0)
    lo, hi = np.array(front.bounding_box()).reshape(2, 3)
    centers = mesh.triangles_center
    return np.flatnonzero(seen & np.all((centers >= lo - 1e-3) & (centers <= hi + 1e-3), axis=1))


def _seen_surface(selection: Dict[str, Any], mesh: trimesh.Trimesh) -> Tuple[np.ndarray, np.ndarray]:
    """Places on the surface the viewer sees inside the loop, and the face at each one. The most central comes first.

    Looks through a grid of points on screen, so a large flat face counts even if the loop is smaller than its triangles.
    """
    polygon = np.array(selection["polygon"])
    lo, hi = polygon.min(axis=0), polygon.max(axis=0)
    grid = np.stack(np.meshgrid(*(np.linspace(lo[i], hi[i], 23)[1:-1] for i in (0, 1))), axis=-1).reshape(-1, 2)
    grid = grid[_in_polygon(grid, polygon)]
    grid = grid[np.argsort(np.linalg.norm(grid - polygon.mean(axis=0), axis=1))]

    corners, in_front = _project(selection, mesh.vertices)
    tri = corners[mesh.faces]
    near_loop = in_front[mesh.faces].all(axis=1) & (tri[:, :, :2].max(axis=1) >= lo).all(axis=1) & (tri[:, :, :2].min(axis=1) <= hi).all(axis=1)
    faces = np.flatnonzero(near_loop)
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = np.moveaxis(tri[faces], 0, 2)
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    seen, hit_faces = [], []
    for x, y in grid:
        with np.errstate(divide="ignore", invalid="ignore"):
            u = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / area
            v = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / area
        hits = np.flatnonzero((area > 0) & (u >= 0) & (v >= 0) & (u + v <= 1))
        if len(hits):
            z = az[hits] + u[hits] * (bz - az)[hits] + v[hits] * (cz - az)[hits]
            seen.append([x, y, float(z.min()), 1.0])
            hit_faces.append(faces[hits[np.argmin(z)]])
    if not seen:
        raise MeshEditError("The circled area does not touch the part.")
    world = np.array(seen) @ np.linalg.inv(np.array(selection["view_proj"]).reshape(4, 4).T).T
    return world[:, :3] / world[:, 3:], np.array(hit_faces)


def describe_selection(stl: Path, selection: Dict[str, Any]) -> Dict[str, Any]:
    """Facts about a selection for the AI: how big it is, where it is and whether it is flat."""
    selection = validate_selection(selection)
    solid, _ = _load_solid(Path(stl))
    mesh = _to_trimesh(solid)
    if selection["kind"] == "lasso":
        boxes = np.array([p.bounding_box() for p in _covered_pieces(selection, solid)])
        size = boxes[:, 3:].max(axis=0) - boxes[:, :3].min(axis=0)
        points, faces = _seen_surface(selection, mesh)
        center, normals = points[0], mesh.face_normals[faces]
    else:
        near, _, face = trimesh.proximity.closest_point(mesh, [selection["point"]])
        center = near[0]
        radius = max(1.5, 0.04 * float(np.linalg.norm(mesh.extents)))
        faces = np.flatnonzero(
            (np.linalg.norm(mesh.triangles_center - center, axis=1) <= radius)
            & (mesh.face_normals @ np.array(selection["normal"]) > 0.3)
        )
        faces = faces if len(faces) else face
        points = mesh.triangles[faces].reshape(-1, 3)
        size, normals = np.ptp(points, axis=0), mesh.face_normals[faces] * mesh.area_faces[faces, None]

    normal = normals.sum(axis=0)
    normal = normal / max(float(np.linalg.norm(normal)), 1e-12)
    middle = np.median(points, axis=0)
    _, _, axes = np.linalg.svd(points - points.mean(axis=0), full_matrices=False)
    plane_normal = axes[2] if axes[2] @ normal >= 0 else -axes[2]
    off = np.abs((points - middle) @ plane_normal)
    is_flat = bool(np.percentile(off, 90) <= max(0.3, FLAT_FACE_WARP * float(np.linalg.norm(np.ptp(points, axis=0)))))
    return {
        "size_mm": np.round(size, 2).tolist(),
        "center": np.round(center, 3).tolist(),
        "normal": np.round(normal, 4).tolist(),
        "is_flat": is_flat,
        "plane": {"point": np.round(middle, 3).tolist(), "normal": np.round(plane_normal, 4).tolist()} if is_flat else None,
    }


# ── Operations ───────────────────────────────────────────────────────────────


def _along(direction: List[float]) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Two sideways axes and the direction itself, with the first one as level as possible."""
    z = np.array(direction)
    x = np.cross([0.0, 0.0, 1.0], z)
    if np.linalg.norm(x) < 1e-6:
        x = np.array([1.0, 0.0, 0.0])
    x /= np.linalg.norm(x)
    return x, np.cross(z, x), z


def _place(shape: m3d.Manifold, point: np.ndarray, direction: List[float]) -> m3d.Manifold:
    """Move a shape built along +Z so it starts at `point` and runs along `direction`."""
    return shape.transform(np.column_stack([*_along(direction), point]))


def _remove_region(solid: m3d.Manifold, op: Dict[str, Any], warnings: List[str]) -> m3d.Manifold:
    selection = op["selection"]
    covered = _covered_pieces(selection, solid)
    if selection["depth"] == "through":
        return solid - _lasso_prism(selection, solid)
    return solid - covered[0]


def _cut_plane(solid: m3d.Manifold, op: Dict[str, Any], warnings: List[str]) -> m3d.Manifold:
    return solid.trim_by_plane(tuple(op["normal"]), float(np.dot(op["normal"], op["point"])))


def _hole(solid: m3d.Manifold, op: Dict[str, Any], warnings: List[str]) -> m3d.Manifold:
    radius, depth = op["diameter_mm"] / 2.0, op["depth_mm"]
    direction = np.array(op["direction"])
    # Start a little outside, so bumps around the edge do not leave a skin over the hole
    clearance = min(1.0 + radius, 5.0)
    box = np.array(solid.bounding_box())
    reach = float(np.linalg.norm(box[3:] - box[:3])) if depth is None else depth
    drill = _place(
        m3d.Manifold.cylinder(clearance + reach, radius, radius, 96), np.array(op["point"]) - clearance * direction, op["direction"]
    )
    result = solid - drill
    if solid.volume() - result.volume() < 1e-3 * math.pi * radius**2:
        raise MeshEditError("The hole misses the part. Tap the surface where it should start.")
    if depth is not None and result.genus() > solid.genus():
        warnings.append("The part is thinner than the hole is deep here, so the hole goes all the way through.")
    return result


def _add_shape(solid: m3d.Manifold, op: Dict[str, Any], warnings: List[str]) -> m3d.Manifold:
    size, embed = op["size_mm"], op["embed_mm"]
    height = size[-1] + embed
    if op["shape"] == "cylinder":
        shape, base = m3d.Manifold.cylinder(height, size[0] / 2.0, size[0] / 2.0, 96), math.pi * size[0] ** 2 / 4.0
    else:
        shape = m3d.Manifold.cube((size[0], size[1], height), False).translate((-size[0] / 2.0, -size[1] / 2.0, 0.0))
        base = size[0] * size[1]
    shape = _place(shape, np.array(op["point"]) - embed * np.array(op["direction"]), op["direction"])
    shared = (solid ^ shape).volume()
    if shared < 1e-6:
        raise MeshEditError("The new shape does not touch the part. Tap the surface where it should go.")
    if embed > 0 and shared < 0.5 * base * embed:
        warnings.append("The new shape only partly touches the part, because the surface there is not flat. It may be weak.")
    return solid + shape


def _smooth_region(solid: m3d.Manifold, op: Dict[str, Any], warnings: List[str]) -> m3d.Manifold:
    selection, mesh = op["selection"], _to_trimesh(solid)
    front = _covered_pieces({**selection, "depth": "front"}, solid)[0]
    faces = _visible_faces(selection, mesh, front)
    inside = np.zeros(len(mesh.vertices), dtype=bool)
    inside[np.unique(mesh.faces[faces])] = True
    if inside.sum() < 4:
        raise MeshEditError("There is nothing to smooth here. The surface is already plain, or the circle is too small.")

    edges = mesh.edges_unique
    degree = np.bincount(edges.ravel(), minlength=len(inside)).astype(float)
    # The edge of the circle stays put and the effect fades in over a few triangles, so no step shows
    weight = inside.astype(float)
    for _ in range(4):
        low = np.ones(len(inside))
        np.minimum.at(low, edges[:, 0], weight[edges[:, 1]])
        np.minimum.at(low, edges[:, 1], weight[edges[:, 0]])
        weight = np.where(inside, 0.5 * (weight + low), 0.0)
    vertices = np.array(mesh.vertices, dtype=np.float64)
    for _ in range(int(round(5 + 75 * op["strength"]))):
        total = np.zeros_like(vertices)
        np.add.at(total, edges[:, 0], vertices[edges[:, 1]])
        np.add.at(total, edges[:, 1], vertices[edges[:, 0]])
        vertices += 0.5 * weight[:, None] * (total / np.maximum(degree, 1.0)[:, None] - vertices)
    result = _to_manifold(trimesh.Trimesh(vertices=vertices, faces=mesh.faces, process=False))
    if result is None:
        raise MeshEditError("This area could not be smoothed. Try a smaller circle or less smoothing.")
    return result


_OPERATIONS: Dict[str, Tuple[Callable[..., Dict[str, Any]], Callable[..., m3d.Manifold]]] = {
    "remove_region": (_validate_remove, _remove_region),
    "cut_plane": (_validate_cut, _cut_plane),
    "hole": (_validate_hole, _hole),
    "add_shape": (_validate_add, _add_shape),
    "smooth_region": (_validate_smooth, _smooth_region),
}


def _drop_crumbs(before: m3d.Manifold, after: m3d.Manifold) -> Tuple[m3d.Manifold, int, int]:
    """Remove tiny loose bits a cut left behind. Returns the part, how many bits went and how many pieces are left."""
    pieces = after.decompose()
    if len(pieces) <= len(before.decompose()):
        return after, 0, len(pieces)
    limit = CRUMB_FRACTION * max(p.volume() for p in pieces)
    kept = [p for p in pieces if p.volume() >= limit]
    if len(kept) == len(pieces):
        return after, 0, len(pieces)
    return m3d.Manifold.batch_boolean(kept, m3d.OpType.Add), len(pieces) - len(kept), len(kept)


def _printable(solid: m3d.Manifold) -> trimesh.Trimesh:
    """A mesh that is still closed after it is stored as STL, which rounds every coordinate."""
    for tolerance in (0.0, 0.002, 0.01):
        mesh = _to_trimesh(solid.simplify(tolerance) if tolerance else solid)
        if _is_watertight_after_stl_f32(mesh):
            return mesh
    return _to_trimesh(solid)


def apply_operations(src: Path, dst: Path, operations: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Apply the operations in order and write the result to `dst`. `src` is only read. Nothing is moved or recentred."""
    operations = validate_operations(operations)
    solid, warnings = _load_solid(Path(src))
    original, dropped = solid, 0
    for op in operations:
        changed = _OPERATIONS[op["op"]][1](solid, op, warnings)
        if changed.is_empty() or changed.volume() < 1e-3:
            raise MeshEditError("That would remove the whole part.")
        changed, crumbs, pieces = _drop_crumbs(solid, changed)
        dropped += crumbs
        if pieces > len(solid.decompose()):
            warnings.append(f"The part is now in {pieces} separate pieces.")
        solid = changed

    mesh = _printable(solid)
    closed = _is_watertight_after_stl_f32(mesh)
    if not closed:
        warnings.append("The edited model is not fully closed. Check it in your slicer before printing.")
    dst = Path(dst)
    tmp = dst.with_name(f".{dst.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(mesh.export(file_type="stl"))
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)

    def dims(m: m3d.Manifold) -> Dict[str, float]:
        box = np.array(m.bounding_box())
        return dict(zip("xyz", np.round(box[3:] - box[:3], 2).tolist(), strict=True))

    return {
        "dimensions_before_mm": dims(original),
        "dimensions_after_mm": dims(solid),
        "volume_removed_cm3": round((original - solid).volume() / 1000.0, 3) + 0.0,
        "volume_added_cm3": round((solid - original).volume() / 1000.0, 3) + 0.0,
        "pieces_dropped": dropped,
        "is_watertight": closed,
        "warnings": list(dict.fromkeys(warnings)),
    }
