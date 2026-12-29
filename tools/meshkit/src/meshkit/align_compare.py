# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scan normalization, floor artifact detection, leveling, trimmed ICP, deviation audits, cross-sections, and surface fitting."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Sequence
import json
import math

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image
from scipy.ndimage import binary_erosion
from scipy.optimize import minimize_scalar
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components as _csgraph_connected_components
from scipy.spatial import cKDTree
import trimesh

try:
    import igl
except ImportError:  # pragma: no cover - igl is installed in the project venv
    igl = None

from meshkit.io_utils import (
    _detect_companions,
    face_components,
    load_trimesh,
    weld_by_position,
    raycast_first_hit,
    to_json_safe,
)

__all__ = [
    "normalize_scan_units",
    "clean_scan_debris",
    "detect_scan_floor_artifacts",
    "level_and_orient_scan",
    "align_trimmed_icp",
    "surface_deviation_audit",
    "symmetry_deviation_audit",
    "plot_cross_sections",
    "raycast_surface_and_fit_poly",
    "eval_poly_2d",
]

_AXIS_MAP = {"x": 0, "y": 1, "z": 2}
_AXIS_LABELS = ("X", "Y", "Z")
_MAX_CONFIDENCE_JSON_BYTES = 16 * 1024 * 1024
_SEMANTIC_REGIONS: tuple[str, ...] = ("front", "back", "left", "right", "top", "bottom")
_SEMANTIC_REGION_DIRS = np.array(
    [
        [0.0, -1.0, 0.0],
        [0.0, 1.0, 0.0],
        [-1.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0],
        [0.0, 0.0, -1.0],
    ],
    dtype=np.float64,
)


def _parse_axis(axis: str) -> int:
    key = str(axis).strip().lower()
    if key not in _AXIS_MAP:
        raise ValueError(f"Invalid axis '{axis}'; expected one of 'x', 'y', 'z'.")
    return _AXIS_MAP[key]


def _rotation_matrix_between_vectors(v_from: np.ndarray, v_to: np.ndarray) -> np.ndarray:
    """Return 3x3 minimum-angle rotation matrix mapping unit vector v_from to unit vector v_to."""
    a = np.asarray(v_from, dtype=np.float64)
    b = np.asarray(v_to, dtype=np.float64)
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na < 1e-12 or nb < 1e-12:
        return np.eye(3, dtype=np.float64)
    a /= na
    b /= nb

    dot = float(np.clip(np.dot(a, b), -1.0, 1.0))
    if dot > 1.0 - 1e-12:
        return np.eye(3, dtype=np.float64)
    if dot < -1.0 + 1e-12:
        # 180-degree rotation around any axis orthogonal to a
        ortho = np.array([1.0, 0.0, 0.0], dtype=np.float64)
        if abs(a[0]) > 0.9:
            ortho = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        axis = np.cross(a, ortho)
        axis /= np.linalg.norm(axis)
        return trimesh.transformations.rotation_matrix(math.pi, axis)[:3, :3]

    cross = np.cross(a, b)
    s = float(np.linalg.norm(cross))
    axis = cross / s
    angle = math.atan2(s, dot)
    return trimesh.transformations.rotation_matrix(angle, axis)[:3, :3]


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    """Compute weighted median of 1D values with non-negative weights."""
    v = np.asarray(values, dtype=np.float64).ravel()
    w = np.asarray(weights, dtype=np.float64).ravel()
    if v.size == 0:
        return 0.0
    order = np.argsort(v)
    v_s = v[order]
    w_s = np.maximum(w[order], 0.0)
    total = float(w_s.sum())
    if total <= 0.0:
        return float(np.median(v_s))
    cdf = np.cumsum(w_s) / total
    idx = int(np.searchsorted(cdf, 0.5))
    idx = min(idx, v_s.size - 1)
    return float(v_s[idx])


def component_summary(mesh: trimesh.Trimesh) -> dict[str, Any]:
    """Per-component area share and largest-first order, computed from face labels (no submesh copies)."""
    count, labels = face_components(mesh)
    areas = np.bincount(labels, weights=mesh.area_faces, minlength=count)
    return {
        "labels": labels,
        "area_fraction": areas / max(float(areas.sum()), 1e-12),
        "order": np.argsort(-areas, kind="stable"),
    }


def normalize_scan_units(
    mesh: trimesh.Trimesh | str | Path,
    scale: float | None = None,
    auto: bool = True,
) -> tuple[trimesh.Trimesh, float, str]:
    """Normalize a scan mesh to millimeters.

    Args:
        mesh: A `trimesh.Trimesh` instance or path loadable by `load_trimesh`.
        scale: Explicit scale multiplier. Takes precedence over `auto`.
        auto: When True and `scale is None`, scales meter-sized meshes
            (`0.02 < max_extent < 2.0`) by `1000.0` (`reason="auto_m_to_mm"`).

    Returns:
        `(scaled_mesh, applied_scale, reason)`.
    """
    m = load_trimesh(mesh, process=False, merge_vertices=True)
    if scale is not None:
        applied_scale = float(scale)
        if applied_scale <= 0.0 or not math.isfinite(applied_scale):
            raise ValueError(f"scale must be a positive finite number, got {scale!r}")
        reason = "explicit"
    elif auto:
        max_ext = float(np.max(m.extents)) if len(m.vertices) > 0 else 0.0
        if 0.02 < max_ext < 2.0:
            applied_scale = 1000.0
            reason = "auto_m_to_mm"
        else:
            applied_scale = 1.0
            reason = "already_mm"
    else:
        applied_scale = 1.0
        reason = "unchanged"

    if applied_scale != 1.0:
        m.apply_scale(applied_scale)

    return m, float(applied_scale), reason


def _sample_uv_colors(
    raw_mesh: trimesh.Trimesh,
    tex_image: Image.Image,
    face_mask: np.ndarray,
) -> np.ndarray | None:
    """Return mean RGB color (0..255) over masked faces using mesh UV coordinates."""
    if not np.any(face_mask):
        return None
    uv = getattr(raw_mesh.visual, "uv", None)
    if uv is None:
        return None
    uv_arr = np.asarray(uv, dtype=np.float64)
    if uv_arr.ndim != 2 or uv_arr.shape[1] < 2 or len(uv_arr) != len(raw_mesh.vertices):
        return None

    # Keep the texture as uint8: a float64 copy of an 8k texture alone is 1.5 GB.
    img_rgb = np.asarray(tex_image.convert("RGB"), dtype=np.uint8)
    h, w, _ = img_rgb.shape
    if h == 0 or w == 0:
        return None

    faces = raw_mesh.faces[face_mask]
    # Use centroid UV of each face
    face_uv = uv_arr[faces].mean(axis=1)
    u = np.mod(face_uv[:, 0], 1.0)
    v = 1.0 - np.mod(face_uv[:, 1], 1.0)
    px = np.clip(np.round(u * (w - 1)).astype(np.int64), 0, w - 1)
    py = np.clip(np.round(v * (h - 1)).astype(np.int64), 0, h - 1)
    return img_rgb[py, px].astype(np.float64).mean(axis=0)


def detect_scan_floor_artifacts(
    obj_path_or_mesh: str | Path | trimesh.Trimesh,
    z_band_mm: float = 8.0,
    normal_z_min: float = 0.85,
) -> dict[str, Any]:
    """Detect planar floor/table/carpet scan sheets near z_min.

    Inspects faces whose centroid lies within `[z_min, z_min + z_band_mm]` and whose
    `|face_normal.z| >= normal_z_min`. When a file path with companion texture(s) and
    UV coordinates is passed, also evaluates UV texture color contrast between the
    floor band and upper body without ever failing if textures/UVs are missing.
    """
    src_path: Path | None = None
    if not isinstance(obj_path_or_mesh, trimesh.Trimesh):
        src_path = Path(obj_path_or_mesh)

    # Keep unmerged mesh for optional UV inspection so vertex-UV mapping stays intact
    raw_mesh = (
        obj_path_or_mesh
        if isinstance(obj_path_or_mesh, trimesh.Trimesh)
        else load_trimesh(obj_path_or_mesh, process=False, merge_vertices=False)
    )
    mesh = load_trimesh(raw_mesh, process=False, merge_vertices=True)

    if len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        return to_json_safe(
            {
                "has_floor_sheet": False,
                "floor_area_mm2": 0.0,
                "total_area_mm2": 0.0,
                "floor_area_fraction": 0.0,
                "upward_floor_area_mm2": 0.0,
                "upward_floor_area_fraction": 0.0,
                "floor_face_count": 0,
                "floor_xy_extents_mm": [0.0, 0.0],
                "floor_xy_coverage": 0.0,
                "xy_overhang_ratio": 1.0,
                "has_xy_overhang": False,
                "z_min_mm": 0.0,
                "band_max_z_mm": float(z_band_mm),
                "floor_z_p95_mm": 0.0,
                "recommended_trim_z_mm": None,
                "texture_checked": False,
                "floor_mean_rgb": None,
                "upper_mean_rgb": None,
                "color_delta_rgb": None,
                "color_contrast_note": None,
            }
        )

    centroids = mesh.triangles_center
    normals = mesh.face_normals
    areas = mesh.area_faces

    z_min = float(mesh.bounds[0, 2])
    band_max_z = z_min + float(z_band_mm)

    in_band = centroids[:, 2] <= band_max_z
    planar_mask = in_band & (np.abs(normals[:, 2]) >= float(normal_z_min))
    upward_mask = in_band & (normals[:, 2] >= float(normal_z_min))
    upper_mask = centroids[:, 2] > band_max_z

    total_area_mm2 = float(areas.sum())
    floor_area_mm2 = float(areas[planar_mask].sum())
    upward_area_mm2 = float(areas[upward_mask].sum())
    floor_area_fraction = float(floor_area_mm2 / total_area_mm2) if total_area_mm2 > 0.0 else 0.0
    upward_area_fraction = float(upward_area_mm2 / total_area_mm2) if total_area_mm2 > 0.0 else 0.0
    floor_face_count = int(planar_mask.sum())

    mesh_xy_ext = np.asarray(mesh.extents[:2], dtype=np.float64)
    mesh_xy_bbox_area = float(mesh_xy_ext[0] * mesh_xy_ext[1])

    if floor_face_count > 0:
        floor_v = mesh.vertices[np.unique(mesh.faces[planar_mask])]
        floor_xy_ext = floor_v[:, :2].max(axis=0) - floor_v[:, :2].min(axis=0)
        floor_xy_bbox_area = float(floor_xy_ext[0] * floor_xy_ext[1])
        floor_xy_coverage = float(floor_xy_bbox_area / mesh_xy_bbox_area) if mesh_xy_bbox_area > 0.0 else 0.0
        floor_z_p95 = float(np.quantile(centroids[planar_mask, 2], 0.95))
    else:
        floor_xy_ext = np.zeros(2, dtype=np.float64)
        floor_xy_coverage = 0.0
        floor_z_p95 = z_min

    if floor_face_count > 0 and np.any(upper_mask):
        upper_v = mesh.vertices[np.unique(mesh.faces[upper_mask])]
        upper_xy_ext = upper_v[:, :2].max(axis=0) - upper_v[:, :2].min(axis=0)
        overhang_x = float(floor_xy_ext[0] / max(float(upper_xy_ext[0]), 1e-6))
        overhang_y = float(floor_xy_ext[1] / max(float(upper_xy_ext[1]), 1e-6))
        xy_overhang_ratio = max(overhang_x, overhang_y)
        has_xy_overhang = bool(xy_overhang_ratio > 1.05)
    else:
        xy_overhang_ratio = 1.0
        has_xy_overhang = False

    # Optional UV texture color contrast check
    texture_checked = False
    floor_mean_rgb: list[float] | None = None
    upper_mean_rgb: list[float] | None = None
    color_delta_rgb: float | None = None
    color_contrast_note: str | None = None

    try:
        tex_img: Image.Image | None = None
        if src_path is not None:
            tex_files = _detect_companions(src_path)["textures"]
            if tex_files:
                tex_img = Image.open(tex_files[0])
        if tex_img is None:
            mat = getattr(raw_mesh.visual, "material", None)
            mat_img = getattr(mat, "image", None)
            if isinstance(mat_img, Image.Image):
                tex_img = mat_img

        if tex_img is not None and len(raw_mesh.faces) == len(mesh.faces):
            # Recompute planar/upper masks on raw_mesh so indices match verbatim
            raw_c = raw_mesh.triangles_center
            raw_n = raw_mesh.face_normals
            raw_in = raw_c[:, 2] <= band_max_z
            raw_planar = raw_in & (np.abs(raw_n[:, 2]) >= float(normal_z_min))
            raw_upper = raw_c[:, 2] > band_max_z
            rgb_floor = _sample_uv_colors(raw_mesh, tex_img, raw_planar)
            rgb_upper = _sample_uv_colors(raw_mesh, tex_img, raw_upper)
            if rgb_floor is not None and rgb_upper is not None:
                texture_checked = True
                floor_mean_rgb = [round(float(c), 2) for c in rgb_floor]
                upper_mean_rgb = [round(float(c), 2) for c in rgb_upper]
                color_delta_rgb = float(np.linalg.norm(rgb_floor - rgb_upper))
                if color_delta_rgb >= 45.0:
                    color_contrast_note = (
                        f"Strong color contrast between bottom band and upper body "
                        f"(delta RGB={color_delta_rgb:.1f}), consistent with a table/floor/carpet sheet."
                    )
                else:
                    color_contrast_note = (
                        f"Low color contrast between bottom band and upper body "
                        f"(delta RGB={color_delta_rgb:.1f}); floor vs part colors are similar."
                    )
    except Exception:
        texture_checked = False
        floor_mean_rgb = None
        upper_mean_rgb = None
        color_delta_rgb = None
        color_contrast_note = None

    # A watertight CAD solid's own bottom face points strictly -Z and matches upper XY extents.
    # A scan floor artifact either overhangs the upper body, contains upward-facing (+Z) sheet
    # faces near z_min, dominates an open/non-watertight scan bottom, or has strong UV color contrast.
    high_color_contrast = bool(texture_checked and color_delta_rgb is not None and color_delta_rgb >= 45.0)
    has_floor_sheet = bool(
        floor_area_fraction >= 0.04
        and (
            has_xy_overhang
            or upward_area_fraction >= 0.03
            or floor_area_fraction >= 0.50
            or (not mesh.is_watertight and floor_area_fraction >= 0.15)
            or high_color_contrast
        )
    )

    recommended_trim_z_mm: float | None = None
    if has_floor_sheet and floor_face_count > 0:
        recommended_trim_z_mm = float(min(floor_z_p95 + 1.0, band_max_z + 1.0))

    return to_json_safe(
        {
            "has_floor_sheet": has_floor_sheet,
            "floor_area_mm2": floor_area_mm2,
            "total_area_mm2": total_area_mm2,
            "floor_area_fraction": floor_area_fraction,
            "upward_floor_area_mm2": upward_area_mm2,
            "upward_floor_area_fraction": upward_area_fraction,
            "floor_face_count": floor_face_count,
            "floor_xy_extents_mm": floor_xy_ext.tolist(),
            "floor_xy_coverage": floor_xy_coverage,
            "xy_overhang_ratio": xy_overhang_ratio,
            "has_xy_overhang": has_xy_overhang,
            "z_min_mm": z_min,
            "band_max_z_mm": band_max_z,
            "floor_z_p95_mm": floor_z_p95,
            "recommended_trim_z_mm": recommended_trim_z_mm,
            "texture_checked": texture_checked,
            "floor_mean_rgb": floor_mean_rgb,
            "upper_mean_rgb": upper_mean_rgb,
            "color_delta_rgb": color_delta_rgb,
            "color_contrast_note": color_contrast_note,
        }
    )


def _select_base_faces(
    mesh: trimesh.Trimesh,
    bottom_band_mm: float,
    bottom_normal_cos: float,
) -> tuple[np.ndarray, float]:
    """Select downward-facing base faces near z_min, relaxing cosine threshold if initial tilt is steep."""
    fc = mesh.triangles_center
    fn = mesh.face_normals
    zmin = float(mesh.bounds[0, 2])
    in_band = fc[:, 2] < (zmin + float(bottom_band_mm))

    thresholds = [float(bottom_normal_cos)]
    for fallback in (0.75, 0.55, 0.35):
        if fallback < thresholds[-1]:
            thresholds.append(fallback)

    for thresh in thresholds:
        mask = in_band & (fn[:, 2] < -thresh)
        if int(mask.sum()) >= 2:
            return _restrict_to_lowest_plane(mesh, mask), thresh

    # Final fallback: any face in the bottom band with downward normal
    mask = in_band & (fn[:, 2] < -0.05)
    return _restrict_to_lowest_plane(mesh, mask), 0.05


def _restrict_to_lowest_plane(mesh: trimesh.Trimesh, mask: np.ndarray) -> np.ndarray:
    """Keep only candidate base faces lying on the lowest downward-facing plane.

    A wide bottom band can also capture stepped undersides (ledges, ribs, overlapping shells)
    that are parallel to the true base but sit higher. Fitting one SVD plane through several
    stacked parallel planes produces a spurious tilt, so candidates are projected onto their
    area-weighted mean normal and only those within `plane_tol` of the lowest plane are kept.
    """
    idx = np.flatnonzero(mask)
    if idx.size < 2:
        return mask
    areas = np.maximum(mesh.area_faces[idx], 1e-12)
    n0 = (mesh.face_normals[idx] * areas[:, None]).sum(axis=0)
    norm = float(np.linalg.norm(n0))
    if norm < 1e-12:
        return mask
    n0 /= norm  # points downward; larger projection == lower along the base normal
    depth = mesh.triangles_center[idx] @ n0
    plane_tol = max(1.0, 0.015 * float(np.max(mesh.extents)))

    # Split candidates into depth clusters separated by gaps > plane_tol, lowest first, and take
    # the lowest cluster that carries meaningful area (tiny below-floor scan noise is skipped).
    order = np.argsort(-depth)
    breaks = np.flatnonzero(np.abs(np.diff(depth[order])) > plane_tol) + 1
    clusters = np.split(order, breaks)
    total_area = float(areas.sum())
    chosen = clusters[0]
    for cl in clusters:
        if float(areas[cl].sum()) >= 0.05 * total_area and cl.size >= 2:
            chosen = cl
            break
    keep = np.zeros(idx.size, dtype=bool)
    keep[chosen] = True
    if int(keep.sum()) < 2:
        return mask
    out = np.zeros_like(mask)
    out[idx[keep]] = True
    return out


def _fit_plane_normal_svd(mesh: trimesh.Trimesh, face_mask: np.ndarray, trim_outliers: bool = False) -> np.ndarray | None:
    """Area-weighted SVD plane fit over selected face vertices, returning downward-oriented unit normal."""
    idx = np.flatnonzero(face_mask)
    if idx.size == 0:
        return None

    tris = mesh.triangles[idx]  # (K, 3, 3)
    areas = np.maximum(mesh.area_faces[idx], 1e-12)
    pts = tris.reshape(-1, 3)
    w = np.repeat(areas / 3.0, 3)

    def _svd_step(p: np.ndarray, weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        w_sum = float(weights.sum())
        c = (p * weights[:, None]).sum(axis=0) / w_sum
        centered = (p - c) * np.sqrt(weights)[:, None]
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        n = vh[-1].astype(np.float64)
        n /= max(float(np.linalg.norm(n)), 1e-12)
        if n[2] > 0.0:
            n = -n
        return c, n

    centroid, normal = _svd_step(pts, w)

    if trim_outliers and idx.size >= 30:
        dists = np.abs((pts - centroid) @ normal)
        q90 = float(np.quantile(dists, 0.90))
        if q90 > 1e-4:
            keep = dists <= q90
            if int(keep.sum()) >= 9:
                _, normal = _svd_step(pts[keep], w[keep])

    return normal


def _estimate_bilateral_yaw_and_x_center(
    mesh: trimesh.Trimesh,
    samples: int = 4000,
    seed: int = 42,
) -> tuple[float, float]:
    """Estimate residual yaw (radians) aligning bilateral symmetry plane to X=const and optimal X center.

    Rotating the mesh around Z by `-yaw_rad` aligns its bilateral symmetry plane parallel to the Y-Z plane.
    """
    pts, _ = trimesh.sample.sample_surface(mesh, int(samples), seed=int(seed))
    xy_center = pts[:, :2].mean(axis=0)
    pts_c = pts.copy()
    pts_c[:, :2] -= xy_center

    def sym_error(theta_rad: float) -> float:
        c = math.cos(-theta_rad)
        s = math.sin(-theta_rad)
        x_r = c * pts_c[:, 0] - s * pts_c[:, 1]
        y_r = s * pts_c[:, 0] + c * pts_c[:, 1]
        z_r = pts_c[:, 2]
        rot = np.column_stack([x_r, y_r, z_r])
        refl = np.column_stack([-x_r, y_r, z_r])
        tree = cKDTree(rot)
        d, _ = tree.query(refl, workers=-1)
        return float(np.mean(d))

    # Candidate angles: uniform grid over [-90, 90) degrees + 2D PCA principal axes
    grid_deg = list(np.linspace(-90.0, 90.0, 36, endpoint=False))
    cov = np.cov(pts_c[:, :2].T)
    eigvals, eigvecs = np.linalg.eigh(cov)
    for k in range(2):
        ang = math.degrees(math.atan2(eigvecs[1, k], eigvecs[0, k]))
        # Wrap to [-90, 90)
        while ang >= 90.0:
            ang -= 180.0
        while ang < -90.0:
            ang += 180.0
        grid_deg.append(ang)

    # Evaluate coarse candidates
    scored: list[tuple[float, float]] = []
    for deg in grid_deg:
        rad = math.radians(deg)
        scored.append((sym_error(rad), deg))

    min_err = min(err for err, _ in scored)
    ext_scale = float(max(np.linalg.norm(mesh.extents[:2]), 1.0))
    # Coarse shortlist: anything plausibly near a symmetry axis (generous, so the true axis is never dropped).
    coarse_tol = max(0.015 * ext_scale, 0.25)
    near_coarse = [deg for err, deg in scored if err <= min_err + coarse_tol]

    # Refine every shortlisted candidate BEFORE tie-breaking. Tie-breaking on the coarse 5-deg grid
    # let a neighbouring grid angle (e.g. 10 deg for a true 14 deg yaw) win simply for being closer
    # to 0, after which the +/-6 deg refinement could not reach the true optimum.
    half_win = math.radians(6.0)
    edge_tol = math.radians(0.05)

    def _refine(center_rad: float) -> tuple[float, float, bool]:
        """Bounded refinement that re-centres while the optimum sits on the window edge.

        A result on the bound is a clamp, not a minimum (seen on a real scan: 5.997 of 9 deg removed).
        """
        c = center_rad
        for _ in range(6):
            lo, hi = c - half_win, c + half_win
            r = minimize_scalar(sym_error, bounds=(lo, hi), method="bounded", options={"xatol": 1e-4})
            x = float(r.x)
            if min(x - lo, hi - x) > edge_tol:
                return float(r.fun), x, True
            c = x
        return float(r.fun), x, False

    refined_all = [_refine(math.radians(deg0)) for deg0 in near_coarse]
    # Prefer interior (converged) minima; keep clamped ones only if nothing converged.
    refined = [(e, x) for e, x, ok in refined_all if ok] or [(e, x) for e, x, _ in refined_all]

    # If distinct axes are genuinely equivalent after refinement (e.g. a symmetric box at 0/90 deg),
    # prefer the one closest to 0 so only residual yaw is removed instead of spinning 90 deg.
    min_ref = min(err for err, _ in refined)
    tie_tol = 0.10 * min_ref + 0.05
    near_ref = [rad for err, rad in refined if err <= min_ref + tie_tol]
    best_yaw_rad = float(min(near_ref, key=lambda r: abs(r)))

    # Rotate points by -best_yaw_rad (about origin) and find optimal X symmetry center
    c = math.cos(-best_yaw_rad)
    s = math.sin(-best_yaw_rad)
    rot_full = np.column_stack(
        [
            c * pts[:, 0] - s * pts[:, 1],
            s * pts[:, 0] + c * pts[:, 1],
            pts[:, 2],
        ]
    )
    tree_rot = cKDTree(rot_full)
    x_mean = float(rot_full[:, 0].mean())
    x_span = float(rot_full[:, 0].max() - rot_full[:, 0].min())
    search_half = max(0.15 * x_span, 1.0)

    def x_sym_error(x0: float) -> float:
        refl = rot_full.copy()
        refl[:, 0] = 2.0 * x0 - refl[:, 0]
        d, _ = tree_rot.query(refl, workers=-1)
        return float(np.mean(d))

    res_x = minimize_scalar(
        x_sym_error,
        bounds=(x_mean - search_half, x_mean + search_half),
        method="bounded",
        options={"xatol": 1e-4},
    )
    best_x_center = float(res_x.x)
    return best_yaw_rad, best_x_center


def level_and_orient_scan(
    mesh: trimesh.Trimesh | str | Path,
    bottom_band_mm: float = 30.0,
    bottom_normal_cos: float = 0.9,
    align_symmetry_x: bool = True,
    set_z_zero: bool = True,
) -> tuple[trimesh.Trimesh, np.ndarray, dict[str, Any]]:
    """Level a scanned mesh via iterative SVD base-plane fit, remove bilateral yaw, and set Z=0.

    Returns:
        `(leveled_mesh, transform_4x4, report_dict)`.
    """
    work = load_trimesh(mesh, process=False, merge_vertices=True)
    T_total = np.eye(4, dtype=np.float64)
    R_tilt_total = np.eye(3, dtype=np.float64)

    target_down = np.array([0.0, 0.0, -1.0], dtype=np.float64)
    used_cos_thresh = float(bottom_normal_cos)
    base_face_count = 0

    # 3 iterative SVD plane fits on downward-facing base faces
    for it in range(3):
        mask, used_cos_thresh = _select_base_faces(work, bottom_band_mm, bottom_normal_cos)
        base_face_count = int(mask.sum())
        if base_face_count == 0:
            break
        normal = _fit_plane_normal_svd(work, mask, trim_outliers=(it > 0))
        if normal is None:
            break
        R_step = _rotation_matrix_between_vectors(normal, target_down)
        T_step = np.eye(4, dtype=np.float64)
        T_step[:3, :3] = R_step
        work.apply_transform(T_step)
        T_total = T_step @ T_total
        R_tilt_total = R_step @ R_tilt_total

    tilt_deg_removed = float(math.degrees(math.acos(float(np.clip(R_tilt_total[2, 2], -1.0, 1.0)))))

    # Measure base plane residual p95 after leveling
    mask_after, _ = _select_base_faces(work, bottom_band_mm, bottom_normal_cos)
    base_face_count = int(mask_after.sum())
    if base_face_count > 0:
        base_zs = work.triangles[mask_after][:, :, 2].ravel()
        base_w = np.repeat(np.maximum(work.area_faces[mask_after], 1e-12) / 3.0, 3)
        z_base = _weighted_median(base_zs, base_w)
        residual_p95_mm = float(np.quantile(np.abs(base_zs - z_base), 0.95))
    else:
        z_base = float(work.bounds[0, 2]) if len(work.vertices) > 0 else 0.0
        residual_p95_mm = 0.0

    # Bilateral yaw removal & X=0 centering
    yaw_deg_removed = 0.0
    x_shift_mm = 0.0
    if align_symmetry_x and len(work.faces) > 0:
        yaw_rad, x_center = _estimate_bilateral_yaw_and_x_center(work)
        yaw_deg_removed = float(math.degrees(yaw_rad))
        T_yaw = trimesh.transformations.rotation_matrix(-yaw_rad, [0.0, 0.0, 1.0])
        T_x = np.eye(4, dtype=np.float64)
        T_x[0, 3] = -x_center
        x_shift_mm = float(-x_center)
        T_sym = T_x @ T_yaw
        work.apply_transform(T_sym)
        T_total = T_sym @ T_total

    # Translate Z so leveled base plane sits cleanly at Z=0
    z_shift_mm = 0.0
    if set_z_zero and len(work.vertices) > 0:
        # Pure Z rotation and X translation preserve Z coordinates identically
        T_z = np.eye(4, dtype=np.float64)
        T_z[2, 3] = -z_base
        z_shift_mm = float(-z_base)
        work.apply_transform(T_z)
        T_total = T_z @ T_total

    report = to_json_safe(
        {
            "tilt_deg_removed": tilt_deg_removed,
            "residual_p95_mm": residual_p95_mm,
            "yaw_deg_removed": yaw_deg_removed,
            "x_shift_mm": x_shift_mm,
            "z_shift_mm": z_shift_mm,
            "base_face_count": base_face_count,
            "used_bottom_normal_cos": used_cos_thresh,
            "bounds_after": work.bounds.tolist(),
            "extents_after": work.extents.tolist(),
            "transform": T_total.tolist(),
        }
    )
    return work, T_total, report


def _kabsch_umeyama(
    P: np.ndarray,
    Q: np.ndarray,
    allow_scale: bool = False,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Closed-form rigid (Kabsch) or similarity (Umeyama) alignment mapping P -> Q."""
    mu_p = P.mean(axis=0)
    mu_q = Q.mean(axis=0)
    X = P - mu_p
    Y = Q - mu_q

    n = float(len(P))
    H = (X.T @ Y) / n
    U, S, Vt = np.linalg.svd(H)
    d = float(np.linalg.det(Vt.T @ U.T))
    sign_d = 1.0 if d >= 0.0 else -1.0
    D = np.diag([1.0, 1.0, sign_d])
    R = Vt.T @ D @ U.T

    if allow_scale:
        var_p = float(np.sum(X * X) / n)
        if var_p > 1e-12:
            scale = float(np.sum(S * np.array([1.0, 1.0, sign_d])) / var_p)
            scale = float(np.clip(scale, 0.5, 2.0))
        else:
            scale = 1.0
    else:
        scale = 1.0

    t = mu_q - scale * (R @ mu_p)
    return R, t, scale


def align_trimmed_icp(
    source_mesh: trimesh.Trimesh | str | Path,
    target_mesh: trimesh.Trimesh | str | Path,
    trim_quantile: float = 0.80,
    max_abs_normal_z: float | None = None,
    z_range: tuple[float, float] | None = None,
    normal_cos_min: float | None = 0.65,
    allow_scale: bool = False,
    samples: int = 50000,
    max_iter: int = 80,
    seed: int = 42,
) -> dict[str, Any]:
    """Align `source_mesh` onto `target_mesh` using multi-stage trimmed SVD ICP.

    Performs bounds-center pre-alignment, filters both source and target points by
    `max_abs_normal_z` and `z_range` (with automatic fallback if <100 points survive),
    gates correspondences by `normal_cos_min`, and trims outliers to `trim_quantile`.

    Returns a dict containing `"aligned_mesh"` (live `trimesh.Trimesh` transformed by
    the full 4x4 matrix) plus JSON-safe alignment metrics and transform parameters.
    """
    if not (0.05 <= float(trim_quantile) <= 1.0):
        raise ValueError(f"trim_quantile must be in [0.05, 1.0], got {trim_quantile}")

    src = load_trimesh(source_mesh, process=False, merge_vertices=True)
    tgt = load_trimesh(target_mesh, process=False, merge_vertices=True)

    pts_src_all, fid_src_all = trimesh.sample.sample_surface(src, int(samples), seed=int(seed))
    nrm_src_all = np.asarray(src.face_normals[fid_src_all], dtype=np.float64)
    pts_tgt_all, fid_tgt_all = trimesh.sample.sample_surface(tgt, int(samples), seed=int(seed) + 1)
    nrm_tgt_all = np.asarray(tgt.face_normals[fid_tgt_all], dtype=np.float64)

    # Pre-align source to target via bounding-box center
    src_center = 0.5 * (src.bounds[0] + src.bounds[1])
    tgt_center = 0.5 * (tgt.bounds[0] + tgt.bounds[1])
    t0 = (tgt_center - src_center).astype(np.float64)
    T_init = np.eye(4, dtype=np.float64)
    T_init[:3, 3] = t0

    pts_src_pre = pts_src_all + t0

    def _apply_filters(
        pts: np.ndarray,
        nrm: np.ndarray,
        use_nz: bool,
        use_zr: bool,
    ) -> np.ndarray:
        mask = np.ones(len(pts), dtype=bool)
        if use_nz and max_abs_normal_z is not None:
            mask &= np.abs(nrm[:, 2]) <= float(max_abs_normal_z)
        if use_zr and z_range is not None:
            z_lo, z_hi = float(min(z_range[0], z_range[1])), float(max(z_range[0], z_range[1]))
            mask &= (pts[:, 2] >= z_lo) & (pts[:, 2] <= z_hi)
        return mask

    filter_fallback = False
    filter_fallback_reason: str | None = None

    m_src = _apply_filters(pts_src_pre, nrm_src_all, use_nz=True, use_zr=True)
    m_tgt = _apply_filters(pts_tgt_all, nrm_tgt_all, use_nz=True, use_zr=True)

    if int(m_src.sum()) < 100 or int(m_tgt.sum()) < 100:
        filter_fallback = True
        # Try relaxing z_range first while keeping max_abs_normal_z
        m_src_nz = _apply_filters(pts_src_pre, nrm_src_all, use_nz=True, use_zr=False)
        m_tgt_nz = _apply_filters(pts_tgt_all, nrm_tgt_all, use_nz=True, use_zr=False)
        if max_abs_normal_z is not None and int(m_src_nz.sum()) >= 100 and int(m_tgt_nz.sum()) >= 100:
            m_src, m_tgt = m_src_nz, m_tgt_nz
            filter_fallback_reason = (
                "Relaxed z_range filter because fewer than 100 points remained; kept max_abs_normal_z."
            )
        else:
            m_src = np.ones(len(pts_src_pre), dtype=bool)
            m_tgt = np.ones(len(pts_tgt_all), dtype=bool)
            filter_fallback_reason = (
                "Fell back to unfiltered surface samples because strict filters left fewer than 100 points."
            )

    pts_src = pts_src_pre[m_src]
    nrm_src = nrm_src_all[m_src]
    pts_tgt = pts_tgt_all[m_tgt]
    nrm_tgt = nrm_tgt_all[m_tgt]

    tree_tgt = cKDTree(pts_tgt)

    # Multi-stage ICP: coarse stage (broader quantile) -> fine trimmed stage
    q_fine = float(trim_quantile)
    q_coarse = min(0.95, q_fine + 0.15)
    stage1_max = min(15, max(5, int(max_iter) // 4)) if max_iter >= 10 else 0

    T_icp = np.eye(4, dtype=np.float64)
    total_iters = 0

    stages: list[tuple[int, float, float | None]] = []
    if stage1_max > 0 and q_coarse > q_fine + 1e-6:
        coarse_cos = min(float(normal_cos_min), 0.35) if normal_cos_min is not None else None
        stages.append((stage1_max, q_coarse, coarse_cos))
        stages.append((max(1, int(max_iter) - stage1_max), q_fine, normal_cos_min))
    else:
        stages.append((int(max_iter), q_fine, normal_cos_min))

    for stage_idx, (stage_iters, q_stage, cos_gate) in enumerate(stages):
        is_final_stage = stage_idx == len(stages) - 1
        for _ in range(stage_iters):
            total_iters += 1
            A = T_icp[:3, :3]
            s_cur = float(np.cbrt(max(np.linalg.det(A), 1e-18))) if allow_scale else 1.0
            R_cur = A / s_cur
            t_cur = T_icp[:3, 3]

            P = (pts_src @ A.T) + t_cur
            N_p = nrm_src @ R_cur.T

            dists, nn_idx = tree_tgt.query(P, workers=-1)
            Q = pts_tgt[nn_idx]
            N_q = nrm_tgt[nn_idx]

            if cos_gate is not None:
                cos_n = np.einsum("ij,ij->i", N_p, N_q)
                valid = cos_n >= float(cos_gate)
                if int(valid.sum()) < max(20, int(0.02 * len(P))):
                    valid = np.ones(len(P), dtype=bool)
            else:
                valid = np.ones(len(P), dtype=bool)

            thresh = float(np.quantile(dists[valid], q_stage))
            inliers = valid & (dists <= thresh)
            if int(inliers.sum()) < 6:
                break

            R_step, t_step, s_step = _kabsch_umeyama(P[inliers], Q[inliers], allow_scale=allow_scale)

            T_step = np.eye(4, dtype=np.float64)
            T_step[:3, :3] = s_step * R_step
            T_step[:3, 3] = t_step
            T_icp = T_step @ T_icp

            rot_step_deg = math.degrees(math.acos(float(np.clip((np.trace(R_step) - 1.0) / 2.0, -1.0, 1.0))))
            trans_step = float(np.linalg.norm(t_step))
            scale_step = abs(s_step - 1.0)
            tol_rot = 1e-4 if is_final_stage else 2e-2
            tol_trans = 1e-4 if is_final_stage else 2e-2
            if rot_step_deg < tol_rot and trans_step < tol_trans and scale_step < 1e-5:
                break

    T_total = T_icp @ T_init
    A_tot = T_total[:3, :3]
    scale_total = float(np.cbrt(max(np.linalg.det(A_tot), 1e-18))) if allow_scale else 1.0
    R_tot = A_tot / scale_total
    rotation_deg = float(math.degrees(math.acos(float(np.clip((np.trace(R_tot) - 1.0) / 2.0, -1.0, 1.0)))))
    translation_mm = T_total[:3, 3].tolist()

    # Final residuals on the ICP evaluation point set, measured point-to-surface against the target
    P_final = (pts_src @ T_icp[:3, :3].T) + T_icp[:3, 3]
    final_dists = _points_to_surface_distance(P_final, tgt)
    median_mm = float(np.median(final_dists))
    p80_mm = float(np.quantile(final_dists, 0.80))
    p95_mm = float(np.quantile(final_dists, 0.95))
    inlier_thresh = float(np.quantile(final_dists, q_fine))
    mean_inlier_mm = float(np.mean(final_dists[final_dists <= inlier_thresh]))

    aligned_mesh = src.copy()
    aligned_mesh.apply_transform(T_total)

    result = to_json_safe(
        {
            "transform": T_total.tolist(),
            "rotation_deg": rotation_deg,
            "translation_mm": translation_mm,
            "scale": scale_total,
            "median_mm": median_mm,
            "p80_mm": p80_mm,
            "p95_mm": p95_mm,
            "mean_inlier_mm": mean_inlier_mm,
            "iterations": total_iters,
            "source_points_used": int(len(pts_src)),
            "target_points_used": int(len(pts_tgt)),
            "filter_fallback": filter_fallback,
            "filter_fallback_reason": filter_fallback_reason,
        }
    )
    result["aligned_mesh"] = aligned_mesh
    return result


def _points_to_surface_closest(
    points: np.ndarray,
    mesh: trimesh.Trimesh,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return `(closest_points, distances, face_indices)` from each point to the mesh surface."""
    pts = np.ascontiguousarray(points, dtype=np.float64)
    if len(pts) == 0:
        return (
            np.empty((0, 3), dtype=np.float64),
            np.empty(0, dtype=np.float64),
            np.empty(0, dtype=np.int64),
        )
    if igl is not None:
        sq, fidx, cp = igl.point_mesh_squared_distance(
            pts,
            np.ascontiguousarray(mesh.vertices, dtype=np.float64),
            np.ascontiguousarray(mesh.faces, dtype=np.int64),
        )
        return (
            np.asarray(cp, dtype=np.float64).reshape(-1, 3),
            np.sqrt(np.maximum(np.asarray(sq, dtype=np.float64).ravel(), 0.0)),
            np.asarray(fidx, dtype=np.int64).ravel(),
        )
    cp, dist, fidx = trimesh.proximity.closest_point(mesh, pts)
    return (
        np.asarray(cp, dtype=np.float64).reshape(-1, 3),
        np.asarray(dist, dtype=np.float64).ravel(),
        np.asarray(fidx, dtype=np.int64).ravel(),
    )


def _points_to_surface_distance(points: np.ndarray, mesh: trimesh.Trimesh) -> np.ndarray:
    """Exact unsigned distance from each point to the closest point on the mesh surface (mm).

    Point-to-surface (not point-to-sampled-point) so identical surfaces score ~0 regardless of
    sample density. Uses libigl's AABB tree when available, else trimesh proximity.
    """
    _, dists, _ = _points_to_surface_closest(points, mesh)
    return dists


def _reject_symlink_and_ancestors(raw_path: Path, label: str = "confidence_json") -> None:
    if raw_path.is_symlink():
        raise ValueError(f"Refusing symlinked {label}: {raw_path.name}")
    for anc in raw_path.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        if anc.is_symlink():
            raise ValueError(f"Refusing symlinked ancestor directory for {label}: {raw_path.name}")


def _parse_aabb_box(item: Any) -> tuple[np.ndarray, np.ndarray] | None:
    """Parse an AABB from `[x0,y0,z0,x1,y1,z1]`, `[[x0,y0,z0],[x1,y1,z1]]`, or dict box formats."""
    if isinstance(item, dict):
        for nested_key in ("bbox", "box", "bounds_mm", "bounds"):
            if nested_key in item and item[nested_key] is not None:
                parsed = _parse_aabb_box(item[nested_key])
                if parsed is not None:
                    return parsed
        raw_min = item.get("min_xyz") if "min_xyz" in item else item.get("min")
        raw_max = item.get("max_xyz") if "max_xyz" in item else item.get("max")
        if raw_min is None or raw_max is None:
            return None
        if not isinstance(raw_min, (list, tuple)) or not isinstance(raw_max, (list, tuple)):
            return None
        if len(raw_min) != 3 or len(raw_max) != 3:
            return None
        if any(isinstance(v, bool) for v in raw_min) or any(isinstance(v, bool) for v in raw_max):
            return None
        try:
            lo = np.asarray(raw_min, dtype=np.float64)
            hi = np.asarray(raw_max, dtype=np.float64)
        except (TypeError, ValueError):
            return None
        if not (np.all(np.isfinite(lo)) and np.all(np.isfinite(hi))):
            return None
        return np.minimum(lo, hi), np.maximum(lo, hi)

    if isinstance(item, (list, tuple)):
        if len(item) == 6 and not any(isinstance(v, (bool, list, tuple, dict)) for v in item):
            try:
                vals = np.asarray(item, dtype=np.float64)
            except (TypeError, ValueError):
                return None
            if not np.all(np.isfinite(vals)):
                return None
            return np.minimum(vals[:3], vals[3:]), np.maximum(vals[:3], vals[3:])
        if len(item) == 2 and isinstance(item[0], (list, tuple)) and isinstance(item[1], (list, tuple)):
            if len(item[0]) == 3 and len(item[1]) == 3:
                if any(isinstance(v, bool) for v in item[0]) or any(isinstance(v, bool) for v in item[1]):
                    return None
                try:
                    lo = np.asarray(item[0], dtype=np.float64)
                    hi = np.asarray(item[1], dtype=np.float64)
                except (TypeError, ValueError):
                    return None
                if not (np.all(np.isfinite(lo)) and np.all(np.isfinite(hi))):
                    return None
                return np.minimum(lo, hi), np.maximum(lo, hi)

    return None


def _load_confidence_ignore_boxes(confidence_json: str | Path | None) -> list[tuple[np.ndarray, np.ndarray]]:
    """Load ignore_boxes / untrusted_zones bounding boxes with pre-resolve symlink & 16 MiB checks."""
    if confidence_json is None:
        return []
    raw_str = str(confidence_json).strip()
    if not raw_str:
        return []
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_str):
        raise ValueError("confidence_json must not contain control characters")
    raw_p = Path(raw_str).expanduser()
    _reject_symlink_and_ancestors(raw_p, label="confidence_json")
    resolved = raw_p.resolve()
    if resolved.is_symlink():
        raise ValueError(f"Refusing symlinked confidence_json: {raw_p.name}")
    if not resolved.is_file():
        raise FileNotFoundError(f"confidence_json not found: {resolved}")
    st = resolved.stat()
    if st.st_size > _MAX_CONFIDENCE_JSON_BYTES:
        raise ValueError(
            f"confidence_json exceeds maximum allowed size ({_MAX_CONFIDENCE_JSON_BYTES // (1024 * 1024)} MiB)"
        )
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in confidence_json: {exc}") from exc

    raw_items: list[Any] = []
    if isinstance(data, list):
        raw_items.extend(data)
    elif isinstance(data, dict):
        for key in (
            "ignore_boxes",
            "recommended_ignore_boxes_mm",
            "exclude_boxes",
            "untrusted_zones",
            "low_confidence_zones",
        ):
            val = data.get(key)
            if isinstance(val, list):
                raw_items.extend(val)
    else:
        raise ValueError("confidence_json must contain a JSON object or array")

    seen: set[tuple[float, ...]] = set()
    boxes: list[tuple[np.ndarray, np.ndarray]] = []
    for item in raw_items:
        parsed = _parse_aabb_box(item)
        if parsed is None:
            continue
        lo, hi = parsed
        key = tuple(round(float(v), 5) for v in (*lo.tolist(), *hi.tolist()))
        if key not in seen:
            seen.add(key)
            boxes.append((lo, hi))
    return boxes


def _outward_face_normals(mesh: trimesh.Trimesh) -> np.ndarray:
    fn = np.asarray(mesh.face_normals, dtype=np.float64).copy()
    if mesh.is_watertight and float(mesh.volume) < 0.0:
        fn *= -1.0
    lens = np.linalg.norm(fn, axis=1, keepdims=True)
    return np.divide(fn, np.maximum(lens, 1e-12))


def _compute_signed_hotspots(
    pts_a: np.ndarray,
    nrm_a: np.ndarray,
    cp_a2b: np.ndarray,
    d_a2b: np.ndarray,
    ref_nrm_b: np.ndarray,
    pts_b: np.ndarray,
    nrm_b: np.ndarray,
    cp_b2a: np.ndarray,
    d_b2a: np.ndarray,
    ref_nrm_a: np.ndarray,
    bbox_diag_mm: float,
    max_hotspots: int = 5,
) -> list[dict[str, Any]]:
    """Cluster top-K localized signed deviation hotspots (`+` A proud of B, `-` A recessed inside B)."""
    if len(pts_a) > 0:
        diff_a = pts_a - cp_a2b
        proj_a = np.einsum("ij,ij->i", diff_a, ref_nrm_b)
        amb_a = np.abs(proj_a) < (1e-3 * np.maximum(d_a2b, 1e-6))
        if np.any(amb_a):
            proj_a = np.where(amb_a, np.einsum("ij,ij->i", diff_a, nrm_a), proj_a)
        signed_a = np.where(d_a2b < 1e-6, 0.0, np.where(proj_a >= 0.0, 1.0, -1.0) * d_a2b)
        reg_a = np.argmax(nrm_a @ _SEMANTIC_REGION_DIRS.T, axis=1).astype(np.int64)
    else:
        signed_a = np.empty(0, dtype=np.float64)
        reg_a = np.empty(0, dtype=np.int64)

    if len(pts_b) > 0:
        diff_b = pts_b - cp_b2a
        proj_b = np.einsum("ij,ij->i", diff_b, ref_nrm_a)
        amb_b = np.abs(proj_b) < (1e-3 * np.maximum(d_b2a, 1e-6))
        if np.any(amb_b):
            proj_b = np.where(amb_b, np.einsum("ij,ij->i", diff_b, nrm_b), proj_b)
        signed_b = np.where(d_b2a < 1e-6, 0.0, np.where(proj_b >= 0.0, -1.0, 1.0) * d_b2a)
        reg_b = np.argmax(nrm_b @ _SEMANTIC_REGION_DIRS.T, axis=1).astype(np.int64)
    else:
        signed_b = np.empty(0, dtype=np.float64)
        reg_b = np.empty(0, dtype=np.int64)

    all_pts = np.vstack([pts_a, pts_b]) if (len(pts_a) and len(pts_b)) else (pts_a if len(pts_a) else pts_b)
    all_signed = np.concatenate([signed_a, signed_b])
    all_reg = np.concatenate([reg_a, reg_b])
    if len(all_signed) == 0:
        return []

    abs_all = np.abs(all_signed)
    cand_mask = abs_all >= 0.15
    if not np.any(cand_mask):
        return []

    link_r = float(np.clip(bbox_diag_mm * 0.08, 3.0, 20.0))
    clusters: list[dict[str, Any]] = []

    for r_idx, r_name in enumerate(_SEMANTIC_REGIONS):
        for is_proud in (True, False):
            if is_proud:
                g_mask = cand_mask & (all_reg == r_idx) & (all_signed >= 0.0)
            else:
                g_mask = cand_mask & (all_reg == r_idx) & (all_signed < 0.0)
            g_idx = np.flatnonzero(g_mask)
            if len(g_idx) == 0:
                continue

            stride = 1
            if len(g_idx) > 800:
                stride = max(1, len(g_idx) // 800)
                g_idx = g_idx[::stride]

            g_pts = all_pts[g_idx]
            g_signed = all_signed[g_idx]
            g_abs = abs_all[g_idx]
            n_g = len(g_pts)

            if n_g == 1:
                n_comp = 1
                labels = np.zeros(1, dtype=np.int64)
            else:
                tree = cKDTree(g_pts)
                pairs = tree.query_pairs(r=link_r, output_type="ndarray")
                if len(pairs) > 0:
                    graph = csr_matrix(
                        (np.ones(len(pairs), dtype=np.int8), (pairs[:, 0], pairs[:, 1])),
                        shape=(n_g, n_g),
                    )
                    n_comp, labels = _csgraph_connected_components(graph, directed=False)
                else:
                    n_comp = n_g
                    labels = np.arange(n_g, dtype=np.int64)

            for comp_id in range(n_comp):
                mem = np.flatnonzero(labels == comp_id)
                if len(mem) == 0:
                    continue
                m_abs = g_abs[mem]
                m_signed = g_signed[mem]
                m_pts = g_pts[mem]
                peak_abs = float(np.max(m_abs))
                core_mask = m_abs >= (0.5 * peak_abs)
                core_signed = m_signed[core_mask] if np.any(core_mask) else m_signed
                core_pts = m_pts[core_mask] if np.any(core_mask) else m_pts
                rep_signed = float(np.median(core_signed))
                center = np.mean(core_pts, axis=0)
                clusters.append(
                    {
                        "center_xyz_mm": [round(float(v), 2) for v in center.tolist()],
                        "signed_mm": round(rep_signed, 3),
                        "abs_mm": round(abs(rep_signed), 3),
                        "direction": "proud" if rep_signed >= 0.0 else "recessed",
                        "region": r_name,
                        "sample_count": int(len(mem) * stride),
                    }
                )

    clusters.sort(key=lambda h: (-h["abs_mm"], -h["sample_count"], h["region"], h["direction"]))
    return clusters[:max_hotspots]


def _distance_summary(dists: np.ndarray) -> dict[str, float]:
    return {
        "median": float(np.median(dists)),
        "mean": float(np.mean(dists)),
        "rmse": float(np.sqrt(np.mean(dists * dists))),
        "p90": float(np.quantile(dists, 0.90)),
        "p95": float(np.quantile(dists, 0.95)),
        "max": float(np.max(dists)),
    }


def surface_deviation_audit(
    mesh_a: trimesh.Trimesh | str | Path,
    mesh_b: trimesh.Trimesh | str | Path,
    edit_zones: Sequence[tuple[Sequence[float], Sequence[float]]] | None = None,
    samples: int = 100000,
    f1_tau_mm: float = 1.0,
    seed: int = 42,
    confidence_json: str | Path | None = None,
    outer_skin_only: bool = False,
    include_hotspots: bool = True,
) -> dict[str, Any]:
    """Compute bidirectional surface deviation metrics, symmetric Chamfer, F1 score, hotspots, and outside-edit-zone invariants."""
    conf_boxes = _load_confidence_ignore_boxes(confidence_json)

    a = load_trimesh(mesh_a, process=False, merge_vertices=True)
    b = load_trimesh(mesh_b, process=False, merge_vertices=True)

    pts_a, fid_a = trimesh.sample.sample_surface(a, int(samples), seed=int(seed))
    pts_b, fid_b = trimesh.sample.sample_surface(b, int(samples), seed=int(seed) + 1)
    pts_a = np.asarray(pts_a, dtype=np.float64)
    pts_b = np.asarray(pts_b, dtype=np.float64)
    fn_a = _outward_face_normals(a)
    fn_b = _outward_face_normals(b)
    nrm_a = fn_a[fid_a]
    nrm_b = fn_b[fid_b]

    cp_a2b, d_a2b, fi_a2b = _points_to_surface_closest(pts_a, b)
    cp_b2a, d_b2a, fi_b2a = _points_to_surface_closest(pts_b, a)

    keep_a = np.ones(len(pts_a), dtype=bool)
    keep_b = np.ones(len(pts_b), dtype=bool)
    confidence_excluded_count = 0
    if conf_boxes:
        in_conf_a = np.zeros(len(pts_a), dtype=bool)
        in_conf_b = np.zeros(len(pts_b), dtype=bool)
        for lo, hi in conf_boxes:
            in_conf_a |= np.all((pts_a >= lo) & (pts_a <= hi), axis=1)
            in_conf_b |= np.all((pts_b >= lo) & (pts_b <= hi), axis=1)
        if np.any(~in_conf_a) and np.any(~in_conf_b):
            keep_a = ~in_conf_a
            keep_b = ~in_conf_b
            confidence_excluded_count = int(np.sum(in_conf_a)) + int(np.sum(in_conf_b))

    pts_a_eval = pts_a[keep_a]
    nrm_a_eval = nrm_a[keep_a]
    cp_a2b_eval = cp_a2b[keep_a]
    d_a2b_eval = d_a2b[keep_a]
    fi_a2b_eval = fi_a2b[keep_a]

    pts_b_eval = pts_b[keep_b]
    nrm_b_eval = nrm_b[keep_b]
    cp_b2a_eval = cp_b2a[keep_b]
    d_b2a_eval = d_b2a[keep_b]
    fi_b2a_eval = fi_b2a[keep_b]

    false_floor_detected = False
    false_floor_excluded_count = 0
    outer_skin_excluded_a_count = 0

    if outer_skin_only and len(pts_a_eval) > 0 and len(pts_b_eval) > 0:
        ref_n_b = fn_b[fi_a2b_eval]
        dot_a2b = np.einsum("ij,ij->i", nrm_a_eval, ref_n_b)
        signed_out_a = np.einsum("ij,ij->i", pts_a_eval - cp_a2b_eval, ref_n_b)
        outer_a_mask = (dot_a2b >= 0.35) | ((dot_a2b > -0.35) & (signed_out_a >= -0.5))

        # Detect synthetic flat bottom cap on mesh_b when mesh_a is an open-bottom hollow shell
        b_z_min = float(b.bounds[0, 2])
        b_floor_faces = (b.triangles_center[:, 2] <= b_z_min + 1.5) & (fn_b[:, 2] < -0.85)
        b_floor_share = float(np.sum(b.area_faces[b_floor_faces])) / max(float(b.area), 1e-9)
        b_floor_pts = (pts_b_eval[:, 2] <= b_z_min + 1.5) & (nrm_b_eval[:, 2] < -0.85)
        a_opp_above = (dot_a2b <= -0.35) & (pts_a_eval[:, 2] > b_z_min + 2.0)

        if (
            b_floor_share >= 0.05
            and int(np.sum(b_floor_pts)) >= 20
            and int(np.sum(~b_floor_pts)) >= 50
            and float(np.median(d_b2a_eval[b_floor_pts])) > 3.0
            and int(np.sum(a_opp_above)) >= 20
            and float(np.mean(a_opp_above)) >= 0.05
        ):
            false_floor_detected = True
            false_floor_excluded_count = int(np.sum(b_floor_pts))
            keep_non_floor = ~b_floor_pts
            pts_b_eval = pts_b_eval[keep_non_floor]
            nrm_b_eval = nrm_b_eval[keep_non_floor]
            cp_b2a_eval = cp_b2a_eval[keep_non_floor]
            d_b2a_eval = d_b2a_eval[keep_non_floor]
            fi_b2a_eval = fi_b2a_eval[keep_non_floor]

        if np.any(outer_a_mask):
            outer_skin_excluded_a_count = int(np.sum(~outer_a_mask))
            pts_a_eval = pts_a_eval[outer_a_mask]
            nrm_a_eval = nrm_a_eval[outer_a_mask]
            cp_a2b_eval = cp_a2b_eval[outer_a_mask]
            d_a2b_eval = d_a2b_eval[outer_a_mask]
            fi_a2b_eval = fi_a2b_eval[outer_a_mask]

    tau = float(f1_tau_mm)
    precision = float(np.mean(d_a2b_eval <= tau))
    recall = float(np.mean(d_b2a_eval <= tau))
    f1_score = float(2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0
    chamfer_mm = float(0.5 * (float(np.mean(d_a2b_eval)) + float(np.mean(d_b2a_eval))))

    bbox_diag_mm = float(np.linalg.norm(b.extents))
    if bbox_diag_mm <= 1e-6:
        bbox_diag_mm = float(np.linalg.norm(a.extents))
    combined_p95 = float(np.quantile(np.concatenate([d_a2b_eval, d_b2a_eval]), 0.95))
    normalized_p95_pct = round(combined_p95 / max(bbox_diag_mm, 1e-6) * 100.0, 3)

    signed_hotspots: list[dict[str, Any]] = []
    if include_hotspots:
        signed_hotspots = _compute_signed_hotspots(
            pts_a_eval,
            nrm_a_eval,
            cp_a2b_eval,
            d_a2b_eval,
            fn_b[fi_a2b_eval],
            pts_b_eval,
            nrm_b_eval,
            cp_b2a_eval,
            d_b2a_eval,
            fn_a[fi_b2a_eval],
            bbox_diag_mm,
            max_hotspots=5,
        )

    outside_max_mm: float | None = None
    outside_p99_mm: float | None = None
    outside_median_mm: float | None = None
    outside_count = 0

    if edit_zones is not None:
        in_zone_a = np.zeros(len(pts_a_eval), dtype=bool)
        in_zone_b = np.zeros(len(pts_b_eval), dtype=bool)
        for lo_raw, hi_raw in edit_zones:
            lo = np.minimum(np.asarray(lo_raw, dtype=np.float64), np.asarray(hi_raw, dtype=np.float64))
            hi = np.maximum(np.asarray(lo_raw, dtype=np.float64), np.asarray(hi_raw, dtype=np.float64))
            in_zone_a |= np.all((pts_a_eval >= lo) & (pts_a_eval <= hi), axis=1)
            in_zone_b |= np.all((pts_b_eval >= lo) & (pts_b_eval <= hi), axis=1)

        out_dists = np.concatenate([d_a2b_eval[~in_zone_a], d_b2a_eval[~in_zone_b]])
        outside_count = int(len(out_dists))
        if outside_count > 0:
            outside_max_mm = float(np.max(out_dists))
            outside_p99_mm = float(np.quantile(out_dists, 0.99))
            outside_median_mm = float(np.median(out_dists))

    return to_json_safe(
        {
            "samples": int(samples),
            "a_to_b": _distance_summary(d_a2b_eval),
            "b_to_a": _distance_summary(d_b2a_eval),
            "symmetric_chamfer_mm": chamfer_mm,
            "f1_tau_mm": tau,
            "precision": precision,
            "recall": recall,
            "f1_score": f1_score,
            "bbox_diag_mm": round(bbox_diag_mm, 3),
            "normalized_p95_pct": normalized_p95_pct,
            "confidence_excluded_count": int(confidence_excluded_count),
            "outer_skin_only": bool(outer_skin_only),
            "outer_skin_excluded_a_count": int(outer_skin_excluded_a_count),
            "false_floor_detected": bool(false_floor_detected),
            "false_floor_excluded_count": int(false_floor_excluded_count),
            "signed_hotspots": signed_hotspots,
            "outside_edit_zones_max_mm": outside_max_mm,
            "outside_edit_zones_p99_mm": outside_p99_mm,
            "outside_edit_zones_median_mm": outside_median_mm,
            "outside_edit_zones_sample_count": outside_count,
        }
    )


def symmetry_deviation_audit(
    mesh: trimesh.Trimesh | str | Path,
    axis: str = "x",
    plane: float = 0.0,
    samples: int = 50000,
    seed: int = 42,
) -> dict[str, Any]:
    """Reflect sampled surface points across `axis=plane` and measure point-to-surface distance back to the mesh."""
    ax_idx = _parse_axis(axis)
    m = load_trimesh(mesh, process=False, merge_vertices=True)
    pts, _ = trimesh.sample.sample_surface(m, int(samples), seed=int(seed))

    pts_ref = pts.copy()
    pts_ref[:, ax_idx] = 2.0 * float(plane) - pts_ref[:, ax_idx]

    dists = _points_to_surface_distance(pts_ref, m)

    return to_json_safe(
        {
            "axis": axis.strip().lower(),
            "plane": float(plane),
            "samples": int(samples),
            "median_mm": float(np.median(dists)),
            "mean_mm": float(np.mean(dists)),
            "p95_mm": float(np.quantile(dists, 0.95)),
            "max_mm": float(np.max(dists)),
        }
    )


def plot_cross_sections(
    meshes_labeled: Sequence[tuple[str, trimesh.Trimesh | str | Path]],
    axis: str = "x",
    positions: Sequence[float] | None = None,
    n_slices: int = 9,
    out_png: str | Path = "sections.png",
    out_json: str | Path | None = None,
) -> dict[str, Any]:
    """Slice one or more labeled meshes along `axis` and render a multi-panel cross-section grid."""
    if not meshes_labeled:
        raise ValueError("meshes_labeled must contain at least one (label, mesh) pair.")

    ax_idx = _parse_axis(axis)
    u_idx, v_idx = [i for i in (0, 1, 2) if i != ax_idx]
    u_name, v_name = _AXIS_LABELS[u_idx], _AXIS_LABELS[v_idx]
    ax_name = _AXIS_LABELS[ax_idx]

    loaded: list[tuple[str, trimesh.Trimesh]] = [
        (str(label), load_trimesh(item, process=False, merge_vertices=True))
        for label, item in meshes_labeled
    ]

    overall_min = np.min([m.bounds[0] for _, m in loaded], axis=0)
    overall_max = np.max([m.bounds[1] for _, m in loaded], axis=0)

    if positions is None:
        n = max(1, int(n_slices))
        lo = float(overall_min[ax_idx])
        hi = float(overall_max[ax_idx])
        span = hi - lo
        margin = 0.05 * span if n > 1 else 0.5 * span
        slice_positions = (
            [0.5 * (lo + hi)] if n == 1 else np.linspace(lo + margin, hi - margin, n).tolist()
        )
    else:
        slice_positions = [float(p) for p in positions]
        if not slice_positions:
            raise ValueError("positions cannot be empty.")

    n_panels = len(slice_positions)
    ncols = min(3, n_panels)
    nrows = int(math.ceil(n_panels / ncols))

    fig, axes = plt.subplots(nrows, ncols, figsize=(5.2 * ncols, 4.4 * nrows), squeeze=False)
    palette = plt.get_cmap("tab10").colors

    u_pad = max(0.05 * float(overall_max[u_idx] - overall_min[u_idx]), 1.0)
    v_pad = max(0.05 * float(overall_max[v_idx] - overall_min[v_idx]), 1.0)
    u_lim = (float(overall_min[u_idx]) - u_pad, float(overall_max[u_idx]) + u_pad)
    v_lim = (float(overall_min[v_idx]) - v_pad, float(overall_max[v_idx]) + v_pad)

    plane_normal = [0.0, 0.0, 0.0]
    plane_normal[ax_idx] = 1.0

    slice_summaries: list[dict[str, Any]] = []

    for idx_panel, pos in enumerate(slice_positions):
        ax = axes[idx_panel // ncols][idx_panel % ncols]
        plane_origin = [0.0, 0.0, 0.0]
        plane_origin[ax_idx] = float(pos)

        per_mesh_info: dict[str, Any] = {}
        has_any_line = False

        for m_idx, (label, mesh) in enumerate(loaded):
            color = palette[m_idx % len(palette)]
            sec = mesh.section(plane_origin=plane_origin, plane_normal=plane_normal)
            ent_count = 0
            pt_count = 0
            total_len = 0.0
            u_vals_all: list[np.ndarray] = []
            v_vals_all: list[np.ndarray] = []

            if sec is not None and len(sec.entities) > 0:
                first = True
                for ent in sec.entities:
                    pts = sec.vertices[ent.points]
                    if len(pts) < 2:
                        continue
                    ent_count += 1
                    pt_count += len(pts)
                    seg_len = float(np.linalg.norm(np.diff(pts, axis=0), axis=1).sum())
                    total_len += seg_len
                    u_vals_all.append(pts[:, u_idx])
                    v_vals_all.append(pts[:, v_idx])
                    ax.plot(
                        pts[:, u_idx],
                        pts[:, v_idx],
                        color=color,
                        lw=1.5,
                        label=label if first else None,
                    )
                    first = False
                    has_any_line = True

            if u_vals_all:
                u_cat = np.concatenate(u_vals_all)
                v_cat = np.concatenate(v_vals_all)
                u_range = [float(u_cat.min()), float(u_cat.max())]
                v_range = [float(v_cat.min()), float(v_cat.max())]
            else:
                u_range = None
                v_range = None

            per_mesh_info[label] = {
                "entity_count": ent_count,
                "point_count": pt_count,
                "total_length_mm": total_len,
                "u_range_mm": u_range,
                "v_range_mm": v_range,
            }

        ax.set_title(f"{u_name}-{v_name} at {ax_name}={pos:.2f} mm", fontsize=10)
        ax.set_xlabel(f"{u_name} (mm)")
        ax.set_ylabel(f"{v_name} (mm)")
        ax.set_xlim(*u_lim)
        ax.set_ylim(*v_lim)
        ax.set_aspect("equal", adjustable="box")
        ax.grid(True, alpha=0.3)
        if has_any_line:
            ax.legend(fontsize=8, loc="best")

        slice_summaries.append({"position_mm": float(pos), "meshes": per_mesh_info})

    for extra in range(n_panels, nrows * ncols):
        axes[extra // ncols][extra % ncols].axis("off")

    out_png_path = Path(out_png)
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(str(out_png_path), dpi=150)
    plt.close(fig)

    summary = to_json_safe(
        {
            "axis": axis.strip().lower(),
            "uv_axes": [u_name.lower(), v_name.lower()],
            "positions_mm": slice_positions,
            "labels": [label for label, _ in loaded],
            "out_png": str(out_png_path),
            "out_json": str(out_json) if out_json is not None else None,
            "slices": slice_summaries,
        }
    )

    if out_json is not None:
        out_json_path = Path(out_json)
        out_json_path.parent.mkdir(parents=True, exist_ok=True)
        out_json_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    return summary


def eval_poly_2d(
    u: np.ndarray | float,
    v: np.ndarray | float,
    poly_result: dict[str, Any],
) -> np.ndarray:
    """Evaluate a normalized 2D polynomial returned by `raycast_surface_and_fit_poly`."""
    cu, cv = poly_result["center_uv"]
    su, sv = poly_result["scale_uv"]
    un = (np.asarray(u, dtype=np.float64) - float(cu)) / float(su)
    vn = (np.asarray(v, dtype=np.float64) - float(cv)) / float(sv)
    out = np.zeros(np.broadcast(un, vn).shape, dtype=np.float64)
    for c, (i, j) in zip(poly_result["coefficients"], poly_result["exponents"], strict=False):
        out = out + float(c) * (un ** int(i)) * (vn ** int(j))
    return out


def raycast_surface_and_fit_poly(
    scan_mesh: trimesh.Trimesh | str | Path,
    ref_mesh: trimesh.Trimesh | str | Path | None = None,
    axis: str = "z",
    direction: int = -1,
    degree: int = 4,
    erode_mm: float = 5.0,
    exclude_circles: Iterable[tuple[float, float, float]] = (),
    z_min_valid: float | None = None,
    grid_step_mm: float = 1.0,
    out_plot_png: str | Path | None = None,
) -> dict[str, Any]:
    """Raycast an elevation map along `axis` in `direction` and fit a normalized 2D polynomial.

    Applies circle exclusions, morphological erosion (`erode_mm`), optional `ref_mesh`
    support masking, and `z_min_valid` filtering, then solves a normalized 2D least-squares
    polynomial of total `degree`. Optionally writes a diagnostic `RdBu_r` plot to `out_plot_png`.
    """
    ax_idx = _parse_axis(axis)
    u_idx, v_idx = [i for i in (0, 1, 2) if i != ax_idx]
    u_name, v_name = _AXIS_LABELS[u_idx], _AXIS_LABELS[v_idx]
    w_name = _AXIS_LABELS[ax_idx]

    dir_sign = -1.0 if float(direction) < 0 else 1.0
    step = float(grid_step_mm)
    if step <= 0.0:
        raise ValueError(f"grid_step_mm must be positive, got {grid_step_mm}")
    deg = int(degree)
    if deg < 0:
        raise ValueError(f"degree must be >= 0, got {degree}")

    scan = load_trimesh(scan_mesh, process=False, merge_vertices=True)
    ref = load_trimesh(ref_mesh, process=False, merge_vertices=True) if ref_mesh is not None else None

    grid_bounds = ref.bounds if ref is not None else scan.bounds
    u_min, u_max = float(grid_bounds[0, u_idx]), float(grid_bounds[1, u_idx])
    v_min, v_max = float(grid_bounds[0, v_idx]), float(grid_bounds[1, v_idx])

    u_vals = np.arange(u_min, u_max + 0.5 * step, step, dtype=np.float64)
    v_vals = np.arange(v_min, v_max + 0.5 * step, step, dtype=np.float64)
    if len(u_vals) < 3:
        u_vals = np.linspace(u_min, u_max, 5)
    if len(v_vals) < 3:
        v_vals = np.linspace(v_min, v_max, 5)

    UU, VV = np.meshgrid(u_vals, v_vals)
    n_rays = UU.size

    if ref is not None:
        w_hi = max(float(scan.bounds[1, ax_idx]), float(ref.bounds[1, ax_idx]))
        w_lo = min(float(scan.bounds[0, ax_idx]), float(ref.bounds[0, ax_idx]))
    else:
        w_hi = float(scan.bounds[1, ax_idx])
        w_lo = float(scan.bounds[0, ax_idx])
    w_origin = (w_hi + 25.0) if dir_sign < 0.0 else (w_lo - 25.0)

    origins = np.zeros((n_rays, 3), dtype=np.float64)
    origins[:, u_idx] = UU.ravel()
    origins[:, v_idx] = VV.ravel()
    origins[:, ax_idx] = w_origin
    dirs = np.zeros((n_rays, 3), dtype=np.float64)
    dirs[:, ax_idx] = dir_sign

    def _raycast(mesh: trimesh.Trimesh) -> tuple[np.ndarray, np.ndarray]:
        idx_ray, idx_tri, locs = raycast_first_hit(mesh, origins, dirs)
        W = np.full(n_rays, np.nan, dtype=np.float64)
        NW = np.full(n_rays, np.nan, dtype=np.float64)
        if len(idx_ray) > 0:
            W[idx_ray] = locs[:, ax_idx]
            NW[idx_ray] = mesh.face_normals[idx_tri, ax_idx]
        return W.reshape(UU.shape), NW.reshape(UU.shape)

    W_scan, NW_scan = _raycast(scan)
    W_ref: np.ndarray | None = None
    if ref is not None:
        W_ref, _ = _raycast(ref)

    base_mask = np.isfinite(W_ref) if W_ref is not None else np.isfinite(W_scan)

    for circle in exclude_circles:
        cu, cv, rad = float(circle[0]), float(circle[1]), float(circle[2])
        base_mask &= np.hypot(UU - cu, VV - cv) > rad

    erosion_fallback = False
    erode_iters = int(round(float(erode_mm) / step)) if float(erode_mm) > 0.0 else 0
    if erode_iters > 0:
        eroded = binary_erosion(base_mask, iterations=erode_iters)
        if int(eroded.sum()) >= max(10, (deg + 1) * (deg + 2) // 2):
            work_mask = eroded
        else:
            work_mask = base_mask
            erosion_fallback = True
    else:
        work_mask = base_mask

    valid = work_mask & np.isfinite(W_scan)

    # Prefer faces oriented toward the incoming ray; keep un-filtered if a synthetic open mesh has inverted winding
    facing = (NW_scan * (-dir_sign)) > 0.5
    if int((valid & facing).sum()) >= max(10, (deg + 1) * (deg + 2) // 2):
        valid = valid & facing

    if z_min_valid is not None:
        valid &= W_scan >= float(z_min_valid)

    min_terms = (deg + 1) * (deg + 2) // 2
    valid_points = int(valid.sum())
    if valid_points < min_terms:
        raise ValueError(
            f"Not enough valid raycast points ({valid_points}) to fit degree-{deg} 2D polynomial "
            f"(requires at least {min_terms})."
        )

    Uc = UU[valid]
    Vc = VV[valid]
    Wc = W_scan[valid]

    center_u = float(0.5 * (Uc.min() + Uc.max()))
    center_v = float(0.5 * (Vc.min() + Vc.max()))
    scale_u = float(max(0.5 * (Uc.max() - Uc.min()), 1e-6))
    scale_v = float(max(0.5 * (Vc.max() - Vc.min()), 1e-6))

    un = (Uc - center_u) / scale_u
    vn = (Vc - center_v) / scale_v

    cols: list[np.ndarray] = []
    exps: list[list[int]] = []
    for d in range(deg + 1):
        for i in range(d + 1):
            j = d - i
            cols.append((un ** i) * (vn ** j))
            exps.append([int(i), int(j)])

    A = np.column_stack(cols)
    coef, _, _, _ = np.linalg.lstsq(A, Wc, rcond=None)
    pred_valid = A @ coef
    res_valid = Wc - pred_valid

    rmse_mm = float(np.sqrt(np.mean(res_valid * res_valid)))
    mae_mm = float(np.mean(np.abs(res_valid)))
    p95_mm = float(np.quantile(np.abs(res_valid), 0.95))
    max_err_mm = float(np.max(np.abs(res_valid)))

    ref_comparison: dict[str, Any] | None = None
    if W_ref is not None:
        ref_valid = valid & np.isfinite(W_ref)
        if np.any(ref_valid):
            diff_ref = W_scan[ref_valid] - W_ref[ref_valid]
            ref_comparison = {
                "valid_points": int(ref_valid.sum()),
                "mean_mm": float(np.mean(diff_ref)),
                "rmse_mm": float(np.sqrt(np.mean(diff_ref * diff_ref))),
                "mae_mm": float(np.mean(np.abs(diff_ref))),
                "p95_mm": float(np.quantile(np.abs(diff_ref), 0.95)),
                "max_abs_mm": float(np.max(np.abs(diff_ref))),
            }

    out_plot_str: str | None = None
    if out_plot_png is not None:
        out_plot_path = Path(out_plot_png)
        out_plot_path.parent.mkdir(parents=True, exist_ok=True)
        out_plot_str = str(out_plot_path)

        # Evaluate fit across valid grid
        un_grid = (UU - center_u) / scale_u
        vn_grid = (VV - center_v) / scale_v
        W_fit = np.zeros_like(UU, dtype=np.float64)
        for c_val, (i, j) in zip(coef, exps, strict=False):
            W_fit += float(c_val) * (un_grid ** i) * (vn_grid ** j)

        res_map = np.where(valid, W_scan - W_fit, np.nan)
        elev_map = np.where(valid, W_scan, np.nan)
        extent = [float(u_vals[0]), float(u_vals[-1]), float(v_vals[0]), float(v_vals[-1])]

        n_cols_plot = 3 if W_ref is not None else 2
        fig, axes = plt.subplots(1, n_cols_plot, figsize=(5.8 * n_cols_plot, 4.8))

        im0 = axes[0].imshow(elev_map, origin="lower", extent=extent, cmap="viridis", aspect="equal")
        plt.colorbar(im0, ax=axes[0], label=f"{w_name} (mm)")
        axes[0].set_title(f"Scan Elevation ({w_name})")
        axes[0].set_xlabel(f"{u_name} (mm)")
        axes[0].set_ylabel(f"{v_name} (mm)")

        vlim = max(float(np.quantile(np.abs(res_valid), 0.99)), 0.1)
        im1 = axes[1].imshow(
            res_map,
            origin="lower",
            extent=extent,
            cmap="RdBu_r",
            vmin=-vlim,
            vmax=vlim,
            aspect="equal",
        )
        plt.colorbar(im1, ax=axes[1], label="Scan - Poly Fit (mm)")
        axes[1].set_title(f"Poly-{deg} Residual (RMSE={rmse_mm:.3f} mm)")
        axes[1].set_xlabel(f"{u_name} (mm)")
        axes[1].set_ylabel(f"{v_name} (mm)")

        if W_ref is not None:
            ref_map = np.where(valid & np.isfinite(W_ref), W_scan - W_ref, np.nan)
            finite_ref = ref_map[np.isfinite(ref_map)]
            rlim = max(float(np.quantile(np.abs(finite_ref), 0.99)), 0.1) if finite_ref.size else 1.0
            im2 = axes[2].imshow(
                ref_map,
                origin="lower",
                extent=extent,
                cmap="RdBu_r",
                vmin=-rlim,
                vmax=rlim,
                aspect="equal",
            )
            plt.colorbar(im2, ax=axes[2], label="Scan - Ref (mm)")
            axes[2].set_title("Scan vs Ref Deviation")
            axes[2].set_xlabel(f"{u_name} (mm)")
            axes[2].set_ylabel(f"{v_name} (mm)")

        fig.tight_layout()
        fig.savefig(str(out_plot_path), dpi=150)
        plt.close(fig)

    return to_json_safe(
        {
            "axis": axis.strip().lower(),
            "direction": int(dir_sign),
            "uv_axes": [u_name.lower(), v_name.lower()],
            "degree": deg,
            "coefficients": coef.tolist(),
            "exponents": exps,
            "center_uv": [center_u, center_v],
            "scale_uv": [scale_u, scale_v],
            "rmse_mm": rmse_mm,
            "mae_mm": mae_mm,
            "p95_mm": p95_mm,
            "max_err_mm": max_err_mm,
            "valid_points": valid_points,
            "grid_step_mm": step,
            "erode_mm": float(erode_mm),
            "erosion_fallback": erosion_fallback,
            "out_plot_png": out_plot_str,
            "ref_comparison": ref_comparison,
        }
    )


MAX_DEBRIS_AREA_FRACTION = 0.10


def clean_scan_debris(
    path_or_mesh: str | Path | trimesh.Trimesh,
    keep_largest_only: bool = True,
    min_area_fraction: float = 0.05,
    auto_scale_to_mm: bool = True,
    z_trim_mm: float | None = None,
    allow_large_drop: bool = False,
) -> tuple[trimesh.Trimesh, dict[str, Any]]:
    """Strip floating scanner debris components (and optional floor below `z_trim_mm`) from a raw scan.

    Refuses to drop more than `MAX_DEBRIS_AREA_FRACTION` of the surface area as "debris" unless
    `allow_large_drop=True`: debris is small, so a large drop usually means real parts of the scan.
    Returns `(cleaned_mesh, report)`.
    """
    mesh = load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    applied_scale = 1.0
    scale_reason = "unchanged"
    if auto_scale_to_mm:
        mesh, applied_scale, scale_reason = normalize_scan_units(mesh, scale=None, auto=True)

    orig_faces = int(len(mesh.faces))
    if orig_faces == 0:
        raise ValueError("Input scan contains no triangle faces.")
    components = component_summary(mesh)
    labels = components["labels"]
    comp_frac = components["area_fraction"]
    order = components["order"]
    keep_ids = order[:1] if keep_largest_only else (order[comp_frac[order] >= float(min_area_fraction)])
    if len(keep_ids) == 0:
        keep_ids = order[:1]
    drop_ids = [int(c) for c in order if c not in set(keep_ids.tolist())]
    dropped_fraction = float(comp_frac[drop_ids].sum()) if drop_ids else 0.0

    centers = mesh.triangles_center
    largest_dropped = [
        {
            "faces": int(np.sum(labels == c)),
            "area_fraction": round(float(comp_frac[c]), 4),
            "center_mm": np.round(centers[labels == c].mean(axis=0), 1).tolist(),
        }
        for c in drop_ids[:5]
    ]
    if dropped_fraction > MAX_DEBRIS_AREA_FRACTION and not allow_large_drop:
        raise ValueError(
            f"Refusing to clean: this would drop {len(drop_ids)} of {len(order)} components holding "
            f"{dropped_fraction:.1%} of the surface area (limit {MAX_DEBRIS_AREA_FRACTION:.0%}). Largest pieces it "
            f"would drop: {largest_dropped}. Look at the scan first. Keep big pieces with keep_largest_only=false "
            "(and min_area_fraction), or pass allow_large_drop=true if they really are debris."
        )

    cleaned = mesh if not drop_ids else mesh.submesh([np.flatnonzero(np.isin(labels, keep_ids))], append=True, repair=False)

    trimmed_faces = 0
    trimmed_fraction = 0.0
    if z_trim_mm is not None:
        keep_mask = cleaned.triangles_center[:, 2] >= float(z_trim_mm)
        trimmed_faces = int(np.sum(~keep_mask))
        trimmed_fraction = float(cleaned.area_faces[~keep_mask].sum() / max(cleaned.area, 1e-12))
        if not np.any(keep_mask):
            raise ValueError(
                f"z_trim_mm={z_trim_mm:g} would remove the whole scan (it spans z="
                f"{cleaned.bounds[0, 2]:.1f}..{cleaned.bounds[1, 2]:.1f} mm after scaling x{applied_scale:g})."
            )
        if trimmed_faces:
            cleaned = cleaned.submesh([np.flatnonzero(keep_mask)], append=True, repair=False)
            cleaned = weld_by_position(cleaned)

    report = to_json_safe(
        {
            "scale_applied": applied_scale,
            "scale_reason": scale_reason,
            "orig_components": len(order),
            "kept_components": len(keep_ids),
            "removed_components": len(drop_ids),
            "dropped_area_fraction": round(dropped_fraction, 4),
            "largest_dropped": largest_dropped,
            "orig_faces": orig_faces,
            "kept_faces": int(len(cleaned.faces)),
            "trimmed_floor_faces": trimmed_faces,
            "trimmed_floor_area_fraction": round(trimmed_fraction, 4),
            "kept_area_fraction": round(1.0 - dropped_fraction, 4),
            "bounds_min": cleaned.bounds[0].tolist(),
            "bounds_max": cleaned.bounds[1].tolist(),
            "extents_mm": cleaned.extents.tolist(),
        }
    )
    return cleaned, report
