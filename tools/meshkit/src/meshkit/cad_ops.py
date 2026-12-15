# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exact manifold3d CSG, smooth SDF blending, localized patch replacement, and parametric mesh CAD operations."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import manifold3d
import numpy as np
from scipy.interpolate import PchipInterpolator
from scipy.spatial import cKDTree
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon
from skimage.measure import marching_cubes
import trimesh

from meshkit.io_utils import export_trimesh, load_trimesh, to_json_safe

try:
    import igl as _igl  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional dependency fallback
    _igl = None

__all__ = [
    "to_manifold",
    "to_trimesh",
    "box_manifold",
    "boolean_op",
    "smoothstep3",
    "smoothstep5",
    "smin",
    "smax",
    "rounded_intersect",
    "chamfer_45",
    "radial_keepout_mask",
    "make_sdf_grid",
    "eval_sdf",
    "sdf_to_patch_mesh",
    "replace_box_with_patch",
    "slice_polygons",
    "loft_buffered_polygon",
    "extrude_pchip_cutter",
    "warp_mesh_smooth",
    "mirror_mesh_clean",
    "load_trimesh",
    "export_trimesh",
    "to_json_safe",
]

MeshInput = str | Path | trimesh.Trimesh | manifold3d.Manifold

_AXIS_INDEX = {"x": 0, "y": 1, "z": 2}
_OP_MAP = {
    "union": manifold3d.OpType.Add,
    "difference": manifold3d.OpType.Subtract,
    "intersection": manifold3d.OpType.Intersect,
}


# ---------------------------------------------------------------------------
# 1. Exact manifold3d <-> trimesh conversions & CSG
# ---------------------------------------------------------------------------


def to_manifold(mesh_or_path: MeshInput, weld: bool = True) -> manifold3d.Manifold:
    """Convert a Trimesh, mesh file path, or Manifold into a verified manifold3d.Manifold.

    Welds duplicate vertices (when ``weld=True``), fixes outward face normals, and calls
    ``mf_mesh.merge()`` when needed so watertight meshes convert cleanly with
    ``status() == manifold3d.Error.NoError``.
    """
    if isinstance(mesh_or_path, manifold3d.Manifold):
        if mesh_or_path.status() != manifold3d.Error.NoError:
            raise ValueError(f"Input Manifold has error status: {mesh_or_path.status()}")
        return mesh_or_path

    mesh = load_trimesh(mesh_or_path, process=False, merge_vertices=weld)
    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise ValueError("Cannot convert an empty mesh to a Manifold.")

    if weld:
        mesh.merge_vertices()

    # Remove degenerate triangles whose vertices collapsed after welding.
    faces = np.asarray(mesh.faces, dtype=np.int64)
    valid_face = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 2] != faces[:, 0])
    if not np.all(valid_face):
        mesh.update_faces(valid_face)
        mesh.remove_unreferenced_vertices()

    mesh.fix_normals()
    if mesh.is_watertight and mesh.volume < 0.0:
        mesh.invert()
        mesh.fix_normals()

    verts32 = np.ascontiguousarray(mesh.vertices, dtype=np.float32)
    tri_verts = np.ascontiguousarray(mesh.faces, dtype=np.uint32)

    mf_mesh = manifold3d.Mesh(vert_properties=verts32, tri_verts=tri_verts)
    mf = manifold3d.Manifold(mf_mesh)
    if mf.status() != manifold3d.Error.NoError:
        mf_mesh.merge()
        mf = manifold3d.Manifold(mf_mesh)

    # Fall back to float64 Mesh64 if float32 quantization caused near-coincident collapses.
    if mf.status() != manifold3d.Error.NoError:
        verts64 = np.ascontiguousarray(mesh.vertices, dtype=np.float64)
        mf_mesh64 = manifold3d.Mesh64(vert_properties=verts64, tri_verts=tri_verts)
        mf = manifold3d.Manifold(mf_mesh64)
        if mf.status() != manifold3d.Error.NoError:
            mf_mesh64.merge()
            mf = manifold3d.Manifold(mf_mesh64)

    if mf.status() != manifold3d.Error.NoError:
        raise ValueError(f"Failed to construct valid Manifold: status={mf.status()}")
    return mf


def to_trimesh(mf_obj: manifold3d.Manifold | manifold3d.Mesh | manifold3d.Mesh64, process: bool = False) -> trimesh.Trimesh:
    """Extract a trimesh.Trimesh cleanly from a manifold3d Manifold or Mesh/Mesh64."""
    if isinstance(mf_obj, manifold3d.Manifold):
        if mf_obj.status() != manifold3d.Error.NoError:
            raise ValueError(f"Cannot convert invalid Manifold to Trimesh: status={mf_obj.status()}")
        mm = mf_obj.to_mesh64()
    else:
        mm = mf_obj

    vp = np.asarray(mm.vert_properties, dtype=np.float64)
    tv = np.asarray(mm.tri_verts, dtype=np.int64)
    if vp.size == 0 or tv.size == 0:
        return trimesh.Trimesh(
            vertices=np.zeros((0, 3), dtype=np.float64),
            faces=np.zeros((0, 3), dtype=np.int64),
            process=process,
        )
    verts = np.ascontiguousarray(vp[:, :3], dtype=np.float64)
    faces = np.ascontiguousarray(tv, dtype=np.int64)
    return trimesh.Trimesh(vertices=verts, faces=faces, process=process)


def box_manifold(lo: Sequence[float] | np.ndarray, hi: Sequence[float] | np.ndarray) -> manifold3d.Manifold:
    """Construct an axis-aligned watertight box Manifold spanning ``[lo, hi]``."""
    lo_arr = np.asarray(lo, dtype=np.float64)
    hi_arr = np.asarray(hi, dtype=np.float64)
    if lo_arr.shape != (3,) or hi_arr.shape != (3,):
        raise ValueError(f"lo and hi must be 3D vectors, got shapes {lo_arr.shape} and {hi_arr.shape}.")
    size = hi_arr - lo_arr
    if not np.all(size > 0.0):
        raise ValueError(f"box_manifold requires hi > lo on all axes; got lo={lo_arr.tolist()}, hi={hi_arr.tolist()}.")
    return manifold3d.Manifold.cube(size.tolist(), center=False).translate(lo_arr.tolist())


def boolean_op(items: Sequence[MeshInput], op: str = "union") -> manifold3d.Manifold:
    """Run an exact manifold3d boolean operation across 2+ Manifold/Trimesh/path inputs."""
    op_key = op.strip().lower()
    if op_key not in _OP_MAP:
        raise ValueError(f"Unsupported boolean op '{op}'. Expected one of: {sorted(_OP_MAP)}.")
    if len(items) < 2:
        raise ValueError(f"boolean_op requires at least 2 items, got {len(items)}.")

    manifolds = [to_manifold(item) for item in items]
    result = manifold3d.Manifold.batch_boolean(manifolds, _OP_MAP[op_key])
    if result.status() != manifold3d.Error.NoError:
        raise ValueError(f"boolean_op('{op_key}') produced invalid Manifold: status={result.status()}")
    return result


# ---------------------------------------------------------------------------
# 2. Smooth implicit & blending math
# ---------------------------------------------------------------------------


def _all_scalars(*vals: Any) -> bool:
    return all(np.isscalar(v) for v in vals)


def _normalized_u(a: Any, b: Any, t: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    a_arr, b_arr, t_arr = np.broadcast_arrays(
        np.asarray(a, dtype=np.float64),
        np.asarray(b, dtype=np.float64),
        np.asarray(t, dtype=np.float64),
    )
    denom = b_arr - a_arr
    degenerate = np.abs(denom) < 1e-15
    safe_denom = np.where(degenerate, 1.0, denom)
    u = np.clip((t_arr - a_arr) / safe_denom, 0.0, 1.0)
    step = np.where(t_arr >= a_arr, 1.0, 0.0)
    return u, degenerate, step


def smoothstep3(a: float | np.ndarray, b: float | np.ndarray, t: float | np.ndarray) -> float | np.ndarray:
    """C1 cubic Hermite smoothstep ``3u^2 - 2u^3`` on ``[a, b]`` with safe ``a == b`` guard."""
    u, degenerate, step = _normalized_u(a, b, t)
    poly = u * u * (3.0 - 2.0 * u)
    out = np.where(degenerate, step, poly)
    return float(out) if _all_scalars(a, b, t) else out


def smoothstep5(a: float | np.ndarray, b: float | np.ndarray, t: float | np.ndarray) -> float | np.ndarray:
    """C2 quintic smoothstep ``6u^5 - 15u^4 + 10u^3`` on ``[a, b]`` with safe ``a == b`` guard."""
    u, degenerate, step = _normalized_u(a, b, t)
    poly = u * u * u * (u * (6.0 * u - 15.0) + 10.0)
    out = np.where(degenerate, step, poly)
    return float(out) if _all_scalars(a, b, t) else out


def smin(a: float | np.ndarray, b: float | np.ndarray, k: float) -> float | np.ndarray:
    """Quadratic polynomial smooth minimum (local fillet union for SDFs)."""
    a_arr = np.asarray(a, dtype=np.float64)
    b_arr = np.asarray(b, dtype=np.float64)
    k_val = float(k)
    if k_val <= 0.0:
        out = np.minimum(a_arr, b_arr)
    else:
        h = np.maximum(k_val - np.abs(a_arr - b_arr), 0.0) / k_val
        out = np.minimum(a_arr, b_arr) - 0.25 * h * h * k_val
    return float(out) if _all_scalars(a, b) else out


def smax(a: float | np.ndarray, b: float | np.ndarray, k: float) -> float | np.ndarray:
    """Quadratic polynomial smooth maximum (local fillet intersection/subtraction for SDFs)."""
    a_arr = np.asarray(a, dtype=np.float64)
    b_arr = np.asarray(b, dtype=np.float64)
    k_val = float(k)
    if k_val <= 0.0:
        out = np.maximum(a_arr, b_arr)
    else:
        h = np.maximum(k_val - np.abs(a_arr - b_arr), 0.0) / k_val
        out = np.maximum(a_arr, b_arr) + 0.25 * h * h * k_val
    return float(out) if _all_scalars(a, b) else out


def rounded_intersect(a: float | np.ndarray, b: float | np.ndarray, r: float) -> float | np.ndarray:
    """Exact circular-arc rounded intersection of two SDFs ``a`` and ``b`` with fillet radius ``r``."""
    a_arr = np.asarray(a, dtype=np.float64)
    b_arr = np.asarray(b, dtype=np.float64)
    r_val = float(r)
    if r_val <= 0.0:
        out = np.maximum(a_arr, b_arr)
    else:
        u_a = np.maximum(r_val + a_arr, 0.0)
        u_b = np.maximum(r_val + b_arr, 0.0)
        out = np.minimum(-r_val, np.maximum(a_arr, b_arr)) + np.hypot(u_a, u_b)
    return float(out) if _all_scalars(a, b) else out


def chamfer_45(a: float | np.ndarray, b: float | np.ndarray, size: float) -> float | np.ndarray:
    """45-degree chamfered intersection of two SDFs ``a`` and ``b`` with leg length ``size``."""
    a_arr = np.asarray(a, dtype=np.float64)
    b_arr = np.asarray(b, dtype=np.float64)
    s_val = float(size)
    if s_val <= 0.0:
        out = np.maximum(a_arr, b_arr)
    else:
        out = np.maximum(np.maximum(a_arr, b_arr), (a_arr + b_arr + s_val) * np.sqrt(0.5))
    return float(out) if _all_scalars(a, b) else out


def radial_keepout_mask(
    x: float | np.ndarray,
    y: float | np.ndarray,
    cx: float,
    cy: float,
    r_keepout: float,
    transition_width: float,
) -> float | np.ndarray:
    """C2 radial mask: 0 for ``r <= r_keepout``, rising smoothly via quintic blend to 1 at ``r >= r_keepout + transition_width``."""
    tw = float(transition_width)
    if tw < 0.0:
        raise ValueError(f"transition_width must be >= 0, got {transition_width}.")
    r = np.hypot(np.asarray(x, dtype=np.float64) - float(cx), np.asarray(y, dtype=np.float64) - float(cy))
    if tw == 0.0:
        out = np.where(r <= float(r_keepout), 0.0, 1.0)
        return float(out) if _all_scalars(x, y) else out
    res = smoothstep5(float(r_keepout), float(r_keepout) + tw, r)
    return float(res) if _all_scalars(x, y) else res


# ---------------------------------------------------------------------------
# 3. Localized SDF Grid & Seamless Mirrored Patch Replacement
# ---------------------------------------------------------------------------


def make_sdf_grid(
    lo: Sequence[float] | np.ndarray,
    hi: Sequence[float] | np.ndarray,
    spacing: float,
    irrational_offset: float = 0.0137,
) -> tuple[list[np.ndarray], tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Build uniform 3D SDF axes and ``indexing='ij'`` meshgrid covering ``[lo, hi]``.

    Applies a subtle ``irrational_offset`` so grid planes avoid landing exactly on integer
    CAD planes while strictly bracketing ``[lo, hi]`` with exact uniform step ``spacing``.
    """
    lo_arr = np.asarray(lo, dtype=np.float64)
    hi_arr = np.asarray(hi, dtype=np.float64)
    sp = float(spacing)
    off = float(irrational_offset)

    if lo_arr.shape != (3,) or hi_arr.shape != (3,):
        raise ValueError(f"lo and hi must have shape (3,), got {lo_arr.shape} and {hi_arr.shape}.")
    if not np.all(hi_arr > lo_arr):
        raise ValueError(f"make_sdf_grid requires hi > lo on all axes; got lo={lo_arr.tolist()}, hi={hi_arr.tolist()}.")
    if sp <= 0.0:
        raise ValueError(f"spacing must be positive, got {spacing}.")

    axes: list[np.ndarray] = []
    for d in range(3):
        # Preserve exact fractional phase `lo[d] + off (mod sp)` while guaranteeing start <= lo[d].
        start = lo_arr[d] + off
        if start > lo_arr[d]:
            start -= np.ceil((start - lo_arr[d]) / sp) * sp
        n_steps = int(np.ceil((hi_arr[d] - start) / sp)) + 1
        ax = start + np.arange(n_steps, dtype=np.float64) * sp
        if ax[-1] < hi_arr[d]:
            ax = np.append(ax, ax[-1] + sp)
        axes.append(ax)

    gx, gy, gz = np.meshgrid(axes[0], axes[1], axes[2], indexing="ij")
    return axes, (gx, gy, gz)


def eval_sdf(
    mesh_or_path: MeshInput,
    grid_axes_or_G: Sequence[np.ndarray] | np.ndarray,
    *,
    backend: str = "auto",
) -> np.ndarray:
    """Evaluate signed distance (negative inside solid, positive outside) on a grid or point array.

    With ``igl`` available, the sign comes from the fast winding number (robust on imperfect scans)
    and the magnitude from the exact ``igl.point_mesh_squared_distance`` query; otherwise falls
    back to ``-trimesh.proximity.signed_distance``.
    """
    if isinstance(mesh_or_path, manifold3d.Manifold):
        mesh = to_trimesh(mesh_or_path, process=False)
    else:
        mesh = load_trimesh(mesh_or_path, process=False, merge_vertices=True)

    target_shape: tuple[int, ...]
    if isinstance(grid_axes_or_G, np.ndarray) and grid_axes_or_G.ndim == 2 and grid_axes_or_G.shape[1] == 3:
        pts = np.ascontiguousarray(grid_axes_or_G, dtype=np.float64)
        target_shape = (len(pts),)
    else:
        seq = list(grid_axes_or_G)
        if len(seq) != 3:
            raise ValueError(
                "grid_axes_or_G must be 3 1D axes [xs, ys, zs], a 3-tuple of 3D meshgrids (X, Y, Z), "
                "or an (N, 3) query array."
            )
        arrs = [np.asarray(a, dtype=np.float64) for a in seq]
        if all(a.ndim == 1 for a in arrs):
            gx, gy, gz = np.meshgrid(arrs[0], arrs[1], arrs[2], indexing="ij")
        elif all(a.ndim == 3 for a in arrs) and arrs[0].shape == arrs[1].shape == arrs[2].shape:
            gx, gy, gz = arrs[0], arrs[1], arrs[2]
        else:
            raise ValueError(f"Unsupported grid shapes {[a.shape for a in arrs]}.")
        target_shape = gx.shape
        pts = np.ascontiguousarray(np.column_stack([gx.ravel(), gy.ravel(), gz.ravel()]), dtype=np.float64)

    backend_key = backend.strip().lower()
    if backend_key not in {"auto", "igl", "trimesh"}:
        raise ValueError(f"Unsupported backend '{backend}'. Expected 'auto', 'igl', or 'trimesh'.")

    use_igl = (backend_key == "igl") or (backend_key == "auto" and _igl is not None)
    if use_igl:
        if _igl is None:
            raise RuntimeError("libigl ('igl') backend requested but igl is not installed.")
        verts = np.ascontiguousarray(mesh.vertices, dtype=np.float64)
        faces = np.ascontiguousarray(mesh.faces, dtype=np.int64)
        # The fast-winding-number mode gives a robust inside/outside sign even on imperfect scan
        # meshes, but its distance *magnitude* is approximate (~0.1% error, e.g. 4.995 vs 5.000 mm).
        # Take the sign from FWN and the magnitude from the exact AABB closest-point query.
        fwn_d, _, _, _ = _igl.signed_distance(
            pts,
            verts,
            faces,
            sign_type=_igl.SIGNED_DISTANCE_TYPE_FAST_WINDING_NUMBER,
        )
        sq_d, _, _ = _igl.point_mesh_squared_distance(pts, verts, faces)
        sign = np.where(np.asarray(fwn_d, dtype=np.float64) < 0.0, -1.0, 1.0)
        out = sign * np.sqrt(np.maximum(np.asarray(sq_d, dtype=np.float64), 0.0))
    else:
        # trimesh.proximity.signed_distance uses positive inside / negative outside; negate for standard SDF.
        out = -np.asarray(trimesh.proximity.signed_distance(mesh, pts), dtype=np.float64)

    return out.reshape(target_shape)


def sdf_to_patch_mesh(
    sdf_volume: np.ndarray,
    axes: Sequence[np.ndarray],
    spacing: float,
) -> trimesh.Trimesh:
    """Extract a closed, outward-wound Trimesh from a 3D SDF volume via padded marching cubes."""
    vol = np.asarray(sdf_volume, dtype=np.float64)
    if vol.ndim != 3:
        raise ValueError(f"sdf_volume must be 3D, got shape {vol.shape}.")
    if len(axes) != 3:
        raise ValueError(f"axes must contain 3 1D arrays, got {len(axes)}.")
    expected_shape = (len(axes[0]), len(axes[1]), len(axes[2]))
    if vol.shape != expected_shape:
        raise ValueError(f"sdf_volume shape {vol.shape} does not match axes lengths {expected_shape}.")
    sp = float(spacing)
    if sp <= 0.0:
        raise ValueError(f"spacing must be positive, got {spacing}.")
    if float(np.nanmin(vol)) >= 0.0:
        raise ValueError("SDF volume contains no interior (min value >= 0.0); cannot extract level=0.0 mesh.")

    padded = np.pad(vol, pad_width=1, mode="constant", constant_values=1.0)
    verts, faces, _, _ = marching_cubes(padded, level=0.0, spacing=(sp, sp, sp))

    origin = np.array(
        [float(axes[0][0]) - sp, float(axes[1][0]) - sp, float(axes[2][0]) - sp],
        dtype=np.float64,
    )
    verts_world = np.asarray(verts, dtype=np.float64) + origin
    mesh = trimesh.Trimesh(vertices=verts_world, faces=np.asarray(faces, dtype=np.int64), process=False)
    mesh.merge_vertices()
    mesh.fix_normals()
    if mesh.volume < 0.0:
        mesh.invert()
        mesh.fix_normals()
    return mesh


def replace_box_with_patch(
    base_mf: MeshInput,
    patch_mesh: MeshInput,
    lo: Sequence[float] | np.ndarray,
    hi: Sequence[float] | np.ndarray,
    inset: float = 0.4,
    mirror_x: bool = False,
) -> manifold3d.Manifold:
    """Seamlessly replace a localized box region of ``base_mf`` with ``patch_mesh``.

    Clips ``patch_mesh`` to ``[lo, hi]``, subtracts the strictly inset box ``[lo + inset, hi - inset]``
    from ``base_mf`` (preventing coplanar boolean z-fighting), and unions the clipped patch back in.
    When ``mirror_x=True``, performs the identical replacement symmetrically across ``X = 0``.
    """
    lo_arr = np.asarray(lo, dtype=np.float64)
    hi_arr = np.asarray(hi, dtype=np.float64)
    ins = float(inset)
    if ins < 0.0:
        raise ValueError(f"inset must be >= 0, got {inset}.")

    cut_lo = lo_arr + ins
    cut_hi = hi_arr - ins
    if not np.all(cut_hi > cut_lo):
        raise ValueError(
            f"Inset {ins} leaves non-positive cutout box: cut_lo={cut_lo.tolist()}, cut_hi={cut_hi.tolist()}."
        )

    base = to_manifold(base_mf)
    patch = to_manifold(patch_mesh)

    clip_box = box_manifold(lo_arr, hi_arr)
    cut_box = box_manifold(cut_lo, cut_hi)
    clipped_patch = boolean_op([patch, clip_box], op="intersection")

    if not mirror_x:
        trimmed = boolean_op([base, cut_box], op="difference")
        return boolean_op([trimmed, clipped_patch], op="union")

    lo_m = np.array([-hi_arr[0], lo_arr[1], lo_arr[2]], dtype=np.float64)
    hi_m = np.array([-lo_arr[0], hi_arr[1], hi_arr[2]], dtype=np.float64)
    cut_lo_m = lo_m + ins
    cut_hi_m = hi_m - ins

    clip_box_m = box_manifold(lo_m, hi_m)
    cut_box_m = box_manifold(cut_lo_m, cut_hi_m)
    patch_m = patch.mirror([1, 0, 0])
    clipped_patch_m = boolean_op([patch_m, clip_box_m], op="intersection")

    trimmed = boolean_op([base, cut_box, cut_box_m], op="difference")
    return boolean_op([trimmed, clipped_patch, clipped_patch_m], op="union")


# ---------------------------------------------------------------------------
# 4. Parametric Polygon Slicing, Filleted Lofting, PCHIP Cutters & C2 Warping
# ---------------------------------------------------------------------------


def _extract_valid_polygons(geom: Any, min_area: float = 1e-8) -> list[Polygon]:
    out: list[Polygon] = []
    if geom is None or geom.is_empty:
        return out
    if isinstance(geom, Polygon):
        if geom.is_valid and geom.area > min_area:
            out.append(geom)
    elif isinstance(geom, (MultiPolygon, GeometryCollection)):
        for sub in geom.geoms:
            out.extend(_extract_valid_polygons(sub, min_area=min_area))
    return out


def slice_polygons(mesh_or_path: MeshInput, axis: str = "z", pos: float = 0.0) -> list[Polygon]:
    """Slice a mesh along an axis-aligned plane and return valid closed Shapely Polygons sorted largest-area-first.

    World coordinate projections:
      - ``axis="z"`` -> ``(x, y)``
      - ``axis="y"`` -> ``(x, z)``
      - ``axis="x"`` -> ``(y, z)``
    """
    ax = axis.strip().lower()
    if ax not in _AXIS_INDEX:
        raise ValueError(f"Unsupported slice axis '{axis}'. Expected 'x', 'y', or 'z'.")

    if isinstance(mesh_or_path, manifold3d.Manifold):
        mesh = to_trimesh(mesh_or_path, process=False)
    else:
        mesh = load_trimesh(mesh_or_path, process=False, merge_vertices=True)

    p = float(pos)
    if ax == "x":
        origin, normal, cols = [p, 0.0, 0.0], [1.0, 0.0, 0.0], (1, 2)
    elif ax == "y":
        origin, normal, cols = [0.0, p, 0.0], [0.0, 1.0, 0.0], (0, 2)
    else:
        origin, normal, cols = [0.0, 0.0, p], [0.0, 0.0, 1.0], (0, 1)

    sec = mesh.section(plane_origin=origin, plane_normal=normal)
    if sec is None:
        return []

    polys: list[Polygon] = []
    for loop in sec.discrete:
        pts3 = np.asarray(loop, dtype=np.float64)
        if len(pts3) < 4:
            continue
        pts2 = pts3[:, cols]
        if not np.allclose(pts2[0], pts2[-1], atol=1e-3):
            continue
        poly = Polygon(pts2)
        if not poly.is_valid:
            poly = poly.buffer(0)
        polys.extend(_extract_valid_polygons(poly))

    polys.sort(key=lambda poly_item: poly_item.area, reverse=True)
    return polys


def _ensure_ccw_ring(coords: np.ndarray) -> np.ndarray:
    x = coords[:, 0]
    y = coords[:, 1]
    signed_area = 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))
    if signed_area < 0.0:
        return coords[::-1].copy()
    return coords.copy()


def loft_buffered_polygon(
    base_poly: Polygon,
    z_offset_pairs: Sequence[tuple[float, float]],
    n_pts: int = 320,
) -> manifold3d.Manifold:
    """Build a guaranteed watertight closed lofted Manifold across ``(z_val, inward_offset)`` layers.

    Uses Shapely inward buffering, dense ``cKDTree`` normal projection with monotonic wrap clamping,
    per-layer vertex deduplication, and concave-safe ``manifold3d.triangulate`` end caps.
    """
    if not isinstance(base_poly, Polygon):
        raise TypeError(f"base_poly must be a shapely.geometry.Polygon, got {type(base_poly)}.")
    poly = base_poly if base_poly.is_valid else base_poly.buffer(0)
    if isinstance(poly, MultiPolygon):
        poly = max(poly.geoms, key=lambda g: g.area)
    if not isinstance(poly, Polygon) or poly.is_empty or poly.area <= 1e-8:
        raise ValueError("base_poly must be a valid non-empty Polygon with positive area.")

    if n_pts < 3:
        raise ValueError(f"n_pts must be >= 3, got {n_pts}.")

    pairs = [(float(z), float(off)) for z, off in z_offset_pairs]
    if len(pairs) < 2:
        raise ValueError(f"z_offset_pairs must contain at least 2 layers, got {len(pairs)}.")

    z_vals = np.array([p[0] for p in pairs], dtype=np.float64)
    dz = np.diff(z_vals)
    if np.all(dz < 0.0):
        pairs = list(reversed(pairs))
    elif not np.all(dz > 0.0):
        raise ValueError("z_offset_pairs must have strictly monotonic z values.")

    base_ring = _ensure_ccw_ring(np.asarray(poly.exterior.coords[:-1], dtype=np.float64))
    base_ls = LineString(np.vstack([base_ring, base_ring[0]]))
    s_vals = np.linspace(0.0, base_ls.length, int(n_pts), endpoint=False)
    pts0 = np.array([base_ls.interpolate(s).coords[0] for s in s_vals], dtype=np.float64)

    prev_p = np.roll(pts0, 1, axis=0)
    next_p = np.roll(pts0, -1, axis=0)
    tang = next_p - prev_p
    tang_norm = np.linalg.norm(tang, axis=1, keepdims=True)
    tang = tang / np.where(tang_norm > 1e-12, tang_norm, 1.0)
    inward_n = np.column_stack([-tang[:, 1], tang[:, 0]])

    verts_list: list[list[float]] = []
    layer_records: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
    n_dense = max(2000, int(n_pts) * 6)

    for z_val, off in pairs:
        if abs(off) <= 1e-9:
            p_xy = pts0.copy()
        else:
            bp = poly.buffer(-off, quad_segs=48, join_style="round")
            if bp.is_empty or bp.area <= 1e-8:
                raise ValueError(
                    f"Inward offset {off} collapses base polygon to zero area/radius at z={z_val}."
                )
            if isinstance(bp, MultiPolygon):
                bp = max(bp.geoms, key=lambda g: g.area)
                if bp.is_empty or bp.area <= 1e-8:
                    raise ValueError(
                        f"Inward offset {off} collapses base polygon at z={z_val}."
                    )
            b_coords = _ensure_ccw_ring(np.asarray(bp.exterior.coords[:-1], dtype=np.float64))
            b_ring = LineString(np.vstack([b_coords, b_coords[0]]))
            if b_ring.length <= 1e-8:
                raise ValueError(f"Buffered boundary collapsed to zero length at z={z_val}, offset={off}.")
            b_dense = np.array(
                [b_ring.interpolate(t).coords[0] for t in np.linspace(0.0, b_ring.length, n_dense, endpoint=False)],
                dtype=np.float64,
            )
            guess = pts0 + off * inward_n
            _, idx = cKDTree(b_dense).query(guess)

            # Enforce cyclic monotonicity so sharp concave corners never fold backwards.
            unwrapped = idx.astype(np.int64).copy()
            for k in range(1, len(unwrapped)):
                diff = (unwrapped[k] - unwrapped[k - 1]) % n_dense
                if diff > n_dense // 2:
                    unwrapped[k] = unwrapped[k - 1]
                else:
                    unwrapped[k] = min(unwrapped[0] + n_dense, unwrapped[k - 1] + diff)
            p_xy = b_dense[unwrapped % n_dense]

        # Deduplicate consecutive identical points on this layer so caps & side strips share exact edges.
        vids = np.empty(int(n_pts), dtype=np.int64)
        uniq_xy: list[np.ndarray] = []
        uniq_vid: list[int] = []
        for i in range(int(n_pts)):
            if uniq_xy and float(np.linalg.norm(p_xy[i] - uniq_xy[-1])) <= 1e-9:
                vids[i] = uniq_vid[-1]
            else:
                vid = len(verts_list)
                verts_list.append([float(p_xy[i, 0]), float(p_xy[i, 1]), z_val])
                uniq_xy.append(p_xy[i])
                uniq_vid.append(vid)
                vids[i] = vid

        if len(uniq_xy) > 1 and float(np.linalg.norm(uniq_xy[-1] - uniq_xy[0])) <= 1e-9:
            last_vid = uniq_vid.pop()
            uniq_xy.pop()
            vids[vids == last_vid] = uniq_vid[0]

        if len(uniq_xy) < 3:
            raise ValueError(
                f"Layer at z={z_val} (offset={off}) collapsed to {len(uniq_xy)} distinct vertices (< 3)."
            )

        layer_records.append(
            (vids, np.asarray(uniq_xy, dtype=np.float64), np.asarray(uniq_vid, dtype=np.int64))
        )

    faces: list[list[int]] = []
    for li in range(len(layer_records) - 1):
        v0 = layer_records[li][0]
        v1 = layer_records[li + 1][0]
        for i in range(int(n_pts)):
            j = (i + 1) % int(n_pts)
            a, b, c, d = int(v0[i]), int(v0[j]), int(v1[j]), int(v1[i])
            if a != b and b != c and c != a:
                faces.append([a, b, c])
            if a != c and c != d and d != a:
                faces.append([a, c, d])

    def _add_cap(record: tuple[np.ndarray, np.ndarray, np.ndarray], flip: bool) -> None:
        _, uxy, uvid = record
        tris = manifold3d.triangulate([uxy], allow_convex=False)
        for ta, tb, tc in tris:
            va, vb, vc = int(uvid[ta]), int(uvid[tb]), int(uvid[tc])
            if va != vb and vb != vc and vc != va:
                faces.append([va, vc, vb] if flip else [va, vb, vc])

    _add_cap(layer_records[0], flip=True)
    _add_cap(layer_records[-1], flip=False)

    tm = trimesh.Trimesh(
        vertices=np.asarray(verts_list, dtype=np.float64),
        faces=np.asarray(faces, dtype=np.int64),
        process=False,
    )
    tm.remove_unreferenced_vertices()
    tm.fix_normals()
    return to_manifold(tm, weld=True)


def extrude_pchip_cutter(
    ctrl_u: Sequence[float] | np.ndarray,
    ctrl_w: Sequence[float] | np.ndarray,
    w_floor: float,
    span_min: float,
    span_max: float,
    plane: str = "xz",
    extrude_axis: str = "y",
    n_samples: int = 200,
) -> manifold3d.Manifold:
    """Build an extruded watertight cutter Manifold from a ``PchipInterpolator(ctrl_u, ctrl_w)`` profile.

    Guarantees consistent outward face winding and positive volume for any valid
    ``(plane, extrude_axis)`` axis permutation and for ``w_floor`` either below or above the profile.
    """
    plane_key = plane.strip().lower()
    ext_key = extrude_axis.strip().lower()
    if len(plane_key) != 2 or plane_key[0] == plane_key[1]:
        raise ValueError(f"plane must be two distinct axes (e.g. 'xz', 'xy', 'yz'), got '{plane}'.")
    if set(plane_key) | {ext_key} != {"x", "y", "z"}:
        raise ValueError(
            f"plane='{plane}' and extrude_axis='{extrude_axis}' must span all three axes x, y, z."
        )

    s_min, s_max = float(span_min), float(span_max)
    if s_max <= s_min:
        raise ValueError(f"span_max ({s_max}) must be strictly greater than span_min ({s_min}).")

    u_arr = np.asarray(ctrl_u, dtype=np.float64)
    w_arr = np.asarray(ctrl_w, dtype=np.float64)
    if u_arr.ndim != 1 or w_arr.ndim != 1 or len(u_arr) != len(w_arr) or len(u_arr) < 2:
        raise ValueError("ctrl_u and ctrl_w must be 1D sequences of equal length >= 2.")
    if not np.all(np.diff(u_arr) > 0.0):
        order = np.argsort(u_arr)
        u_arr = u_arr[order]
        w_arr = w_arr[order]
        if not np.all(np.diff(u_arr) > 0.0):
            raise ValueError("ctrl_u must contain strictly distinct values.")

    interp = PchipInterpolator(u_arr, w_arr)
    us = np.linspace(float(u_arr[0]), float(u_arr[-1]), max(int(n_samples), len(u_arr)))
    ws = np.asarray(interp(us), dtype=np.float64)

    wf = float(w_floor)
    if not (wf < float(ws.min()) - 1e-9 or wf > float(ws.max()) + 1e-9):
        raise ValueError(
            f"w_floor ({wf}) must lie strictly below min(w) ({ws.min():.6g}) or above max(w) ({ws.max():.6g})."
        )

    poly_coords = np.vstack([np.column_stack([us, ws]), [[us[-1], wf], [us[0], wf]]])
    poly_2d = Polygon(poly_coords)
    if not poly_2d.is_valid:
        poly_2d = poly_2d.buffer(0)
    if not isinstance(poly_2d, Polygon) or poly_2d.is_empty or poly_2d.area <= 1e-8:
        raise ValueError("Constructed PCHIP 2D cutter profile is invalid or empty.")

    ext = trimesh.creation.extrude_polygon(poly_2d, height=s_max - s_min)
    v_ext = np.asarray(ext.vertices, dtype=np.float64)

    u_idx = _AXIS_INDEX[plane_key[0]]
    w_idx = _AXIS_INDEX[plane_key[1]]
    e_idx = _AXIS_INDEX[ext_key]

    verts = np.empty((len(v_ext), 3), dtype=np.float64)
    verts[:, u_idx] = v_ext[:, 0]
    verts[:, w_idx] = v_ext[:, 1]
    verts[:, e_idx] = s_min + v_ext[:, 2]

    # Compute permutation handedness so outward normals match the right-handed world frame.
    perm = np.zeros((3, 3), dtype=np.float64)
    perm[u_idx, 0] = 1.0
    perm[w_idx, 1] = 1.0
    perm[e_idx, 2] = 1.0
    faces = np.asarray(ext.faces, dtype=np.int64)
    if np.linalg.det(perm) < 0.0:
        faces = faces[:, ::-1].copy()

    tm = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
    tm.merge_vertices()
    tm.fix_normals()
    if tm.volume < 0.0:
        tm.invert()
        tm.fix_normals()
    return to_manifold(tm, weld=True)


def warp_mesh_smooth(
    mesh_or_mf: MeshInput,
    warp_fn: Callable[[np.ndarray], np.ndarray | None],
    max_edge_mm: float = 2.4,
) -> trimesh.Trimesh:
    """Refine a manifold mesh to ``max_edge_mm`` and apply a vectorized C2 vertex warp cleanly.

    Accepts ``warp_fn(pts)`` functions that either return a new ``(N, 3)`` array or mutate
    ``pts`` in place and return ``None``. Returns a watertight ``trimesh.Trimesh``.
    """
    mf = to_manifold(mesh_or_mf)
    if max_edge_mm is not None and float(max_edge_mm) > 0.0:
        mf = mf.refine_to_length(float(max_edge_mm))
        if mf.status() != manifold3d.Error.NoError:
            raise ValueError(f"refine_to_length({max_edge_mm}) failed: status={mf.status()}")

    def _batch_adapter(pts: np.ndarray) -> np.ndarray:
        arr = np.array(pts, dtype=np.float64, copy=True)
        res = warp_fn(arr)
        out = arr if res is None else np.asarray(res, dtype=np.float64)
        if out.shape != pts.shape:
            raise ValueError(f"warp_fn returned shape {out.shape}, expected {pts.shape}.")
        return np.ascontiguousarray(out, dtype=np.float64)

    warped = mf.warp_batch(_batch_adapter)
    if warped.status() != manifold3d.Error.NoError:
        raise ValueError(f"warp_batch failed: status={warped.status()}")

    tm = to_trimesh(warped, process=False)
    tm.merge_vertices()
    tm.fix_normals()
    if not tm.is_watertight:
        raise ValueError("Warped mesh lost watertightness (likely self-intersection or inversion in warp_fn).")
    return tm


def mirror_mesh_clean(
    mesh_or_path: MeshInput,
    axis: str = "z",
    plane_coord: float = 0.0,
) -> trimesh.Trimesh:
    """Mirror a mesh across ``axis == plane_coord`` with inverted winding, fixed normals, and watertight assertion."""
    ax = axis.strip().lower()
    if ax not in _AXIS_INDEX:
        raise ValueError(f"Unsupported mirror axis '{axis}'. Expected 'x', 'y', or 'z'.")
    axis_idx = _AXIS_INDEX[ax]

    if isinstance(mesh_or_path, manifold3d.Manifold):
        src = to_trimesh(mesh_or_path, process=False)
    else:
        src = load_trimesh(mesh_or_path, process=False, merge_vertices=True)

    verts = np.array(src.vertices, dtype=np.float64, copy=True)
    verts[:, axis_idx] = 2.0 * float(plane_coord) - verts[:, axis_idx]

    mirrored = trimesh.Trimesh(vertices=verts, faces=np.array(src.faces, dtype=np.int64, copy=True), process=False)
    mirrored.invert()
    mirrored.fix_normals()
    mirrored.merge_vertices()

    if not mirrored.is_watertight:
        raise ValueError("mirror_mesh_clean produced a non-watertight mesh.")
    if mirrored.volume <= 0.0:
        raise ValueError(f"mirror_mesh_clean produced non-positive volume: {mirrored.volume}.")
    return mirrored
