# SPDX-License-Identifier: AGPL-3.0-or-later
"""3D visual renderer, inspection contact sheets, and VLM judge packet builder.

Provides:
1. Pure-Python raycast studio & inspection renderer (`render_raycast_tile`, `render_product_studio`)
   using `mesh.ray` with crease-aware smooth shading (`trimesh.graph.smooth_shade`),
   key/fill/rim + Fresnel lighting, and optional soft floor contact shadows.
2. Headless Blender Workbench MatCap + Cavity + EdgeSplit renderer (`render_blender_views`)
   preserving raw CAD Z-up coordinates (`forward_axis='Y', up_axis='Z'`) with clean
   automatic fallback to the pure-Python raycaster when Blender is missing or fails.
3. Labeled contact sheet & overlay generators (`render_inspection_sheet`,
   `render_comparison_sheet`, `render_closeup_sheet`).
4. Structured VLM judge packet builder (`build_visual_judge_packet`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
import json
import math
import os
import shutil
import subprocess
import tempfile

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import gaussian_filter
import trimesh

from meshkit.io_utils import load_trimesh, raycast_first_hit, to_json_safe
from meshkit.sheet_camera import write_sidecar


DEFAULT_BLENDER_BIN = "/opt/homebrew/bin/blender"
DEFAULT_STUDIO_COLOR = (0.23, 0.235, 0.245)
DEFAULT_MODEL_COLOR = (0.28, 0.58, 0.88)
DEFAULT_REF_COLOR = (0.35, 0.78, 0.48)
DEFAULT_BG_TOP = (0.955, 0.96, 0.97)
DEFAULT_BG_BOTTOM = (0.875, 0.885, 0.90)

STANDARD7_VIEWS: tuple[str, ...] = (
    "front",
    "back",
    "top",
    "bottom",
    "right",
    "iso_outer",
    "iso_inner",
)

_CANONICAL_VIEW_DIRS: dict[str, tuple[float, float, float]] = {
    "front": (0.0, -1.0, 0.0),
    "back": (0.0, 1.0, 0.0),
    "rear": (0.0, 1.0, 0.0),
    "top": (0.0, 0.0, 1.0),
    "bottom": (0.0, 0.0, -1.0),
    "right": (1.0, 0.0, 0.0),
    "side": (1.0, 0.0, 0.0),
    "left": (-1.0, 0.0, 0.0),
    "iso_outer": (1.0, -1.0, 0.85),
    "iso_inner": (-1.0, 1.0, -0.75),
    "hero": (0.72, -0.82, 0.48),
}
CORNER_VIEWS: tuple[str, ...] = tuple(f"corner_{x}x_{y}y_{z}z" for z in "+-" for y in "-+" for x in "+-")
_CANONICAL_VIEW_DIRS.update({n: tuple(v * (1.0 if n[7 + 3 * i] == "+" else -1.0) for i, v in enumerate((1.0, 1.0, 0.85))) for n in CORNER_VIEWS})  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Camera, shading, and geometry helpers
# ---------------------------------------------------------------------------


def _normalize(v: np.ndarray, fallback: tuple[float, float, float] = (0.0, 1.0, 0.0)) -> np.ndarray:
    arr = np.asarray(v, dtype=np.float64)
    n = float(np.linalg.norm(arr))
    if n < 1e-12:
        return np.asarray(fallback, dtype=np.float64)
    return arr / n


def _camera_basis(
    eye: Sequence[float],
    target: Sequence[float],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Compute right-handed camera basis `(forward, right, up, distance)`.

    Robustly handles Z-aligned view directions (e.g. straight top/bottom views)
    by switching world up to `[0, 1, 0]` whenever `abs(dot(forward, [0, 0, 1])) > 0.99`.
    """
    eye_v = np.asarray(eye, dtype=np.float64)
    tgt_v = np.asarray(target, dtype=np.float64)
    diff = tgt_v - eye_v
    dist = float(np.linalg.norm(diff))
    forward = _normalize(diff, fallback=(0.0, 1.0, 0.0))

    z_axis = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if abs(float(np.dot(forward, z_axis))) > 0.99:
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    else:
        world_up = z_axis

    right = _normalize(np.cross(forward, world_up), fallback=(1.0, 0.0, 0.0))
    up = _normalize(np.cross(right, forward), fallback=(0.0, 0.0, 1.0))
    return forward, right, up, dist


def _prepare_shaded_mesh(
    mesh_or_path: trimesh.Trimesh | str | Path,
    crease_deg: float | None = 32.0,
) -> tuple[trimesh.Trimesh, bool]:
    """Prepare mesh with optional crease-aware vertex splitting for smooth shading."""
    mesh = load_trimesh(mesh_or_path, process=False, merge_vertices=True)
    if len(mesh.faces) == 0:
        return mesh, False
    if crease_deg is not None and float(crease_deg) > 0.0 and len(mesh.faces) >= 2:
        try:
            shaded = trimesh.graph.smooth_shade(mesh, angle=np.radians(float(crease_deg)))
            if isinstance(shaded, trimesh.Trimesh) and len(shaded.faces) > 0:
                return shaded, True
        except Exception:
            pass
        return mesh, True
    return mesh, False


def _aabb_ray_filter(
    origins: np.ndarray,
    dirs: np.ndarray,
    bounds_min: np.ndarray,
    bounds_max: np.ndarray,
    pad: float = 1e-4,
) -> np.ndarray:
    """Vectorized slab-test AABB filter returning boolean mask of rays hitting the box."""
    bmin = np.asarray(bounds_min, dtype=np.float64) - pad
    bmax = np.asarray(bounds_max, dtype=np.float64) + pad

    with np.errstate(divide="ignore", invalid="ignore"):
        inv_d = np.where(np.abs(dirs) > 1e-12, 1.0 / dirs, np.inf)
        t1 = (bmin - origins) * inv_d
        t2 = (bmax - origins) * inv_d

        # Handle rays parallel to an axis (dirs == 0)
        parallel = np.abs(dirs) <= 1e-12
        outside_parallel = parallel & ((origins < bmin) | (origins > bmax))

        tmin_axes = np.where(parallel, -np.inf, np.minimum(t1, t2))
        tmax_axes = np.where(parallel, np.inf, np.maximum(t1, t2))

    tmin = np.max(tmin_axes, axis=1)
    tmax = np.min(tmax_axes, axis=1)
    hit = (tmax >= np.maximum(tmin, 0.0)) & (~np.any(outside_parallel, axis=1))
    return hit


def _build_camera_rays(
    eye: Sequence[float],
    target: Sequence[float],
    width: int,
    height: int,
    fov_deg: float = 35.0,
    ortho_scale: float | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Generate `(origins, dirs, forward, right, up)` for every pixel center."""
    eye_v = np.asarray(eye, dtype=np.float64)
    forward, right, up, _ = _camera_basis(eye, target)

    xs = (np.arange(width, dtype=np.float64) + 0.5) / float(width) - 0.5
    ys = 0.5 - (np.arange(height, dtype=np.float64) + 0.5) / float(height)
    gx, gy = np.meshgrid(xs, ys)
    u = gx.ravel()
    v = gy.ravel()
    aspect = float(width) / float(max(height, 1))

    if ortho_scale is not None:
        scale = float(ortho_scale)
        if width >= height:
            scale_x = scale
            scale_y = scale / aspect
        else:
            scale_x = scale * aspect
            scale_y = scale
        origins = eye_v[None, :] + (u * scale_x)[:, None] * right[None, :] + (v * scale_y)[:, None] * up[None, :]
        dirs = np.broadcast_to(forward[None, :], origins.shape).copy()
    else:
        half_h = math.tan(math.radians(float(fov_deg)) * 0.5)
        half_w = half_h * aspect
        dirs = (
            forward[None, :]
            + (u * 2.0 * half_w)[:, None] * right[None, :]
            + (v * 2.0 * half_h)[:, None] * up[None, :]
        )
        norms = np.linalg.norm(dirs, axis=1, keepdims=True)
        dirs = dirs / np.maximum(norms, 1e-12)
        origins = np.broadcast_to(eye_v[None, :], dirs.shape).copy()

    return origins, dirs, forward, right, up


def _compute_hit_normals(
    mesh: trimesh.Trimesh,
    locs: np.ndarray,
    idx_tri: np.ndarray,
    ray_dirs: np.ndarray,
    use_smooth: bool,
) -> np.ndarray:
    """Compute per-hit unit surface normals (barycentric smooth or flat), oriented toward camera."""
    face_norms = mesh.face_normals[idx_tri]
    if use_smooth and len(mesh.vertex_normals) == len(mesh.vertices):
        faces_hit = mesh.faces[idx_tri]
        tris = mesh.vertices[faces_hit]
        bary = trimesh.triangles.points_to_barycentric(tris, locs)
        vnorms = mesh.vertex_normals[faces_hit]
        normals = np.einsum("ij,ijk->ik", bary, vnorms)
        nlen = np.linalg.norm(normals, axis=1, keepdims=True)
        bad = (nlen[:, 0] < 1e-10) | (~np.isfinite(nlen[:, 0]))
        normals = np.where(bad[:, None], face_norms, normals / np.maximum(nlen, 1e-10))
    else:
        normals = face_norms.copy()

    # Double-sided orientation so open scan shells still shade cleanly from inside
    facing = np.einsum("ij,ij->i", normals, ray_dirs)
    normals = np.where((facing > 0.0)[:, None], -normals, normals)
    return normals


def _shade_hits(
    normals: np.ndarray,
    ray_dirs: np.ndarray,
    right: np.ndarray,
    up: np.ndarray,
    forward: np.ndarray,
    base_color: Sequence[float],
) -> np.ndarray:
    """Studio key + fill + rim + specular + Fresnel rim shading."""
    col = np.asarray(base_color, dtype=np.float64).reshape(1, 3)

    # Camera-relative three-point studio rig
    key_dir = _normalize(0.48 * right + 0.64 * up - 0.60 * forward)
    fill_dir = _normalize(-0.72 * right + 0.22 * up - 0.66 * forward)
    rim_dir = _normalize(-0.32 * right + 0.72 * up + 0.62 * forward)

    view_dir = -ray_dirs  # pointing from surface toward camera

    ndotl_key = np.maximum(normals @ key_dir, 0.0)
    ndotl_fill = np.maximum(normals @ fill_dir, 0.0)
    ndotl_rim = np.maximum(normals @ rim_dir, 0.0)

    hemi = 0.5 + 0.5 * np.clip(normals @ up, -1.0, 1.0)
    ambient = 0.22 + 0.14 * hemi

    key_tint = np.array([1.00, 0.985, 0.96], dtype=np.float64)
    fill_tint = np.array([0.88, 0.93, 1.00], dtype=np.float64)
    rim_tint = np.array([0.96, 0.98, 1.00], dtype=np.float64)

    diffuse = (
        ambient[:, None]
        + (ndotl_key * 0.82)[:, None] * key_tint[None, :]
        + (ndotl_fill * 0.30)[:, None] * fill_tint[None, :]
        + (ndotl_rim * 0.24)[:, None] * rim_tint[None, :]
    )

    # Blinn-Phong specular on key light
    half_vec = key_dir[None, :] + view_dir
    half_vec = half_vec / np.maximum(np.linalg.norm(half_vec, axis=1, keepdims=True), 1e-12)
    ndoth = np.maximum(np.einsum("ij,ij->i", normals, half_vec), 0.0)
    spec = (np.power(ndoth, 38.0) * 0.24)[:, None] * key_tint[None, :]

    # Fresnel rim highlight for dark industrial materials and edge clarity
    ndotv = np.clip(np.einsum("ij,ij->i", normals, view_dir), 0.0, 1.0)
    fresnel = np.power(1.0 - ndotv, 3.0) * (0.14 + 0.22 * ndotl_rim)
    rim_glow = fresnel[:, None] * rim_tint[None, :]

    rgb = col * diffuse + spec + rim_glow
    return np.clip(rgb, 0.0, 1.0)


def _make_studio_background(
    width: int,
    height: int,
    bg_top: Sequence[float] = DEFAULT_BG_TOP,
    bg_bottom: Sequence[float] = DEFAULT_BG_BOTTOM,
) -> np.ndarray:
    """Create a smooth vertical studio gradient background `(H, W, 3)` in `[0, 1]`."""
    t = np.linspace(0.0, 1.0, height, dtype=np.float64)[:, None, None]
    top = np.asarray(bg_top, dtype=np.float64).reshape(1, 1, 3)
    bot = np.asarray(bg_bottom, dtype=np.float64).reshape(1, 1, 3)
    grad = top * (1.0 - t) + bot * t
    return np.broadcast_to(grad, (height, width, 3)).copy()


def _render_raycast_scene(
    mesh_entries: Sequence[tuple[trimesh.Trimesh, Sequence[float], bool]],
    eye: Sequence[float],
    target: Sequence[float],
    fov_deg: float = 35.0,
    width: int = 800,
    height: int = 600,
    ss: int = 2,
    floor_z: float | None = None,
    ortho_scale: float | None = None,
    bg_top: Sequence[float] = DEFAULT_BG_TOP,
    bg_bottom: Sequence[float] = DEFAULT_BG_BOTTOM,
) -> np.ndarray:
    """Core raycast renderer supporting one or multiple meshes with z-buffer resolution."""
    ss = max(1, int(ss))
    rw = int(width) * ss
    rh = int(height) * ss

    origins, dirs, forward, right, up = _build_camera_rays(
        eye=eye,
        target=target,
        width=rw,
        height=rh,
        fov_deg=fov_deg,
        ortho_scale=ortho_scale,
    )

    n_rays = rw * rh
    img = _make_studio_background(rw, rh, bg_top=bg_top, bg_bottom=bg_bottom).reshape(n_rays, 3)
    best_t = np.full(n_rays, np.inf, dtype=np.float64)

    # Combined scene bounds for floor shadow sizing
    valid_bounds = [m.bounds for m, _, _ in mesh_entries if len(m.faces) > 0]
    if valid_bounds:
        scene_bmin = np.min([b[0] for b in valid_bounds], axis=0)
        scene_bmax = np.max([b[1] for b in valid_bounds], axis=0)
        scene_extents = np.maximum(scene_bmax - scene_bmin, 1e-3)
        scene_center = 0.5 * (scene_bmin + scene_bmax)
    else:
        scene_bmin = np.zeros(3)
        scene_bmax = np.ones(3)
        scene_extents = np.ones(3)
        scene_center = np.zeros(3)

    # Optional studio floor plane + soft contact shadow
    if floor_z is not None and valid_bounds:
        fz = float(floor_z)
        dz = dirs[:, 2]
        valid_dir = np.abs(dz) > 1e-7
        t_floor = np.full(n_rays, -1.0, dtype=np.float64)
        t_floor[valid_dir] = (fz - origins[valid_dir, 2]) / dz[valid_dir]
        floor_mask = t_floor > 0.0

        if np.any(floor_mask):
            f_idx = np.nonzero(floor_mask)[0]
            f_pts = origins[f_idx] + t_floor[f_idx, None] * dirs[f_idx]
            span = max(float(np.linalg.norm(scene_extents)), 1.0)
            radial = np.hypot(f_pts[:, 0] - scene_center[0], f_pts[:, 1] - scene_center[1])
            fade = np.exp(-np.square(radial / (2.6 * span)))

            # Subtle warm-neutral studio sweep floor color blended into background
            floor_base = np.array([0.925, 0.93, 0.94], dtype=np.float64)
            img[f_idx] = img[f_idx] * (1.0 - 0.65 * fade[:, None]) + floor_base[None, :] * (0.65 * fade[:, None])

            # Soft contact shadow: cast shadow rays from floor points toward an elevated key light
            key_world = _normalize(0.45 * right + 0.55 * up - 0.40 * forward)
            if key_world[2] < 0.35:
                key_world = _normalize(np.array([key_world[0], key_world[1], 0.72]))

            shadow_mask_flat = np.zeros(n_rays, dtype=np.float64)
            shadow_origins = f_pts + np.array([0.0, 0.0, 1e-3])
            shadow_dirs = np.broadcast_to(key_world[None, :], shadow_origins.shape)

            for m, _, _ in mesh_entries:
                if len(m.faces) == 0:
                    continue
                cand = _aabb_ray_filter(shadow_origins, shadow_dirs, m.bounds[0], m.bounds[1])
                if np.any(cand):
                    cand_local = np.nonzero(cand)[0]
                    hit_rays, _, _ = raycast_first_hit(m, shadow_origins[cand_local], shadow_dirs[cand_local])
                    if hit_rays.size:
                        shadow_mask_flat[f_idx[cand_local[hit_rays]]] = 1.0

            # Proximity ambient-occlusion halo right beneath the footprint
            dx_box = np.maximum(0.0, np.maximum(scene_bmin[0] - f_pts[:, 0], f_pts[:, 0] - scene_bmax[0]))
            dy_box = np.maximum(0.0, np.maximum(scene_bmin[1] - f_pts[:, 1], f_pts[:, 1] - scene_bmax[1]))
            d_foot = np.hypot(dx_box, dy_box)
            contact_gap = max(0.0, float(scene_bmin[2]) - fz)
            prox_ao = np.exp(-d_foot / max(0.18 * span, 1.0)) * math.exp(-contact_gap / max(0.35 * span, 1.0))
            prox_flat = np.zeros(n_rays, dtype=np.float64)
            prox_flat[f_idx] = prox_ao * 0.24

            shadow_2d = shadow_mask_flat.reshape(rh, rw)
            sigma = max(1.5, 2.2 * ss)
            soft_shadow = gaussian_filter(shadow_2d, sigma=sigma).ravel()
            darken = np.clip(soft_shadow * 0.34 + prox_flat, 0.0, 0.45) * 0.95
            img[f_idx] = img[f_idx] * (1.0 - darken[f_idx, None])

    # Raycast each mesh with AABB pre-filtering and z-buffer update
    for mesh, color, use_smooth in mesh_entries:
        if len(mesh.faces) == 0:
            continue
        aabb_mask = _aabb_ray_filter(origins, dirs, mesh.bounds[0], mesh.bounds[1])
        sub_idx = np.nonzero(aabb_mask)[0]
        if sub_idx.size == 0:
            continue

        idx_local, idx_tri, locs = raycast_first_hit(mesh, origins[sub_idx], dirs[sub_idx])
        if len(idx_local) == 0:
            continue

        global_ray_idx = sub_idx[idx_local]
        hit_t = np.einsum("ij,ij->i", locs - origins[global_ray_idx], dirs[global_ray_idx])
        closer = (hit_t > 0.0) & (hit_t < best_t[global_ray_idx])
        if not np.any(closer):
            continue

        c_rays = global_ray_idx[closer]
        c_tris = idx_tri[closer]
        c_locs = locs[closer]
        c_t = hit_t[closer]

        normals = _compute_hit_normals(mesh, c_locs, c_tris, dirs[c_rays], use_smooth=use_smooth)
        shaded_rgb = _shade_hits(normals, dirs[c_rays], right, up, forward, base_color=color)

        best_t[c_rays] = c_t
        img[c_rays] = shaded_rgb

    img_2d = img.reshape(rh, rw, 3)
    if ss > 1:
        img_2d = img_2d.reshape(height, ss, width, ss, 3).mean(axis=(1, 3))

    return np.clip(np.rint(img_2d * 255.0), 0, 255).astype(np.uint8)


# ---------------------------------------------------------------------------
# 1. Pure-Python Raycast Studio & Inspection Renderer
# ---------------------------------------------------------------------------


def render_raycast_tile(
    mesh: trimesh.Trimesh | str | Path,
    eye: Sequence[float],
    target: Sequence[float],
    fov_deg: float = 35.0,
    width: int = 800,
    height: int = 600,
    ss: int = 2,
    color: Sequence[float] = DEFAULT_STUDIO_COLOR,
    crease_deg: float | None = 32.0,
    floor_z: float | None = None,
    ortho_scale: float | None = None,
) -> np.ndarray:
    """Render a single mesh view using pure-Python `mesh.ray` with studio lighting.

    Returns a `(height, width, 3)` `uint8` RGB numpy array.
    """
    shaded, use_smooth = _prepare_shaded_mesh(mesh, crease_deg=crease_deg)
    return _render_raycast_scene(
        mesh_entries=[(shaded, color, use_smooth)],
        eye=eye,
        target=target,
        fov_deg=fov_deg,
        width=width,
        height=height,
        ss=ss,
        floor_z=floor_z,
        ortho_scale=ortho_scale,
    )


def render_product_studio(
    mesh_path: str | Path | trimesh.Trimesh,
    out_prefix: str | Path,
    color: Sequence[float] = DEFAULT_STUDIO_COLOR,
    crease_deg: float = 32.0,
) -> dict[str, Any]:
    """Auto-frame and render a hero studio shot plus a 2x2 studio views contact sheet.

    Writes `<out_prefix>_hero.png` and `<out_prefix>_views.png` with a studio floor
    plane at `bounds[0][2]` and soft contact shadows.
    """
    raw_mesh = load_trimesh(mesh_path, process=False, merge_vertices=True)
    shaded, use_smooth = _prepare_shaded_mesh(raw_mesh, crease_deg=crease_deg)

    bounds = raw_mesh.bounds
    center = 0.5 * (bounds[0] + bounds[1])
    extents = np.maximum(raw_mesh.extents, 1e-3)
    radius = max(0.5 * float(np.linalg.norm(extents)), 1.0)
    floor_z = float(bounds[0][2])

    fov_deg = 34.0
    dist = radius / math.sin(math.radians(fov_deg * 0.5)) * 1.18

    prefix_str = str(out_prefix)
    hero_path = Path(f"{prefix_str}_hero.png")
    views_path = Path(f"{prefix_str}_views.png")
    hero_path.parent.mkdir(parents=True, exist_ok=True)

    # Hero 3/4 view
    hero_dir = _normalize(_CANONICAL_VIEW_DIRS["hero"])
    hero_eye = center + hero_dir * dist
    hero_arr = _render_raycast_scene(
        mesh_entries=[(shaded, color, use_smooth)],
        eye=hero_eye,
        target=center,
        fov_deg=fov_deg,
        width=800,
        height=600,
        ss=2,
        floor_z=floor_z,
    )
    hero_img = Image.fromarray(hero_arr, mode="RGB")
    hero_img.save(hero_path)

    # 4 studio views (front, side, rear, top)
    view_specs = [
        ("front", _normalize((0.0, -1.0, 0.12))),
        ("side", _normalize((1.0, 0.0, 0.12))),
        ("rear", _normalize((0.0, 1.0, 0.12))),
        ("top", _normalize((0.0, 0.0, 1.0))),
    ]
    tiles: list[tuple[str, Image.Image]] = []
    for vname, vdir in view_specs:
        eye = center + vdir * (dist * 1.04)
        arr = _render_raycast_scene(
            mesh_entries=[(shaded, color, use_smooth)],
            eye=eye,
            target=center,
            fov_deg=fov_deg,
            width=480,
            height=360,
            ss=2,
            floor_z=floor_z,
        )
        tiles.append((vname.upper(), Image.fromarray(arr, mode="RGB")))

    part_title = Path(mesh_path).name if not isinstance(mesh_path, trimesh.Trimesh) else "mesh"
    subtitle = (
        f"Studio 4-View | {extents[0]:.1f} x {extents[1]:.1f} x {extents[2]:.1f} mm | "
        f"floor Z={floor_z:.2f} | crease={crease_deg:.0f} deg"
    )
    sheet, boxes = _compose_labeled_grid(
        tiles=tiles,
        cols=2,
        title=f"{part_title} — Studio Views",
        subtitle=subtitle,
    )
    sheet.save(views_path)
    hero_view = {"name": "hero", "eye": hero_eye.tolist(), "target": center.tolist(), "fov_deg": fov_deg}
    cameras = [{"name": n, "eye": (center + d * (dist * 1.04)).tolist(), "target": center.tolist(), "fov_deg": fov_deg} for n, d in view_specs]
    write_sidecar(hero_path, hero_img.size, {"part": mesh_path}, _panels([hero_view], [[0, 0, hero_img.width, hero_img.height]], ["part"]))
    write_sidecar(views_path, sheet.size, {"part": mesh_path}, _panels(cameras, boxes, ["part"]))

    return to_json_safe(
        {
            "hero_path": str(hero_path),
            "hero_size": [hero_img.width, hero_img.height],
            "hero_bytes": os.path.getsize(hero_path),
            "views_path": str(views_path),
            "views_size": [sheet.width, sheet.height],
            "views_bytes": os.path.getsize(views_path),
            "views": [v for v, _ in view_specs],
            "floor_z": floor_z,
            "bounds_min": bounds[0].tolist(),
            "bounds_max": bounds[1].tolist(),
            "extents": extents.tolist(),
            "centroid": np.asarray(raw_mesh.centroid, dtype=float).tolist(),
            "backend_used": "raycast",
        }
    )


# ---------------------------------------------------------------------------
# 2. Headless Blender Workbench MatCap + Cavity + EdgeSplit Renderer
# ---------------------------------------------------------------------------


def _resolve_blender_bin(blender_bin: str | Path | None) -> str | None:
    if not blender_bin:
        return None
    p = Path(blender_bin)
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    found = shutil.which(str(blender_bin))
    return found


def _normalize_mesh_specs(mesh_specs: Sequence[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for idx, spec in enumerate(mesh_specs):
        if isinstance(spec, Mapping):
            name = str(spec.get("name") or f"mesh_{idx}")
            source = spec.get("mesh") if spec.get("mesh") is not None else spec.get("path")
            if source is None:
                raise ValueError(f"mesh_spec '{name}' must provide 'path' or 'mesh'")
            color = tuple(float(c) for c in spec.get("color", DEFAULT_MODEL_COLOR)[:3])
            offset = tuple(float(v) for v in spec.get("offset", spec.get("location", (0.0, 0.0, 0.0)))[:3])
            smooth = bool(spec.get("smooth", True))
        elif isinstance(spec, (tuple, list)) and len(spec) >= 2:
            name = str(spec[0])
            source = spec[1]
            color = tuple(float(c) for c in (spec[2] if len(spec) >= 3 else DEFAULT_MODEL_COLOR)[:3])
            offset = tuple(float(v) for v in (spec[3] if len(spec) >= 4 else (0.0, 0.0, 0.0))[:3])
            smooth = True
        else:
            raise TypeError(f"Unsupported mesh_spec entry at index {idx}: {type(spec)}")
        normalized.append(
            {
                "name": name,
                "source": source,
                "color": color,
                "offset": offset,
                "smooth": smooth,
            }
        )
    return normalized


def _normalize_views(views: Sequence[Any], out_dir: Path, all_mesh_names: list[str]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for idx, v in enumerate(views):
        if isinstance(v, Mapping):
            name = str(v.get("name") or f"view_{idx}")
            eye = v.get("eye", v.get("loc", v.get("location")))
            target = v.get("target", v.get("tgt", (0.0, 0.0, 0.0)))
            ortho_scale = v.get("ortho_scale", v.get("scale"))
            visible = v.get("visible")
            out_path = Path(v["out_path"]) if v.get("out_path") else out_dir / f"{name}.png"
        elif isinstance(v, (tuple, list)) and len(v) >= 4:
            name = str(v[0])
            eye = v[1]
            target = v[2]
            ortho_scale = float(v[3])
            visible = v[4] if len(v) >= 5 else None
            out_path = out_dir / f"{name}.png"
        else:
            raise TypeError(f"Unsupported view entry at index {idx}: {type(v)}")

        if eye is None:
            raise ValueError(f"View '{name}' is missing 'eye'/'loc'")

        vis_list = list(all_mesh_names) if visible is None else [str(n) for n in visible]
        normalized.append(
            {
                "name": name,
                "eye": [float(c) for c in eye],
                "target": [float(c) for c in target],
                "ortho_scale": float(ortho_scale) if ortho_scale is not None else None,
                "visible": vis_list,
                "out_path": str(out_path),
            }
        )
    return normalized


_BLENDER_RENDER_SCRIPT = r'''
import json
import math
import os
import sys
import bpy
from mathutils import Matrix, Vector

cfg_path = sys.argv[sys.argv.index("--") + 1]
with open(cfg_path, "r", encoding="utf-8") as fh:
    cfg = json.load(fh)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "BLENDER_WORKBENCH"
try:
    scene.display.shading.light = "MATCAP"
except Exception:
    scene.display.shading.light = "STUDIO"
scene.display.shading.color_type = "MATERIAL"
scene.display.shading.show_cavity = True
if hasattr(scene.display.shading, "cavity_type"):
    try:
        scene.display.shading.cavity_type = "BOTH"
    except Exception:
        pass
if hasattr(scene.display.shading, "cavity_ridge_factor"):
    try:
        scene.display.shading.cavity_ridge_factor = 1.2
        scene.display.shading.cavity_valley_factor = 1.2
    except Exception:
        pass

scene.render.resolution_x = int(cfg["resolution"][0])
scene.render.resolution_y = int(cfg["resolution"][1])
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = "PNG"

scene.world = bpy.data.worlds.new("World")
scene.world.color = (0.94, 0.94, 0.94)

crease_rad = math.radians(float(cfg["crease_deg"]))
loaded_objs = {}

for spec in cfg["meshes"]:
    bpy.ops.object.select_all(action="DESELECT")
    # CRITICAL AXIS RULE: preserve raw CAD Z-up coordinates 1:1
    bpy.ops.wm.obj_import(filepath=spec["obj_path"], forward_axis="Y", up_axis="Z")
    imported = [obj for obj in bpy.context.selected_objects if obj.type == "MESH"]
    if not imported:
        continue

    mat = bpy.data.materials.new(spec["name"] + "_mat")
    col = spec["color"]
    mat.diffuse_color = (float(col[0]), float(col[1]), float(col[2]), 1.0)
    offset = Vector(spec["offset"])

    for obj in imported:
        obj.location = obj.location + offset
        if spec.get("smooth", True):
            for p in obj.data.polygons:
                p.use_smooth = True
            if crease_rad > 0.0:
                mod = obj.modifiers.new("EdgeSplit", "EDGE_SPLIT")
                mod.split_angle = crease_rad
        obj.data.materials.clear()
        obj.data.materials.append(mat)

    loaded_objs[spec["name"]] = imported


def look_at_matrix(eye, target):
    eye_v = Vector(eye)
    tgt_v = Vector(target)
    diff = tgt_v - eye_v
    if diff.length < 1e-12:
        forward = Vector((0.0, 1.0, 0.0))
    else:
        forward = diff.normalized()
    z_axis = Vector((0.0, 0.0, 1.0))
    world_up = Vector((0.0, 1.0, 0.0)) if abs(forward.dot(z_axis)) > 0.99 else z_axis
    right = forward.cross(world_up).normalized()
    up = right.cross(forward).normalized()
    return Matrix((
        (right.x, up.x, -forward.x, eye_v.x),
        (right.y, up.y, -forward.y, eye_v.y),
        (right.z, up.z, -forward.z, eye_v.z),
        (0.0, 0.0, 0.0, 1.0),
    ))


for v in cfg["views"]:
    vis_set = set(v["visible"])
    for mname, objs in loaded_objs.items():
        hide = mname not in vis_set
        for obj in objs:
            obj.hide_render = hide
            obj.hide_viewport = hide

    eye_v = Vector(v["eye"])
    tgt_v = Vector(v["target"])
    dist = max((tgt_v - eye_v).length, 1.0)

    cam_data = bpy.data.cameras.new("Cam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = float(v["ortho_scale"])
    cam_data.clip_start = max(0.01, dist * 0.001)
    cam_data.clip_end = max(5000.0, dist * 10.0)

    cam = bpy.data.objects.new("Cam", cam_data)
    scene.collection.objects.link(cam)
    cam.matrix_world = look_at_matrix(v["eye"], v["target"])
    scene.camera = cam

    out_path = v["out_path"]
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    scene.render.filepath = out_path
    bpy.ops.render.render(write_still=True)

    bpy.data.objects.remove(cam, do_unlink=True)
    bpy.data.cameras.remove(cam_data, do_unlink=True)
'''


def _auto_ortho_scale_for_bounds(
    bounds_min: np.ndarray,
    bounds_max: np.ndarray,
    eye: Sequence[float],
    target: Sequence[float],
    width: int,
    height: int,
    margin: float = 1.22,
) -> float:
    """Compute tight orthographic camera scale from AABB projection onto camera `(right, up)`."""
    _, right, up, _ = _camera_basis(eye, target)
    xs = (bounds_min[0], bounds_max[0])
    ys = (bounds_min[1], bounds_max[1])
    zs = (bounds_min[2], bounds_max[2])
    corners = np.array([[x, y, z] for x in xs for y in ys for z in zs], dtype=np.float64)
    tgt = np.asarray(target, dtype=np.float64)
    rel = corners - tgt[None, :]
    span_w = max(float(np.max(rel @ right) - np.min(rel @ right)), 1e-3)
    span_h = max(float(np.max(rel @ up) - np.min(rel @ up)), 1e-3)
    aspect = float(width) / float(max(height, 1))
    if width >= height:
        return max(span_w, span_h * aspect) * margin
    return max(span_h, span_w / aspect) * margin


def render_blender_views(
    mesh_specs: Sequence[Any],
    views: Sequence[Any],
    out_dir: str | Path,
    resolution: tuple[int, int] = (900, 650),
    crease_deg: float = 35.0,
    blender_bin: str | Path = DEFAULT_BLENDER_BIN,
) -> dict[str, Any]:
    """Render orthographic Workbench MatCap + Cavity + EdgeSplit views via headless Blender.

    Automatically exports any `.3mf`/`.stl`/`.ply`/`Trimesh` inputs to temporary `.obj`
    files inside a `TemporaryDirectory` and imports them with
    `bpy.ops.wm.obj_import(filepath=..., forward_axis='Y', up_axis='Z')` so raw CAD
    Z-up coordinates are preserved 1:1.

    Falls back cleanly to pure-Python `render_raycast_tile` (reporting
    `backend_used="raycast_fallback"`) if Blender is missing or fails.
    """
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    res_w, res_h = int(resolution[0]), int(resolution[1])

    specs = _normalize_mesh_specs(mesh_specs)
    mesh_names = [s["name"] for s in specs]
    norm_views = _normalize_views(views, out_root, mesh_names)

    # Load Trimesh copies once (needed for temp OBJ export, auto ortho_scale, and fallback)
    loaded_meshes: dict[str, trimesh.Trimesh] = {}
    all_mins: list[np.ndarray] = []
    all_maxs: list[np.ndarray] = []
    for s in specs:
        m = load_trimesh(s["source"], process=False, merge_vertices=True)
        loaded_meshes[s["name"]] = m
        if len(m.faces) > 0:
            off = np.asarray(s["offset"], dtype=np.float64)
            all_mins.append(m.bounds[0] + off)
            all_maxs.append(m.bounds[1] + off)

    scene_min = np.min(all_mins, axis=0) if all_mins else np.array([-1.0, -1.0, -1.0])
    scene_max = np.max(all_maxs, axis=0) if all_maxs else np.array([1.0, 1.0, 1.0])

    for v in norm_views:
        if v["ortho_scale"] is None:
            v["ortho_scale"] = _auto_ortho_scale_for_bounds(
                scene_min, scene_max, v["eye"], v["target"], res_w, res_h
            )

    resolved_bin = _resolve_blender_bin(blender_bin)
    fallback_reason: str | None = None

    if resolved_bin is not None:
        try:
            with tempfile.TemporaryDirectory(prefix="meshkit_blender_") as tmp_dir:
                tmp_path = Path(tmp_dir)
                blender_meshes: list[dict[str, Any]] = []
                for idx, s in enumerate(specs):
                    obj_path = tmp_path / f"mesh_{idx}_{s['name']}.obj"
                    loaded_meshes[s["name"]].export(str(obj_path), file_type="obj")
                    blender_meshes.append(
                        {
                            "name": s["name"],
                            "obj_path": str(obj_path),
                            "color": list(s["color"]),
                            "offset": list(s["offset"]),
                            "smooth": s["smooth"],
                        }
                    )

                cfg_path = tmp_path / "render_config.json"
                script_path = tmp_path / "render_workbench.py"
                cfg_payload = {
                    "resolution": [res_w, res_h],
                    "crease_deg": float(crease_deg),
                    "meshes": blender_meshes,
                    "views": norm_views,
                }
                cfg_path.write_text(json.dumps(cfg_payload), encoding="utf-8")
                script_path.write_text(_BLENDER_RENDER_SCRIPT, encoding="utf-8")

                proc = subprocess.run(
                    [
                        resolved_bin,
                        "--background",
                        "--factory-startup",
                        "--python",
                        str(script_path),
                        "--",
                        str(cfg_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
                missing_outputs = [v["out_path"] for v in norm_views if not Path(v["out_path"]).is_file()]
                if proc.returncode == 0 and not missing_outputs:
                    return to_json_safe(
                        {
                            "backend_used": "blender",
                            "blender_bin": resolved_bin,
                            "resolution": [res_w, res_h],
                            "crease_deg": float(crease_deg),
                            "views": {v["name"]: v["out_path"] for v in norm_views},
                            "output_paths": [v["out_path"] for v in norm_views],
                        }
                    )
                err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
                fallback_reason = (
                    f"Blender exited with code {proc.returncode}"
                    + (f"; missing outputs: {missing_outputs}" if missing_outputs else "")
                    + (f"; stderr: {err_tail}" if err_tail else "")
                )
        except Exception as exc:
            fallback_reason = f"Blender invocation error: {exc}"
    else:
        fallback_reason = f"Blender binary not found or not executable: {blender_bin}"

    # Clean fallback to pure-Python raycast renderer
    prepared_cache: dict[str, tuple[trimesh.Trimesh, Sequence[float], bool]] = {}
    for s in specs:
        m = loaded_meshes[s["name"]].copy()
        off = np.asarray(s["offset"], dtype=np.float64)
        if np.any(off != 0.0):
            m.apply_translation(off)
        cdeg = float(crease_deg) if s["smooth"] else None
        shaded, use_smooth = _prepare_shaded_mesh(m, crease_deg=cdeg)
        prepared_cache[s["name"]] = (shaded, s["color"], use_smooth)

    ss_fb = 2 if (res_w * res_h) <= 220_000 else 1
    for v in norm_views:
        entries = [prepared_cache[n] for n in v["visible"] if n in prepared_cache]
        if len(entries) == 1:
            mesh_obj, col, use_smooth = entries[0]
            arr = render_raycast_tile(
                mesh_obj,
                eye=v["eye"],
                target=v["target"],
                width=res_w,
                height=res_h,
                ss=ss_fb,
                color=col,
                crease_deg=float(crease_deg) if use_smooth else None,
                ortho_scale=v["ortho_scale"],
            )
        else:
            arr = _render_raycast_scene(
                mesh_entries=entries,
                eye=v["eye"],
                target=v["target"],
                width=res_w,
                height=res_h,
                ss=ss_fb,
                ortho_scale=v["ortho_scale"],
            )
        out_p = Path(v["out_path"])
        out_p.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(arr, mode="RGB").save(out_p)

    return to_json_safe(
        {
            "backend_used": "raycast_fallback",
            "fallback_reason": fallback_reason,
            "blender_bin": str(blender_bin),
            "resolution": [res_w, res_h],
            "crease_deg": float(crease_deg),
            "views": {v["name"]: v["out_path"] for v in norm_views},
            "output_paths": [v["out_path"] for v in norm_views],
        }
    )


# ---------------------------------------------------------------------------
# PIL Contact Sheet Compositing Helpers
# ---------------------------------------------------------------------------


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    candidates = (
        [
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/HelveticaNeue.ttc",
            "/System/Library/Fonts/Helvetica.ttc",
            "/System/Library/Fonts/SFNS.ttf",
        ]
        if bold
        else [
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "/System/Library/Fonts/SFNSMono.ttf",
            "/System/Library/Fonts/Menlo.ttc",
        ]
    )
    for fp in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _compose_labeled_grid(
    tiles: Sequence[tuple[str, Image.Image]],
    cols: int,
    title: str,
    subtitle: str = "",
    summary_lines: Sequence[str] | None = None,
) -> tuple[Image.Image, list[list[int]]]:
    """Composite `(label, PIL.Image)` tiles into a contact sheet; returns it with the pixel box of each tile image."""
    if not tiles:
        raise ValueError("Cannot compose contact sheet with zero tiles.")

    tw, th = tiles[0][1].size
    cols = max(1, min(int(cols), len(tiles)))
    rows = int(math.ceil(len(tiles) / float(cols)))

    pad = 10
    banner_h = 54 if subtitle else 36
    tile_hdr_h = 28

    sheet_w = pad + cols * (tw + pad)
    sheet_h = banner_h + pad + rows * (tile_hdr_h + th + pad)

    canvas = Image.new("RGB", (sheet_w, sheet_h), (24, 28, 34))
    draw = ImageDraw.Draw(canvas)

    font_title = _load_font(17, bold=True)
    font_sub = _load_font(12, bold=False)
    font_lbl = _load_font(13, bold=True)
    font_card = _load_font(13, bold=False)

    # Top banner
    draw.rectangle([(0, 0), (sheet_w, banner_h)], fill=(18, 22, 27))
    draw.text((pad + 4, 8), title, fill=(242, 245, 248), font=font_title)
    if subtitle:
        draw.text((pad + 4, 31), subtitle, fill=(165, 176, 190), font=font_sub)

    boxes: list[list[int]] = []
    for idx, (label, img) in enumerate(tiles):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tw + pad)
        y0 = banner_h + pad + r * (tile_hdr_h + th + pad)

        # Dark tile header bar
        draw.rectangle([(x0, y0), (x0 + tw, y0 + tile_hdr_h)], fill=(33, 39, 48))
        draw.text((x0 + 9, y0 + 6), label, fill=(238, 242, 247), font=font_lbl)

        # Tile image
        tile_rgb = img.convert("RGB")
        if tile_rgb.size != (tw, th):
            tile_rgb = tile_rgb.resize((tw, th), Image.Resampling.LANCZOS)
        canvas.paste(tile_rgb, (x0, y0 + tile_hdr_h))
        boxes.append([x0, y0 + tile_hdr_h, x0 + tw, y0 + tile_hdr_h + th])

        # Crisp 1px border
        draw.rectangle([(x0, y0), (x0 + tw - 1, y0 + tile_hdr_h + th - 1)], outline=(58, 66, 78), width=1)

    # Optional metadata card in empty trailing slot (e.g., slot 8 in 4x2 standard7 grid)
    if summary_lines and len(tiles) < rows * cols:
        idx = len(tiles)
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (tw + pad)
        y0 = banner_h + pad + r * (tile_hdr_h + th + pad)
        draw.rectangle([(x0, y0), (x0 + tw, y0 + tile_hdr_h)], fill=(33, 39, 48))
        draw.text((x0 + 9, y0 + 6), "SUMMARY", fill=(165, 205, 245), font=font_lbl)
        draw.rectangle([(x0, y0 + tile_hdr_h), (x0 + tw, y0 + tile_hdr_h + th)], fill=(28, 33, 40))
        ty = y0 + tile_hdr_h + 16
        for line in summary_lines:
            if ty + 18 > y0 + tile_hdr_h + th - 8:
                break
            draw.text((x0 + 14, ty), line, fill=(215, 222, 232), font=font_card)
            ty += 22
        draw.rectangle([(x0, y0), (x0 + tw - 1, y0 + tile_hdr_h + th - 1)], outline=(58, 66, 78), width=1)

    return canvas, boxes


def _compose_comparison_grid(
    row_labels: Sequence[str],
    row_images: Sequence[tuple[Image.Image, Image.Image, Image.Image]],
    col_headers: tuple[str, str, str],
    model_color: Sequence[float],
    ref_color: Sequence[float],
    title: str,
    subtitle: str = "",
) -> tuple[Image.Image, list[list[int]]]:
    """Composite a 3-column sheet (`Model | Ref | Overlay`) x N view rows; returns it with each tile's pixel box, row by row."""
    if not row_images:
        raise ValueError("Cannot compose comparison sheet with zero rows.")

    tw, th = row_images[0][0].size
    pad = 10
    banner_h = 54 if subtitle else 36
    col_hdr_h = 34
    row_lbl_h = 24
    cols = 3
    rows = len(row_images)

    sheet_w = pad + cols * (tw + pad)
    sheet_h = banner_h + pad + col_hdr_h + pad + rows * (row_lbl_h + th + pad)

    canvas = Image.new("RGB", (sheet_w, sheet_h), (24, 28, 34))
    draw = ImageDraw.Draw(canvas)

    font_title = _load_font(17, bold=True)
    font_sub = _load_font(12, bold=False)
    font_col = _load_font(14, bold=True)
    font_row = _load_font(12, bold=True)

    # Top banner
    draw.rectangle([(0, 0), (sheet_w, banner_h)], fill=(18, 22, 27))
    draw.text((pad + 4, 8), title, fill=(242, 245, 248), font=font_title)
    if subtitle:
        draw.text((pad + 4, 31), subtitle, fill=(165, 176, 190), font=font_sub)

    mc_rgb = tuple(int(np.clip(c * 255.0, 0, 255)) for c in model_color[:3])
    rc_rgb = tuple(int(np.clip(c * 255.0, 0, 255)) for c in ref_color[:3])

    # Column header bar
    cy0 = banner_h + pad
    for c_idx, chdr in enumerate(col_headers):
        cx0 = pad + c_idx * (tw + pad)
        draw.rectangle([(cx0, cy0), (cx0 + tw, cy0 + col_hdr_h)], fill=(33, 39, 48))
        draw.rectangle([(cx0, cy0), (cx0 + tw - 1, cy0 + col_hdr_h - 1)], outline=(64, 73, 86), width=1)
        tx = cx0 + 12
        if c_idx == 0:
            draw.rectangle([(tx, cy0 + 9), (tx + 14, cy0 + 23)], fill=mc_rgb, outline=(230, 235, 240))
            tx += 22
        elif c_idx == 1:
            draw.rectangle([(tx, cy0 + 9), (tx + 14, cy0 + 23)], fill=rc_rgb, outline=(230, 235, 240))
            tx += 22
        else:
            draw.rectangle([(tx, cy0 + 9), (tx + 10, cy0 + 23)], fill=mc_rgb)
            draw.rectangle([(tx + 12, cy0 + 9), (tx + 22, cy0 + 23)], fill=rc_rgb)
            tx += 30
        draw.text((tx, cy0 + 8), chdr, fill=(240, 244, 248), font=font_col)

    # View rows
    boxes: list[list[int]] = []
    for r_idx, (vlabel, imgs) in enumerate(zip(row_labels, row_images, strict=False)):
        ry0 = cy0 + col_hdr_h + pad + r_idx * (row_lbl_h + th + pad)
        for c_idx, img in enumerate(imgs):
            cx0 = pad + c_idx * (tw + pad)
            draw.rectangle([(cx0, ry0), (cx0 + tw, ry0 + row_lbl_h)], fill=(30, 35, 43))
            lbl_text = f"{vlabel.upper()} — {col_headers[c_idx]}"
            draw.text((cx0 + 8, ry0 + 4), lbl_text, fill=(224, 230, 238), font=font_row)
            tile_rgb = img.convert("RGB")
            if tile_rgb.size != (tw, th):
                tile_rgb = tile_rgb.resize((tw, th), Image.Resampling.LANCZOS)
            canvas.paste(tile_rgb, (cx0, ry0 + row_lbl_h))
            boxes.append([cx0, ry0 + row_lbl_h, cx0 + tw, ry0 + row_lbl_h + th])
            draw.rectangle([(cx0, ry0), (cx0 + tw - 1, ry0 + row_lbl_h + th - 1)], outline=(56, 64, 76), width=1)

    return canvas, boxes


# ---------------------------------------------------------------------------
# View computation & backend resolution helpers
# ---------------------------------------------------------------------------


def _build_views_for_bounds(
    bounds_min: np.ndarray,
    bounds_max: np.ndarray,
    views: str | Sequence[str] | Sequence[Mapping[str, Any]],
    tile_size: tuple[int, int],
) -> list[dict[str, Any]]:
    """Build orthographic view specs centered on `0.5 * (bounds_min + bounds_max)`."""
    center = 0.5 * (bounds_min + bounds_max)
    extents = np.maximum(bounds_max - bounds_min, 1e-3)
    diag = max(float(np.linalg.norm(extents)), 1.0)
    dist = max(diag * 2.4, 10.0)
    tw, th = int(tile_size[0]), int(tile_size[1])

    if isinstance(views, str):
        key = views.lower().strip()
        if key == "standard7":
            names: Sequence[Any] = STANDARD7_VIEWS
        elif key == "corners":
            names = (*CORNER_VIEWS, "front", "back", "left", "right", "top", "bottom")
        elif key in {"standard4", "ortho4"}:
            names = ("front", "right", "top", "iso_outer")
        elif key in _CANONICAL_VIEW_DIRS:
            names = (key,)
        else:
            raise ValueError(f"Unknown view preset '{views}'. Expected 'standard7', 'standard4', 'corners', a view name, or a view list.")
    else:
        names = list(views)

    result: list[dict[str, Any]] = []
    for item in names:
        if isinstance(item, Mapping):
            v = dict(item)
            v.setdefault("target", center.tolist())
            if "ortho_scale" not in v or v["ortho_scale"] is None:
                v["ortho_scale"] = _auto_ortho_scale_for_bounds(
                    bounds_min, bounds_max, v["eye"], v["target"], tw, th
                )
            result.append(v)
        else:
            vname = str(item).lower().strip()
            if vname not in _CANONICAL_VIEW_DIRS:
                raise ValueError(
                    f"Unknown view name '{vname}'. Valid names: {sorted(_CANONICAL_VIEW_DIRS.keys())}"
                )
            vdir = _normalize(_CANONICAL_VIEW_DIRS[vname])
            eye = (center + vdir * dist).tolist()
            tgt = center.tolist()
            oscale = _auto_ortho_scale_for_bounds(bounds_min, bounds_max, eye, tgt, tw, th)
            result.append(
                {
                    "name": vname,
                    "eye": eye,
                    "target": tgt,
                    "ortho_scale": oscale,
                }
            )
    return result


def _panels(views: Sequence[Mapping[str, Any]], boxes: Sequence[Sequence[int]], shows: Sequence[str]) -> list[dict[str, Any]]:
    """Camera records for `write_sidecar`."""
    keys = ("name", "eye", "target", "ortho_scale", "fov_deg")
    return [{**{k: v[k] for k in keys if k in v}, "box": list(b), "shows": list(shows)} for v, b in zip(views, boxes, strict=False)]


def _choose_backend(backend: str, blender_bin: str | Path) -> str:
    b = backend.lower().strip()
    if b == "auto":
        return "blender" if _resolve_blender_bin(blender_bin) is not None else "raycast"
    if b in {"blender", "raycast"}:
        return b
    raise ValueError(f"Unsupported backend '{backend}'. Choose 'auto', 'blender', or 'raycast'.")


# ---------------------------------------------------------------------------
# 3. Labeled Contact Sheets & Overlays
# ---------------------------------------------------------------------------


def render_inspection_sheet(
    mesh_path: str | Path | trimesh.Trimesh,
    out_png: str | Path,
    views: str | Sequence[str] | Sequence[Mapping[str, Any]] = "standard7",
    backend: str = "auto",
    crease_deg: float = 35.0,
    tile_size: tuple[int, int] = (450, 325),
    color: Sequence[float] = DEFAULT_MODEL_COLOR,
    blender_bin: str | Path = DEFAULT_BLENDER_BIN,
) -> dict[str, Any]:
    """Render a labeled multi-view inspection contact sheet for a single mesh.

    `views="corners"` shows all eight corners and all six sides. `crease_deg=0` shades every facet flat, which shows
    banding that smooth shading hides.
    """
    mesh = load_trimesh(mesh_path, process=False, merge_vertices=True)
    bounds_min = np.asarray(mesh.bounds[0], dtype=np.float64)
    bounds_max = np.asarray(mesh.bounds[1], dtype=np.float64)
    center = 0.5 * (bounds_min + bounds_max)
    extents = np.maximum(bounds_max - bounds_min, 1e-6)
    tw, th = int(tile_size[0]), int(tile_size[1])

    view_specs = _build_views_for_bounds(bounds_min, bounds_max, views, tile_size=(tw, th))
    chosen = _choose_backend(backend, blender_bin)

    tiles: list[tuple[str, Image.Image]] = []
    backend_used = chosen
    fallback_reason: str | None = None

    if chosen == "blender":
        with tempfile.TemporaryDirectory(prefix="meshkit_sheet_") as tmp_dir:
            res = render_blender_views(
                mesh_specs=[{"name": "part", "mesh": mesh, "color": color, "smooth": crease_deg > 0}],
                views=view_specs,
                out_dir=tmp_dir,
                resolution=(tw, th),
                crease_deg=crease_deg,
                blender_bin=blender_bin,
            )
            backend_used = res["backend_used"]
            fallback_reason = res.get("fallback_reason")
            for v in view_specs:
                img = Image.open(res["views"][v["name"]]).convert("RGB")
                img.load()
                tiles.append((v["name"].replace("_", " ").upper(), img))
    else:
        shaded, use_smooth = _prepare_shaded_mesh(mesh, crease_deg=crease_deg)
        ss = 2 if (tw * th) <= 200_000 else 1
        for v in view_specs:
            arr = _render_raycast_scene(
                mesh_entries=[(shaded, color, use_smooth)],
                eye=v["eye"],
                target=v["target"],
                width=tw,
                height=th,
                ss=ss,
                ortho_scale=v["ortho_scale"],
            )
            tiles.append((v["name"].replace("_", " ").upper(), Image.fromarray(arr, mode="RGB")))

    part_name = Path(mesh_path).name if not isinstance(mesh_path, trimesh.Trimesh) else "mesh"
    cols = 4 if len(tiles) >= 5 else min(len(tiles), 2)
    subtitle = (
        f"Extents: {extents[0]:.2f} x {extents[1]:.2f} x {extents[2]:.2f} mm | "
        f"V={len(mesh.vertices):,} F={len(mesh.faces):,} | Backend: {backend_used}"
    )
    summary_lines = [
        f"Part: {part_name}",
        f"X: {bounds_min[0]:.2f} .. {bounds_max[0]:.2f} ({extents[0]:.2f} mm)",
        f"Y: {bounds_min[1]:.2f} .. {bounds_max[1]:.2f} ({extents[1]:.2f} mm)",
        f"Z: {bounds_min[2]:.2f} .. {bounds_max[2]:.2f} ({extents[2]:.2f} mm)",
        f"Vertices: {len(mesh.vertices):,}",
        f"Faces: {len(mesh.faces):,}",
        f"Watertight: {bool(mesh.is_watertight)}",
        f"Crease: {crease_deg:.1f} deg | Backend: {backend_used}",
    ]

    sheet, boxes = _compose_labeled_grid(
        tiles=tiles,
        cols=cols,
        title=f"Inspection Sheet — {part_name}",
        subtitle=subtitle,
        summary_lines=summary_lines,
    )
    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    camera = write_sidecar(out_path, sheet.size, {"part": mesh_path}, _panels(view_specs, boxes, ["part"]))

    return to_json_safe(
        {
            "out_png": str(out_path),
            "camera_json": camera,
            "size": [sheet.width, sheet.height],
            "size_bytes": os.path.getsize(out_path),
            "backend_used": backend_used,
            "fallback_reason": fallback_reason,
            "views": [v["name"] for v in view_specs],
            "mesh_bounds": [bounds_min.tolist(), bounds_max.tolist()],
            "mesh_extents": extents.tolist(),
            "mesh_center": center.tolist(),
        }
    )


def render_comparison_sheet(
    model_path: str | Path | trimesh.Trimesh,
    ref_path: str | Path | trimesh.Trimesh,
    out_png: str | Path,
    model_label: str = "Model",
    ref_label: str = "Scan/Ref",
    views: str | Sequence[str] | Sequence[Mapping[str, Any]] = "standard7",
    backend: str = "auto",
    tile_size: tuple[int, int] = (450, 325),
    model_color: Sequence[float] = DEFAULT_MODEL_COLOR,
    ref_color: Sequence[float] = DEFAULT_REF_COLOR,
    crease_deg: float = 35.0,
    blender_bin: str | Path = DEFAULT_BLENDER_BIN,
) -> dict[str, Any]:
    """Render a 3-column (`model_label | ref_label | Overlay`) x N-view comparison sheet.

    Both meshes are shifted by the same shared bounding-box midpoint so relative
    spatial offsets between model and scan/reference are preserved faithfully.
    """
    model_mesh = load_trimesh(model_path, process=False, merge_vertices=True)
    ref_mesh = load_trimesh(ref_path, process=False, merge_vertices=True)

    shared_min = np.minimum(model_mesh.bounds[0], ref_mesh.bounds[0])
    shared_max = np.maximum(model_mesh.bounds[1], ref_mesh.bounds[1])
    shared_center = 0.5 * (shared_min + shared_max)
    shared_extents = np.maximum(shared_max - shared_min, 1e-6)

    # Shift both meshes identically by -shared_center to preserve relative offsets exactly
    model_centered = model_mesh.copy()
    ref_centered = ref_mesh.copy()
    model_centered.apply_translation(-shared_center)
    ref_centered.apply_translation(-shared_center)

    c_min = shared_min - shared_center
    c_max = shared_max - shared_center

    tw, th = int(tile_size[0]), int(tile_size[1])
    base_views = _build_views_for_bounds(c_min, c_max, views, tile_size=(tw, th))
    chosen = _choose_backend(backend, blender_bin)

    row_labels: list[str] = [v["name"] for v in base_views]
    row_images: list[tuple[Image.Image, Image.Image, Image.Image]] = []
    backend_used = chosen
    fallback_reason: str | None = None

    if chosen == "blender":
        expanded_views: list[dict[str, Any]] = []
        for v in base_views:
            vname = v["name"]
            for suffix, vis in (("model", ["model"]), ("ref", ["ref"]), ("overlay", ["model", "ref"])):
                expanded_views.append(
                    {
                        "name": f"{vname}__{suffix}",
                        "eye": v["eye"],
                        "target": v["target"],
                        "ortho_scale": v["ortho_scale"],
                        "visible": vis,
                    }
                )
        with tempfile.TemporaryDirectory(prefix="meshkit_compare_") as tmp_dir:
            res = render_blender_views(
                mesh_specs=[
                    {"name": "model", "mesh": model_centered, "color": model_color, "smooth": True},
                    {"name": "ref", "mesh": ref_centered, "color": ref_color, "smooth": True},
                ],
                views=expanded_views,
                out_dir=tmp_dir,
                resolution=(tw, th),
                crease_deg=crease_deg,
                blender_bin=blender_bin,
            )
            backend_used = res["backend_used"]
            fallback_reason = res.get("fallback_reason")
            for v in base_views:
                vname = v["name"]
                im_m = Image.open(res["views"][f"{vname}__model"]).convert("RGB")
                im_r = Image.open(res["views"][f"{vname}__ref"]).convert("RGB")
                im_o = Image.open(res["views"][f"{vname}__overlay"]).convert("RGB")
                im_m.load()
                im_r.load()
                im_o.load()
                row_images.append((im_m, im_r, im_o))
    else:
        m_shaded, m_smooth = _prepare_shaded_mesh(model_centered, crease_deg=crease_deg)
        r_shaded, r_smooth = _prepare_shaded_mesh(ref_centered, crease_deg=crease_deg)
        ss = 2 if (tw * th) <= 180_000 else 1
        for v in base_views:
            arr_m = _render_raycast_scene(
                mesh_entries=[(m_shaded, model_color, m_smooth)],
                eye=v["eye"],
                target=v["target"],
                width=tw,
                height=th,
                ss=ss,
                ortho_scale=v["ortho_scale"],
            )
            arr_r = _render_raycast_scene(
                mesh_entries=[(r_shaded, ref_color, r_smooth)],
                eye=v["eye"],
                target=v["target"],
                width=tw,
                height=th,
                ss=ss,
                ortho_scale=v["ortho_scale"],
            )
            arr_o = _render_raycast_scene(
                mesh_entries=[(m_shaded, model_color, m_smooth), (r_shaded, ref_color, r_smooth)],
                eye=v["eye"],
                target=v["target"],
                width=tw,
                height=th,
                ss=ss,
                ortho_scale=v["ortho_scale"],
            )
            row_images.append(
                (
                    Image.fromarray(arr_m, mode="RGB"),
                    Image.fromarray(arr_r, mode="RGB"),
                    Image.fromarray(arr_o, mode="RGB"),
                )
            )

    subtitle = (
        f"Shared Frame Extents: {shared_extents[0]:.2f} x {shared_extents[1]:.2f} x {shared_extents[2]:.2f} mm | "
        f"Shared Midpoint: ({shared_center[0]:.2f}, {shared_center[1]:.2f}, {shared_center[2]:.2f}) | "
        f"Backend: {backend_used}"
    )
    sheet, boxes = _compose_comparison_grid(
        row_labels=row_labels,
        row_images=row_images,
        col_headers=(model_label, ref_label, "Overlay"),
        model_color=model_color,
        ref_color=ref_color,
        title=f"Comparison Sheet — {model_label} vs {ref_label}",
        subtitle=subtitle,
    )
    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    panels = [
        {**p, "name": f"{v['name']} ({col})", "eye": (np.asarray(v["eye"]) + shared_center).tolist(),
         "target": (np.asarray(v["target"]) + shared_center).tolist()}
        for r, v in enumerate(base_views)
        for p, col in zip(
            [_panels([v], [boxes[3 * r + c]], shows)[0] for c, shows in enumerate((["model"], ["ref"], ["model", "ref"]))],
            (model_label, ref_label, "Overlay"), strict=False,
        )
    ]  # fmt: skip
    camera = write_sidecar(out_path, sheet.size, {"model": model_path, "ref": ref_path}, panels)

    return to_json_safe(
        {
            "out_png": str(out_path),
            "camera_json": camera,
            "size": [sheet.width, sheet.height],
            "size_bytes": os.path.getsize(out_path),
            "backend_used": backend_used,
            "fallback_reason": fallback_reason,
            "views": row_labels,
            "columns": [model_label, ref_label, "Overlay"],
            "shared_center": shared_center.tolist(),
            "shared_extents": shared_extents.tolist(),
            "model_bounds": model_mesh.bounds.tolist(),
            "ref_bounds": ref_mesh.bounds.tolist(),
        }
    )


def _normalize_focus_boxes(
    focus_boxes_named: Mapping[str, tuple[Sequence[float], Sequence[float]]]
    | Sequence[tuple[str, tuple[Sequence[float], Sequence[float]]]]
    | Sequence[tuple[str, Sequence[float], Sequence[float]]],
) -> list[tuple[str, np.ndarray, np.ndarray]]:
    items: list[tuple[str, np.ndarray, np.ndarray]] = []
    if isinstance(focus_boxes_named, Mapping):
        raw_iter: Iterable[Any] = focus_boxes_named.items()
        for name, box in raw_iter:
            lo = np.asarray(box[0], dtype=np.float64)
            hi = np.asarray(box[1], dtype=np.float64)
            items.append((str(name), np.minimum(lo, hi), np.maximum(lo, hi)))
    else:
        for entry in focus_boxes_named:
            if len(entry) == 2:
                name, box = entry
                lo = np.asarray(box[0], dtype=np.float64)
                hi = np.asarray(box[1], dtype=np.float64)
            elif len(entry) == 3:
                name, lo_raw, hi_raw = entry
                lo = np.asarray(lo_raw, dtype=np.float64)
                hi = np.asarray(hi_raw, dtype=np.float64)
            else:
                raise ValueError(f"Invalid focus box entry: {entry!r}")
            items.append((str(name), np.minimum(lo, hi), np.maximum(lo, hi)))
    if not items:
        raise ValueError("focus_boxes_named must contain at least one named feature box.")
    return items


def render_closeup_sheet(
    mesh_path: str | Path | trimesh.Trimesh,
    focus_boxes_named: Mapping[str, tuple[Sequence[float], Sequence[float]]]
    | Sequence[tuple[str, tuple[Sequence[float], Sequence[float]]]],
    out_png: str | Path,
    backend: str = "raycast",
    tile_size: tuple[int, int] = (520, 400),
    color: Sequence[float] = DEFAULT_MODEL_COLOR,
    crease_deg: float = 35.0,
    blender_bin: str | Path = DEFAULT_BLENDER_BIN,
) -> dict[str, Any]:
    """Render zoomed closeup views framed on each local `(name, (lo, hi))` feature box."""
    mesh = load_trimesh(mesh_path, process=False, merge_vertices=True)
    mesh_center = 0.5 * (mesh.bounds[0] + mesh.bounds[1])
    mesh_diag = max(float(np.linalg.norm(mesh.extents)), 1.0)
    tw, th = int(tile_size[0]), int(tile_size[1])

    boxes = _normalize_focus_boxes(focus_boxes_named)
    view_specs: list[dict[str, Any]] = []
    feature_meta: list[dict[str, Any]] = []

    default_oblique = _normalize(np.array([0.62, -0.76, 0.52]))
    for idx, (name, lo, hi) in enumerate(boxes):
        box_center = 0.5 * (lo + hi)
        box_extents = np.maximum(hi - lo, 1e-2)
        outward = box_center - mesh_center
        if float(np.linalg.norm(outward)) > 1e-3:
            cam_dir = _normalize(0.65 * _normalize(outward) + 0.35 * default_oblique)
        else:
            cam_dir = default_oblique

        eye = (box_center + cam_dir * (mesh_diag * 1.85)).tolist()
        tgt = box_center.tolist()
        oscale = _auto_ortho_scale_for_bounds(lo, hi, eye, tgt, tw, th, margin=1.35)
        view_key = f"feat_{idx}_{name}"
        view_specs.append(
            {
                "name": view_key,
                "label": name,
                "eye": eye,
                "target": tgt,
                "ortho_scale": oscale,
            }
        )
        feature_meta.append(
            {
                "name": name,
                "lo": lo.tolist(),
                "hi": hi.tolist(),
                "center": box_center.tolist(),
                "extents": box_extents.tolist(),
                "ortho_scale": oscale,
            }
        )

    chosen = _choose_backend(backend, blender_bin)
    tiles: list[tuple[str, Image.Image]] = []
    backend_used = chosen
    fallback_reason: str | None = None

    if chosen == "blender":
        with tempfile.TemporaryDirectory(prefix="meshkit_closeup_") as tmp_dir:
            res = render_blender_views(
                mesh_specs=[{"name": "part", "mesh": mesh, "color": color, "smooth": True}],
                views=view_specs,
                out_dir=tmp_dir,
                resolution=(tw, th),
                crease_deg=crease_deg,
                blender_bin=blender_bin,
            )
            backend_used = res["backend_used"]
            fallback_reason = res.get("fallback_reason")
            for v, fmeta in zip(view_specs, feature_meta, strict=False):
                img = Image.open(res["views"][v["name"]]).convert("RGB")
                img.load()
                ext = fmeta["extents"]
                hdr = f"{v['label']} ({ext[0]:.1f}x{ext[1]:.1f}x{ext[2]:.1f} mm)"
                tiles.append((hdr, img))
    else:
        shaded, use_smooth = _prepare_shaded_mesh(mesh, crease_deg=crease_deg)
        ss = 2 if (tw * th) <= 220_000 else 1
        for v, fmeta in zip(view_specs, feature_meta, strict=False):
            arr = _render_raycast_scene(
                mesh_entries=[(shaded, color, use_smooth)],
                eye=v["eye"],
                target=v["target"],
                width=tw,
                height=th,
                ss=ss,
                ortho_scale=v["ortho_scale"],
            )
            ext = fmeta["extents"]
            hdr = f"{v['label']} ({ext[0]:.1f}x{ext[1]:.1f}x{ext[2]:.1f} mm)"
            tiles.append((hdr, Image.fromarray(arr, mode="RGB")))

    part_name = Path(mesh_path).name if not isinstance(mesh_path, trimesh.Trimesh) else "mesh"
    cols = min(3, max(1, len(tiles)))
    sheet, boxes = _compose_labeled_grid(
        tiles=tiles,
        cols=cols,
        title=f"Feature Closeup Sheet — {part_name}",
        subtitle=f"{len(tiles)} local focus regions | Backend: {backend_used} | Crease: {crease_deg:.0f} deg",
    )
    out_path = Path(out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    camera = write_sidecar(out_path, sheet.size, {"part": mesh_path}, _panels([{**v, "name": v["label"]} for v in view_specs], boxes, ["part"]))

    return to_json_safe(
        {
            "out_png": str(out_path),
            "camera_json": camera,
            "size": [sheet.width, sheet.height],
            "size_bytes": os.path.getsize(out_path),
            "backend_used": backend_used,
            "fallback_reason": fallback_reason,
            "features": feature_meta,
        }
    )


# ---------------------------------------------------------------------------
# 4. Structured VLM Judge Packet Builder
# ---------------------------------------------------------------------------


def _normalize_image_paths(image_paths: Mapping[str, str | Path] | Sequence[str | Path]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if isinstance(image_paths, Mapping):
        pairs = [(str(k), Path(v)) for k, v in image_paths.items()]
    else:
        pairs = [(Path(p).stem, Path(p)) for p in image_paths]

    for label, p in pairs:
        exists = p.is_file()
        size = None
        if exists:
            try:
                with Image.open(p) as im:
                    size = [im.width, im.height]
            except Exception:
                size = None
        entries.append(
            {
                "label": label,
                "path": str(p),
                "exists": exists,
                "size": size,
            }
        )
    return entries


def _build_targeted_questions(
    qa_metrics: Mapping[str, Any],
    images: Sequence[dict[str, Any]],
    reference_notes: str,
) -> list[dict[str, str]]:
    questions: list[dict[str, str]] = [
        {
            "id": "Q1_silhouette_match",
            "category": "silhouette",
            "question": "Does the overall 3D silhouette and aspect ratio across front, back, top, bottom, right, and isometric views match the intended part geometry with no unintended clipping or distortion?",
        },
        {
            "id": "Q2_surface_continuity",
            "category": "surface_quality",
            "question": "Are curved surfaces smooth and continuous without faceting artifacts, pinching, waviness, stair-stepping, or unexpected hard seams?",
        },
        {
            "id": "Q3_crease_and_normals",
            "category": "shading_topology",
            "question": "Are intentional mechanical edges crisp and free of dark shading artifacts, inverted normals, self-intersections, or stray floating shells?",
        },
        {
            "id": "Q4_functional_features",
            "category": "features",
            "question": "Are all functional features (tabs, bosses, ribs, mounting holes, slots, lip flanges, chamfers) intact, cleanly joined to the main body, and unobstructed?",
        },
        {
            "id": "Q5_printability_visual",
            "category": "dfam",
            "question": "Do wall thicknesses, overhangs, and bridge spans appear structurally sound and free of knife-edge walls, detached islands, or fragile thin fins?",
        },
    ]

    has_compare = any(
        "compar" in img["label"].lower() or "overlay" in img["label"].lower() or "vs" in img["label"].lower()
        for img in images
    )
    if has_compare or reference_notes.strip():
        questions.append(
            {
                "id": "Q6_alignment_overlay",
                "category": "alignment",
                "question": "In the comparison/overlay views, does the generated model (blue) closely align with the scan/reference (green) across all axes without gross offset, mirroring, or rotation errors?",
            }
        )

    if qa_metrics.get("is_watertight") is False:
        questions.append(
            {
                "id": "Q7_open_boundary_check",
                "category": "topology_alert",
                "question": "QA reports non-watertight geometry: can visible holes, open seams, or unsealed edges be spotted in the inspection views?",
            }
        )

    max_dev = qa_metrics.get("hausdorff_95_mm") or qa_metrics.get("p95_distance_mm") or qa_metrics.get("max_deviation_mm")
    if isinstance(max_dev, (int, float)) and max_dev > 1.0:
        questions.append(
            {
                "id": "Q8_deviation_hotspot",
                "category": "deviation_alert",
                "question": f"QA reports elevated surface deviation ({max_dev:.2f} mm): where in the overlay views is the mismatch concentrated, and is it intentional cleanup or a geometric defect?",
            }
        )

    return questions


def build_visual_judge_packet(
    part_name: str,
    qa_metrics: Mapping[str, Any],
    image_paths: Mapping[str, str | Path] | Sequence[str | Path],
    user_intent: str = "",
    reference_notes: str = "",
    out_json: str | Path | None = None,
    out_md: str | Path | None = None,
) -> dict[str, Any]:
    """Build a structured JSON + Markdown visual QA packet for an independent VLM judge subagent."""
    clean_metrics = to_json_safe(dict(qa_metrics)) if qa_metrics is not None else {}
    images = _normalize_image_paths(image_paths)
    questions = _build_targeted_questions(clean_metrics, images, reference_notes)

    subagent_instructions = {
        "role": "Independent 3D Visual QA Judge",
        "isolation_rule": (
            "Spawn a fresh independent subagent judge that receives ONLY this judge packet "
            "and the listed rendered images. Do NOT pass build logs, code rationalizations, "
            "or prior self-approvals so the judge stays free of confirmation bias."
        ),
        "required_workflow": [
            "Open and inspect every image file listed under `images` using image-reading tools.",
            "Answer every yes/no question in `targeted_questions` citing specific view tiles (e.g., `FRONT`, `ISO OUTER`, `Overlay`).",
            "Cross-check visual observations against `qa_metrics`; flag any discrepancy between metrics and appearance.",
            "Return ONLY a structured verdict JSON matching `expected_verdict_schema`.",
        ],
        "expected_verdict_schema": {
            "verdict": "pass | needs_revision | fail",
            "confidence": "high | medium | low",
            "question_answers": [
                {
                    "id": "Q1_silhouette_match",
                    "answer": "yes | no | unclear",
                    "evidence": "Specific view tiles and visual observations",
                }
            ],
            "defects": [
                {
                    "severity": "blocker | major | minor | cosmetic",
                    "view": "Tile / view name",
                    "description": "What is wrong visually",
                    "suggested_fix": "Actionable CAD/mesh change",
                }
            ],
            "summary": "2-4 sentence overall visual quality assessment",
        },
    }

    packet: dict[str, Any] = to_json_safe(
        {
            "schema_version": "1.0",
            "part_name": str(part_name),
            "user_intent": str(user_intent),
            "reference_notes": str(reference_notes),
            "qa_metrics": clean_metrics,
            "images": images,
            # A packet with missing evidence must not reach the judge silently.
            "missing_images": [im["path"] for im in images if not im["exists"]],
            "complete": all(im["exists"] for im in images) and len(images) > 0,
            "targeted_questions": questions,
            "subagent_judge_protocol": subagent_instructions,
        }
    )

    # Render clean Markdown brief
    md_lines: list[str] = [
        f"# Visual Judge Packet: {part_name}",
        "",
        "## 1. Context & Intent",
        f"- **Part Name:** {part_name}",
        f"- **User Intent:** {user_intent or '(not specified)'}",
        f"- **Reference Notes:** {reference_notes or '(none)'}",
        "",
        "## 2. Deterministic QA Metrics Summary",
    ]
    if clean_metrics:
        md_lines.append("| Metric | Value |")
        md_lines.append("| :--- | :--- |")
        for k, v in clean_metrics.items():
            val_str = json.dumps(v) if isinstance(v, (dict, list)) else str(v)
            md_lines.append(f"| `{k}` | `{val_str}` |")
    else:
        md_lines.append("_No deterministic QA metrics supplied._")

    md_lines.extend(["", "## 3. Rendered Evidence Images"])
    for img in images:
        dim_str = f"{img['size'][0]}x{img['size'][1]}" if img["size"] else "unverified"
        status = "OK" if img["exists"] else "MISSING"
        md_lines.append(f"- **{img['label']}** (`{status}`, {dim_str}): `{img['path']}`")

    md_lines.extend(["", "## 4. Targeted Yes/No Visual Inspection Questions"])
    for q in questions:
        md_lines.append(f"- **`{q['id']}`** ({q['category']}): {q['question']}")

    md_lines.extend(
        [
            "",
            "## 5. Independent Subagent Judge Protocol",
            subagent_instructions["isolation_rule"],
            "",
            "**Required Steps:**",
        ]
    )
    for idx, step in enumerate(subagent_instructions["required_workflow"], start=1):
        md_lines.append(f"{idx}. {step}")

    md_lines.extend(
        [
            "",
            "**Expected Verdict JSON Schema:**",
            "```json",
            json.dumps(subagent_instructions["expected_verdict_schema"], indent=2),
            "```",
            "",
        ]
    )
    markdown_text = "\n".join(md_lines)
    packet["markdown"] = markdown_text

    if out_json is not None:
        jp = Path(out_json)
        jp.parent.mkdir(parents=True, exist_ok=True)
        # Write clean JSON without duplicating the full markdown string if undesired? Keep full packet for self-containment.
        jp.write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")
        packet["out_json"] = str(jp)

    if out_md is not None:
        mp = Path(out_md)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(markdown_text, encoding="utf-8")
        packet["out_md"] = str(mp)

    return to_json_safe(packet)


_BLENDER_SHOP_CYCLES_SCRIPT = r'''
import json, math, os, sys
import bpy, mathutils

argv = sys.argv[sys.argv.index("--") + 1:]
cfg = json.load(open(argv[0], "r", encoding="utf-8"))

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene

bpy.ops.wm.obj_import(filepath=cfg["obj_path"], forward_axis="Y", up_axis="Z")
ob = bpy.context.selected_objects[0]
ob.scale = (0.001, 0.001, 0.001)  # mm -> m
bpy.context.view_layer.objects.active = ob
bpy.ops.object.transform_apply(scale=True)
if ob.data.has_custom_normals:
    bpy.ops.mesh.customdata_custom_splitnormals_clear()
for p in ob.data.polygons:
    p.use_smooth = True
crease_rad = math.radians(float(cfg.get("crease_deg", 35.0)))
if crease_rad > 0.0:
    mod = ob.modifiers.new("EdgeSplit", "EDGE_SPLIT")
    mod.split_angle = crease_rad
    try:
        wn = ob.modifiers.new("WeightedNormal", "WEIGHTED_NORMAL")
        wn.weight = 100
        wn.keep_sharp = True
    except Exception:
        pass
try:
    ob.cycles.shadow_terminator_offset = 0.05
    ob.cycles.shadow_terminator_geometry_offset = 0.1
except Exception:
    pass

mat = bpy.data.materials.new("ShopPlastic")
mat.use_nodes = True
nt = mat.node_tree
bsdf = nt.nodes["Principled BSDF"]
col = cfg.get("color", [0.022, 0.022, 0.025])
is_light = max(float(col[0]), float(col[1]), float(col[2])) > 0.35
base_rgba = (float(col[0]), float(col[1]), float(col[2]), 1.0)
if is_light:
    # Subtle studio ambient occlusion so grooves, bevels, and embossed text stay crisp on white-on-white
    ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
    ao.samples = 16
    ao.inputs["Distance"].default_value = max(0.012, float(cfg.get("radius_m", 0.15)) * 0.09)
    ao.inputs["Color"].default_value = base_rgba
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    mix.blend_type = "MULTIPLY"
    mix.inputs["Factor"].default_value = 0.55
    mix.inputs["A"].default_value = base_rgba
    nt.links.new(ao.outputs["AO"], mix.inputs["B"])
    nt.links.new(mix.outputs["Result"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = float(cfg.get("roughness", 0.36))
else:
    bsdf.inputs["Base Color"].default_value = base_rgba
    bsdf.inputs["Roughness"].default_value = float(cfg.get("roughness", 0.40))
if "Specular IOR Level" in bsdf.inputs:
    bsdf.inputs["Specular IOR Level"].default_value = 0.5
ob.data.materials.clear()
ob.data.materials.append(mat)

world = bpy.data.worlds.new("StudioWorld")
sc.world = world
world.use_nodes = True
bg = world.node_tree.nodes["Background"]
bg.inputs[0].default_value = (1.0, 1.0, 1.0, 1.0)
bg.inputs[1].default_value = 0.05 if is_light else 0.12

center = mathutils.Vector(cfg["center_m"])
radius = max(float(cfg["radius_m"]), 0.01)

def add_area(rel_dir, dist_mult, energy, size_mult):
    d = mathutils.Vector(rel_dir).normalized()
    loc = center + d * (radius * dist_mult)
    L = bpy.data.lights.new("Area", "AREA")
    L.energy = float(energy)
    L.size = radius * float(size_mult)
    o = bpy.data.objects.new("Area", L)
    sc.collection.objects.link(o)
    o.location = loc
    o.rotation_euler = (center - loc).to_track_quat("-Z", "Y").to_euler()

scale_e = max(0.02, (radius / 0.15) ** 2)
if is_light:
    # Balanced directional key/fill/rim rig for bright white plastic on #FFFFFF without clipping
    add_area((0.70, -0.80, 1.10), 3.2, 3.0 * scale_e, 2.8)
    add_area((-0.90, 0.45, 0.55), 3.4, 0.75 * scale_e, 3.8)
    add_area((0.0, 0.90, -0.35), 3.2, 0.45 * scale_e, 3.5)
else:
    add_area((0.65, -0.85, 1.0), 3.2, 9.0 * scale_e, 3.5)
    add_area((-0.9, 0.45, 0.65), 3.4, 4.5 * scale_e, 4.2)
    add_area((0.0, 0.9, -0.4), 3.2, 2.0 * scale_e, 4.0)

sc.render.engine = "CYCLES"
sc.cycles.samples = int(cfg.get("samples", 64))
sc.cycles.use_denoising = True
sc.render.film_transparent = True
sc.view_settings.view_transform = "AgX" if is_light else "Standard"
res_w, res_h = int(cfg["resolution"][0]), int(cfg["resolution"][1])
sc.render.resolution_x = res_w
sc.render.resolution_y = res_h

cam_d = bpy.data.cameras.new("ShopCam")
cam_d.lens = float(cfg.get("lens", 48.0))
cam_d.clip_start = max(1e-4, radius * 0.05)
cam_d.clip_end = max(100.0, radius * 100.0)
cam = bpy.data.objects.new("ShopCam", cam_d)
sc.collection.objects.link(cam)
sc.camera = cam

for v in cfg["views"]:
    eye = mathutils.Vector(v["eye_m"])
    tgt = mathutils.Vector(v["target_m"])
    cam.location = eye
    cam.rotation_euler = (tgt - eye).to_track_quat("-Z", "Y").to_euler()
    sc.render.filepath = v["out_png"]
    bpy.ops.render.render(write_still=True)
'''


def material_color_rgb(name: str | None, *, cycles: bool = False) -> tuple[float, float, float]:
    """Map a spec material color name (e.g. 'white', 'black', 'red') to studio/Cycles linear RGB."""
    key = (name or "").strip().lower()
    if cycles:
        table = {
            "white": (0.72, 0.72, 0.70),
            "off-white": (0.68, 0.67, 0.63),
            "cream": (0.70, 0.66, 0.56),
            "black": (0.022, 0.022, 0.025),
            "grey": (0.28, 0.29, 0.31),
            "gray": (0.28, 0.29, 0.31),
            "silver": (0.50, 0.51, 0.53),
            "red": (0.52, 0.035, 0.035),
            "blue": (0.04, 0.14, 0.52),
            "yellow": (0.72, 0.55, 0.04),
            "orange": (0.72, 0.20, 0.03),
            "green": (0.04, 0.32, 0.08),
        }
        return table.get(key, (0.022, 0.022, 0.025))
    table = {
        "white": (0.85, 0.85, 0.83),
        "off-white": (0.82, 0.81, 0.78),
        "cream": (0.84, 0.80, 0.72),
        "black": (0.16, 0.16, 0.17),
        "grey": (0.52, 0.53, 0.55),
        "gray": (0.52, 0.53, 0.55),
        "silver": (0.72, 0.73, 0.75),
        "red": (0.72, 0.16, 0.16),
        "blue": (0.18, 0.34, 0.72),
        "yellow": (0.86, 0.74, 0.18),
        "orange": (0.86, 0.42, 0.14),
        "green": (0.18, 0.52, 0.24),
    }
    return table.get(key, DEFAULT_STUDIO_COLOR)


def _trim_and_pad_white_bg(rgba_img: Image.Image, target_w: int, target_h: int, pad_frac: float = 0.08) -> Image.Image:
    """Alpha-composite onto pure white and auto-frame with crisp shop-card margins."""
    rgba = rgba_img.convert("RGBA")
    alpha = np.asarray(rgba)[:, :, 3]
    ys, xs = np.where(alpha > 8)
    if len(xs) > 0 and len(ys) > 0:
        crop = rgba.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
    else:
        crop = rgba
    cw, ch = crop.size
    inner_w = max(1, int(round(target_w * (1.0 - 2.0 * pad_frac))))
    inner_h = max(1, int(round(target_h * (1.0 - 2.0 * pad_frac))))
    scale = min(inner_w / max(cw, 1), inner_h / max(ch, 1))
    nw = max(1, int(round(cw * scale)))
    nh = max(1, int(round(ch * scale)))
    resized = crop.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (target_w, target_h), (255, 255, 255, 255))
    canvas.alpha_composite(resized, ((target_w - nw) // 2, (target_h - nh) // 2))
    return canvas.convert("RGB")


def render_shop_preview(
    path_or_mesh: str | Path | trimesh.Trimesh,
    out_png: str | Path,
    views: Sequence[str] = ("hero",),
    resolution: tuple[int, int] = (1400, 1400),
    color: tuple[float, float, float] = (0.022, 0.022, 0.025),
    roughness: float = 0.40,
    samples: int = 64,
    backend: str = "auto",
    blender_bin: str | Path = DEFAULT_BLENDER_BIN,
) -> dict[str, Any]:
    """Render a clean pure-white-background studio product preview PNG (auto-framed for shop listings).

    Uses headless Blender Cycles with transparent film composited onto `#FFFFFF` and tight auto-crop
    padding so parts fill the product card cleanly; falls back to the pure-Python raycaster when
    Blender is unavailable or `backend='raycast'`.
    """
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    if len(mesh.faces) == 0:
        raise ValueError("Cannot render shop preview of an empty mesh.")

    view_list = [str(v).strip().lower() for v in views if str(v).strip()] or ["hero"]
    res_w, res_h = int(resolution[0]), int(resolution[1])
    out_p = Path(out_png)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    center = 0.5 * (mesh.bounds[0] + mesh.bounds[1])
    radius = max(0.5 * float(np.linalg.norm(mesh.extents)), 1.0)
    use_blender = backend != "raycast" and _resolve_blender_bin(blender_bin) is not None
    backend_used = "raycast"
    fallback_reason: str | None = None
    tile_imgs: list[Image.Image] = []

    if use_blender:
        resolved_bin = _resolve_blender_bin(blender_bin)
        assert resolved_bin is not None
        try:
            with tempfile.TemporaryDirectory(prefix="meshkit_shop_") as td:
                td_p = Path(td)
                obj_p = td_p / "part.obj"
                mesh.export(str(obj_p), file_type="obj", include_normals=False)
                dist_mm = radius * 3.1
                v_specs = []
                for idx, vn in enumerate(view_list):
                    dvec = np.asarray(_CANONICAL_VIEW_DIRS.get(vn, _CANONICAL_VIEW_DIRS["hero"]), dtype=np.float64)
                    dvec = dvec / np.linalg.norm(dvec)
                    eye_mm = center + dvec * dist_mm
                    v_specs.append(
                        {
                            "name": vn,
                            "eye_m": (eye_mm * 0.001).tolist(),
                            "target_m": (center * 0.001).tolist(),
                            "out_png": str(td_p / f"v_{idx}.png"),
                        }
                    )
                cfg = {
                    "obj_path": str(obj_p),
                    "center_m": (center * 0.001).tolist(),
                    "radius_m": float(radius * 0.001),
                    "color": [float(c) for c in color],
                    "roughness": float(roughness),
                    "samples": int(samples),
                    "resolution": [res_w, res_h],
                    "views": v_specs,
                }
                cfg_p = td_p / "cfg.json"
                scr_p = td_p / "shop_cycles.py"
                cfg_p.write_text(json.dumps(cfg), encoding="utf-8")
                scr_p.write_text(_BLENDER_SHOP_CYCLES_SCRIPT, encoding="utf-8")
                proc = subprocess.run(
                    [resolved_bin, "--background", "--factory-startup", "--python", str(scr_p), "--", str(cfg_p)],
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
                if proc.returncode == 0 and all(Path(vs["out_png"]).is_file() for vs in v_specs):
                    for vs in v_specs:
                        with Image.open(vs["out_png"]) as im:
                            tile_imgs.append(_trim_and_pad_white_bg(im, res_w, res_h, pad_frac=0.08))
                    backend_used = "blender_cycles"
                else:
                    fallback_reason = f"Blender Cycles rc={proc.returncode}"
        except Exception as exc:
            fallback_reason = f"Blender Cycles exception: {exc}"

    if not tile_imgs:
        # Pure-Python white-background raycast studio fallback
        shaded, is_smooth = _prepare_shaded_mesh(mesh, crease_deg=35.0)
        rc_col = (max(0.16, float(color[0])), max(0.16, float(color[1])), max(0.17, float(color[2])))
        for vn in view_list:
            dvec = np.asarray(_CANONICAL_VIEW_DIRS.get(vn, _CANONICAL_VIEW_DIRS["hero"]), dtype=np.float64)
            dvec = dvec / np.linalg.norm(dvec)
            eye = center + dvec * (radius * 2.8)
            rgb_arr = _render_raycast_scene(
                [(shaded, rc_col, is_smooth)],
                eye=eye,
                target=center,
                width=res_w,
                height=res_h,
                fov_deg=34.0,
                ss=2,
                floor_z=None,
                bg_top=(1.0, 1.0, 1.0),
                bg_bottom=(1.0, 1.0, 1.0),
            )
            tile_imgs.append(Image.fromarray(rgb_arr, mode="RGB"))
        backend_used = "raycast_fallback" if use_blender else "raycast"

    if len(tile_imgs) == 1:
        final_img = tile_imgs[0]
    else:
        final_img = Image.new("RGB", (res_w * len(tile_imgs), res_h), (255, 255, 255))
        for idx, ti in enumerate(tile_imgs):
            final_img.paste(ti, (idx * res_w, 0))

    final_img.save(out_p, optimize=True)
    return to_json_safe(
        {
            "out_png": str(out_p),
            "backend_used": backend_used,
            "fallback_reason": fallback_reason,
            "views": view_list,
            "size_px": list(final_img.size),
        }
    )


__all__ = [
    "DEFAULT_BLENDER_BIN",
    "DEFAULT_MODEL_COLOR",
    "DEFAULT_REF_COLOR",
    "DEFAULT_STUDIO_COLOR",
    "STANDARD7_VIEWS",
    "build_visual_judge_packet",
    "render_blender_views",
    "render_closeup_sheet",
    "render_comparison_sheet",
    "render_inspection_sheet",
    "render_product_studio",
    "render_raycast_tile",
    "render_shop_preview",
]
