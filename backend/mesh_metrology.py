# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ortho Top-Down Textured Mesh ArUco Metrology & CAD Post-Processor.

Takes a raw textured 3D mesh from Apple RealityKit PhotogrammetrySession (or any
photogrammetry/LiDAR pipeline), locates the calibration mat plane via RANSAC,
levels it to Z=0, rasterizes an exact orthographic top-down RGB view from the
mesh UV texture, detects the printed perimeter ArUco markers on the reconstructed
mesh itself, solves the true millimeter scale transform via Umeyama SVD, cleanly
crops away the turntable mat, and exports dimensionally-true millimeter STL, OBJ,
and PLY files with a quantitative metrology report.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
import trimesh
from PIL import Image

from backend import support_choice
from backend.cad_cleanup import close_mesh_watertight
from backend.calibration_mat import (
    PresetName,
    compute_mat_layout,
    get_aruco_dictionary,
    select_matching_layout,
)

_TLS = threading.local()


def _get_aruco_detector(dict_name: str) -> cv2.aruco.ArucoDetector:
    cache: Dict[str, cv2.aruco.ArucoDetector] = getattr(_TLS, "aruco_detectors", None)
    if cache is None:
        cache = {}
        _TLS.aruco_detectors = cache
    det = cache.get(dict_name)
    if det is None:
        aruco_dict = get_aruco_dictionary(dict_name)
        params = cv2.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        det = cv2.aruco.ArucoDetector(aruco_dict, params)
        cache[dict_name] = det
    return det


def _find_obj_in_dir(obj_dir: Path) -> Optional[Path]:
    if obj_dir.is_file() and obj_dir.suffix.lower() in (".obj", ".ply", ".stl", ".glb"):
        return obj_dir
    for ext in ("obj", "ply", "stl", "glb"):
        for pattern in (f"*.{ext}", f"**/*.{ext}"):
            matches = sorted(obj_dir.glob(pattern))
            if matches:
                return matches[0]
    return None


_MAX_ALBEDO_DIM = 8192  # Well under OpenCV cv2.remap SHRT_MAX (32767) and plenty for 1600px ortho metrology


def _cap_albedo_image(img: Any, max_dim: int = _MAX_ALBEDO_DIM) -> np.ndarray:
    """Convert PIL Image or ndarray to RGB uint8, downscaling cleanly if larger than ``max_dim``.

    RealityKit multi-tile `.raw` OBJs concatenated by trimesh can produce texture atlases
    wider/taller than OpenCV's ``SHRT_MAX`` (32767 px), which crashes ``cv2.remap``.
    Because UVs are normalized in [0, 1], downscaling ``albedo_rgb`` preserves UV mapping
    exactly while slashing memory and avoiding the ``SHRT_MAX`` assertion.
    """
    if isinstance(img, Image.Image):
        w, h = img.size
        if w > max_dim or h > max_dim:
            scale = max_dim / float(max(w, h))
            new_w = max(1, int(round(w * scale)))
            new_h = max(1, int(round(h * scale)))
            img = img.convert("RGB").resize((new_w, new_h), Image.Resampling.BILINEAR)
        else:
            img = img.convert("RGB")
        return np.asarray(img, dtype=np.uint8)

    arr = np.asarray(img)
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr], axis=-1)
    arr = arr[:, :, :3].astype(np.uint8, copy=False)
    h, w = arr.shape[:2]
    if w > max_dim or h > max_dim:
        # Downscale via Pillow (never hits OpenCV SHRT_MAX limit even on >32767px strips)
        scale = max_dim / float(max(w, h))
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        arr = np.asarray(
            Image.fromarray(arr).resize((new_w, new_h), Image.Resampling.BILINEAR),
            dtype=np.uint8,
        )
    return arr


def _shrink_mesh_textures_inplace(geoms: list[trimesh.Trimesh], per_tile_max_dim: int) -> None:
    """Downscale sub-mesh textures BEFORE trimesh.util.concatenate so it never allocates
    multi-hundred-MB or >32767px stitched atlases in RAM."""
    if not geoms or per_tile_max_dim <= 0:
        return
    for g in geoms:
        vis = getattr(g, "visual", None)
        mat = getattr(vis, "material", None) if vis is not None else None
        if mat is None:
            continue
        for attr in ("image", "baseColorTexture"):
            tex = getattr(mat, attr, None)
            if isinstance(tex, Image.Image):
                w, h = tex.size
                if w > per_tile_max_dim or h > per_tile_max_dim:
                    scale = per_tile_max_dim / float(max(w, h))
                    resized = tex.convert("RGB").resize(
                        (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                        Image.Resampling.BILINEAR,
                    )
                    try:
                        setattr(mat, attr, resized)
                    except Exception:
                        pass


def _load_mesh_geometry_only(mesh_path: Path) -> trimesh.Trimesh:
    """Load only triangle geometry, skipping heavy MTL / 4K-8K texture atlas decoding."""
    load_kwargs: Dict[str, Any] = {"process": False}
    if mesh_path.suffix.lower() == ".obj":
        load_kwargs["skip_materials"] = True
    try:
        loaded = trimesh.load(mesh_path, **load_kwargs)
    except TypeError:
        loaded = trimesh.load(mesh_path, process=False)
    if isinstance(loaded, trimesh.Scene):
        geoms = list(loaded.geometry.values())
        if not geoms:
            raise ValueError(f"No geometry found in {mesh_path}")
        if len(geoms) > 1:
            mesh = trimesh.util.concatenate(geoms)
        else:
            mesh = geoms[0]
    else:
        mesh = loaded
    return mesh


def _load_mesh_and_albedo(
    mesh_path: Path,
    *,
    max_albedo_dim: int = _MAX_ALBEDO_DIM,
) -> Tuple[trimesh.Trimesh, Optional[np.ndarray], Optional[np.ndarray]]:
    """Load mesh, flattening Scene if needed, and extract UV coords + albedo RGB image."""
    loaded = trimesh.load(mesh_path, process=False)
    if isinstance(loaded, trimesh.Scene):
        geoms = list(loaded.geometry.values())
        if not geoms:
            raise ValueError(f"No geometry found in {mesh_path}")
        if len(geoms) > 1:
            # Cap each tile so even a 16-tile concat stays well under max_albedo_dim & RAM budget
            per_tile = max(256, min(2048, max_albedo_dim // max(1, int(math.ceil(math.sqrt(len(geoms)))))))
            _shrink_mesh_textures_inplace(geoms, per_tile)
            mesh = trimesh.util.concatenate(geoms)
        else:
            mesh = geoms[0]
    else:
        mesh = loaded

    uv = None
    albedo_rgb = None
    vis = getattr(mesh, "visual", None)
    if vis is not None and hasattr(vis, "uv") and vis.uv is not None and len(vis.uv) == len(mesh.vertices):
        uv = np.asarray(vis.uv, dtype=np.float64)
        mat = getattr(vis, "material", None)
        img = None
        if mat is not None:
            for attr in ("image", "baseColorTexture"):
                candidate = getattr(mat, attr, None)
                if candidate is not None:
                    img = candidate
                    break
        if img is not None:
            albedo_rgb = _cap_albedo_image(img, max_dim=max_albedo_dim)

    # Fallback: look for adjacent albedo PNG/JPG next to the OBJ
    if uv is not None and albedo_rgb is None:
        parent = mesh_path.parent
        for cand in sorted(parent.glob("*tex*.png")) + sorted(parent.glob("*albedo*.png")) + sorted(parent.glob("*.png")) + sorted(parent.glob("*.jpg")):
            if "normal" in cand.name.lower() or "rough" in cand.name.lower() or "ao" in cand.name.lower():
                continue
            with Image.open(cand) as img_file:
                albedo_rgb = _cap_albedo_image(img_file, max_dim=max_albedo_dim)
            break

    return mesh, uv, albedo_rgb


def fit_dominant_mat_plane_ransac(
    vertices: np.ndarray,
    face_normals: Optional[np.ndarray] = None,
    faces: Optional[np.ndarray] = None,
    iterations: int = 350,
    seed: int = 42,
) -> Tuple[np.ndarray, float]:
    """Find the dominant flat turntable mat plane n . x + d = 0 using RANSAC.

    Returns unit normal n (pointing toward the plastic part, i.e. +Z side) and offset d.
    """
    rng = np.random.default_rng(seed)
    bbox_diag = float(np.linalg.norm(vertices.max(axis=0) - vertices.min(axis=0)))
    if bbox_diag < 1e-9:
        return np.array([0.0, 0.0, 1.0]), 0.0

    # Sample up to 25,000 points for SVD refinement and 6,000 for vectorized RANSAC scoring
    if len(vertices) > 25000:
        idx = rng.choice(len(vertices), size=25000, replace=False)
        pts = vertices[idx]
    else:
        pts = vertices

    n_pts = len(pts)
    if n_pts < 3:
        return np.array([0.0, 0.0, 1.0]), 0.0

    thresh = 0.012 * bbox_diag
    if n_pts > 6000:
        score_pts = pts[rng.choice(n_pts, size=6000, replace=False)].astype(np.float32)
    else:
        score_pts = pts.astype(np.float32)

    # Vectorized batched RANSAC: generate all candidate planes at once and score via BLAS matmul
    tri_idx = rng.integers(0, len(score_pts), size=(iterations, 3))
    p0 = score_pts[tri_idx[:, 0]]
    p1 = score_pts[tri_idx[:, 1]]
    p2 = score_pts[tri_idx[:, 2]]
    normals = np.cross(p1 - p0, p2 - p0)
    norm_lens = np.linalg.norm(normals, axis=1)
    valid = norm_lens >= 1e-8
    if not np.any(valid):
        return np.array([0.0, 0.0, 1.0]), 0.0

    normals = normals[valid] / norm_lens[valid, None]
    offsets = -np.sum(normals * p0[valid], axis=1)  # (K,)

    best_count = -1
    best_normal = None
    best_offset = 0.0
    batch_size = 64
    thresh_f32 = np.float32(thresh)
    for start in range(0, len(normals), batch_size):
        n_batch = normals[start : start + batch_size]       # (B, 3)
        d_batch = offsets[start : start + batch_size]       # (B,)
        dists = np.abs(score_pts @ n_batch.T + d_batch[None, :])  # (S, B)
        counts = np.sum(dists < thresh_f32, axis=0)
        local_best = int(np.argmax(counts))
        if int(counts[local_best]) > best_count:
            best_count = int(counts[local_best])
            best_normal = n_batch[local_best].astype(np.float64)
            best_offset = float(d_batch[local_best])

    if best_normal is None:
        return np.array([0.0, 0.0, 1.0]), 0.0

    best_inliers = np.abs(pts @ best_normal + best_offset) < thresh
    if int(np.sum(best_inliers)) < 10:
        return np.array([0.0, 0.0, 1.0]), 0.0

    # Refine plane via PCA/SVD on all inliers
    inlier_pts = pts[best_inliers]
    centroid = inlier_pts.mean(axis=0)
    centered = inlier_pts - centroid
    _, _, Vt = np.linalg.svd(centered, full_matrices=False)
    normal = Vt[-1]
    normal /= np.linalg.norm(normal)

    # Orient normal toward the side containing the bulk of off-plane points (the plastic part!)
    signed = (pts - centroid) @ normal
    off_plane = signed[np.abs(signed) > thresh * 2.0]
    if len(off_plane) > 0:
        pos_mass = float(np.sum(off_plane[off_plane > 0]))
        neg_mass = float(np.sum(-off_plane[off_plane < 0]))
        if neg_mass > pos_mass:
            normal = -normal
    elif normal[2] < 0:
        normal = -normal

    d = -float(np.dot(normal, centroid))
    return normal, d


def rotation_align_vector_to_z(normal: np.ndarray) -> np.ndarray:
    """Return a 3x3 rotation matrix R such that R @ normal == [0, 0, 1]."""
    n = normal / np.linalg.norm(normal)
    z = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    c = float(np.dot(n, z))
    if c > 1.0 - 1e-10:
        return np.eye(3, dtype=np.float64)
    if c < -1.0 + 1e-10:
        return np.diag([1.0, -1.0, -1.0])
    v = np.cross(n, z)
    s = np.linalg.norm(v)
    vx = np.array([
        [0.0, -v[2], v[1]],
        [v[2], 0.0, -v[0]],
        [-v[1], v[0], 0.0],
    ], dtype=np.float64)
    return np.eye(3) + vx + (vx @ vx) * ((1.0 - c) / (s * s))


def rasterize_ortho_mat_texture(
    vertices: np.ndarray,
    faces: np.ndarray,
    uv: np.ndarray,
    albedo_rgb: np.ndarray,
    resolution: int = 1600,
    z_band_fraction: float = 0.04,
) -> Tuple[np.ndarray, Dict]:
    """Rasterize an exact orthographic top-down RGB view of triangles near Z=0.

    Returns (ortho_rgb, transform_info) where pixel (u, v) maps to mesh (x, y):
      x = x_min + (u / (resolution - 1)) * span
      y = y_max - (v / (resolution - 1)) * span
    """
    bbox_span = float(np.max(vertices.max(axis=0) - vertices.min(axis=0)))
    z_band = max(1e-4, bbox_span * z_band_fraction)

    # Select triangles whose vertices are close to the Z=0 mat plane and roughly horizontal
    f_verts = vertices[faces]  # (F, 3, 3)
    tri_z_abs_max = np.max(np.abs(f_verts[:, :, 2]), axis=1)
    # Normal Z check rejects vertical part walls touching the mat
    e1 = f_verts[:, 1] - f_verts[:, 0]
    e2 = f_verts[:, 2] - f_verts[:, 0]
    tri_normals = np.cross(e1, e2)
    tri_n_len = np.linalg.norm(tri_normals, axis=1) + 1e-12
    tri_nz_abs = np.abs(tri_normals[:, 2]) / tri_n_len

    mat_mask = (tri_z_abs_max <= z_band) & (tri_nz_abs >= 0.65)
    mat_faces = faces[mat_mask]
    if len(mat_faces) < 2:
        mean_z = np.mean(f_verts[:, :, 2], axis=1)
        cutoff = np.percentile(mean_z, 35)
        mat_faces = faces[mean_z <= cutoff]

    mat_pts = vertices[mat_faces.reshape(-1)]
    x_min, y_min = float(mat_pts[:, 0].min()), float(mat_pts[:, 1].min())
    x_max, y_max = float(mat_pts[:, 0].max()), float(mat_pts[:, 1].max())
    pad = 0.05 * max(x_max - x_min, y_max - y_min, 1e-6)
    x_min -= pad
    x_max += pad
    y_min -= pad
    y_max += pad
    span = max(x_max - x_min, y_max - y_min, 1e-6)
    cx = (x_min + x_max) / 2.0
    cy = (y_min + y_max) / 2.0
    x_min, x_max = cx - span / 2.0, cx + span / 2.0
    y_min, y_max = cy - span / 2.0, cy + span / 2.0

    # Guard against oversized multi-tile texture atlases (>= OpenCV SHRT_MAX = 32767)
    if albedo_rgb.shape[0] > _MAX_ALBEDO_DIM or albedo_rgb.shape[1] > _MAX_ALBEDO_DIM:
        albedo_rgb = _cap_albedo_image(albedo_rgb, max_dim=_MAX_ALBEDO_DIM)

    scale = (resolution - 1) / span
    tex_h, tex_w = albedo_rgb.shape[:2]

    # Sort faces by ascending Z so higher triangles overwrite lower ones
    tri_z_mean = np.mean(vertices[mat_faces, 2], axis=1)
    order = np.argsort(tri_z_mean)
    mat_faces = mat_faces[order]
    max_tris = (1 << 24) - 2
    if len(mat_faces) > max_tris:
        mat_faces = mat_faces[-max_tris:]

    # Deferred affine UV rasterizer: encode painter-order triangle IDs into a 24-bit
    # buffer via fast C++ cv2.fillConvexPoly, then evaluate exact bilinear UVs in ONE
    # vectorized NumPy pass + cv2.remap (~8x faster on 30k-200k triangle meshes).
    v_all = vertices[mat_faces]  # (M, 3, 3)
    u_all = uv[mat_faces]        # (M, 3, 2)

    dst_x = ((v_all[:, :, 0] - x_min) * scale).astype(np.float32)
    dst_y = ((y_max - v_all[:, :, 1]) * scale).astype(np.float32)
    src_x = (np.clip(u_all[:, :, 0], 0.0, 1.0) * (tex_w - 1)).astype(np.float32)
    src_y = ((1.0 - np.clip(u_all[:, :, 1], 0.0, 1.0)) * (tex_h - 1)).astype(np.float32)

    x0, x1, x2 = dst_x[:, 0], dst_x[:, 1], dst_x[:, 2]
    y0, y1, y2 = dst_y[:, 0], dst_y[:, 1], dst_y[:, 2]
    denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    valid_tri = np.abs(denom) > 1e-4
    inv_d = np.where(valid_tri, 1.0 / np.where(valid_tri, denom, 1.0), 0.0).astype(np.float32)

    a0 = (y1 - y2) * inv_d
    b0 = (x2 - x1) * inv_d
    c0 = -(a0 * x2 + b0 * y2)
    a1 = (y2 - y0) * inv_d
    b1 = (x0 - x2) * inv_d
    c1 = -(a1 * x2 + b1 * y2)

    du0 = src_x[:, 0] - src_x[:, 2]
    du1 = src_x[:, 1] - src_x[:, 2]
    dv0 = src_y[:, 0] - src_y[:, 2]
    dv1 = src_y[:, 1] - src_y[:, 2]

    au = a0 * du0 + a1 * du1
    bu = b0 * du0 + b1 * du1
    cu = c0 * du0 + c1 * du1 + src_x[:, 2]
    av = a0 * dv0 + a1 * dv1
    bv = b0 * dv0 + b1 * dv1
    cv = c0 * dv0 + c1 * dv1 + src_y[:, 2]

    id_buf = np.zeros((resolution, resolution, 3), dtype=np.uint8)
    pts_i32 = np.round(np.stack([dst_x, dst_y], axis=-1)).astype(np.int32)
    fill = cv2.fillConvexPoly
    for i in np.flatnonzero(valid_tri):
        idx1 = int(i) + 1
        fill(id_buf, pts_i32[i], (idx1 & 255, (idx1 >> 8) & 255, (idx1 >> 16) & 255))

    tid = (
        id_buf[:, :, 0].astype(np.int32)
        | (id_buf[:, :, 1].astype(np.int32) << 8)
        | (id_buf[:, :, 2].astype(np.int32) << 16)
    ) - 1
    ys_px, xs_px = np.nonzero(tid >= 0)

    if len(ys_px) > 0:
        tids = tid[ys_px, xs_px]
        px = xs_px.astype(np.float32)
        py = ys_px.astype(np.float32)
        map_x = np.full((resolution, resolution), -1.0, dtype=np.float32)
        map_y = np.full((resolution, resolution), -1.0, dtype=np.float32)
        map_x[ys_px, xs_px] = np.clip(au[tids] * px + bu[tids] * py + cu[tids], 0.0, float(tex_w - 1))
        map_y[ys_px, xs_px] = np.clip(av[tids] * px + bv[tids] * py + cv[tids], 0.0, float(tex_h - 1))
        out = cv2.remap(
            albedo_rgb,
            map_x,
            map_y,
            interpolation=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(245, 245, 245),
        )
    else:
        out = np.full((resolution, resolution, 3), 245, dtype=np.uint8)

    info = {
        "x_min": x_min,
        "y_max": y_max,
        "span": span,
        "resolution": resolution,
        "units_per_px": span / (resolution - 1),
    }
    return out, info


def solve_umeyama_2d(src_xy: np.ndarray, dst_xy: np.ndarray) -> Tuple[float, np.ndarray, np.ndarray, float, float]:
    """Solve optimal 2D similarity transform dst = s * (R @ src) + t with outlier pruning."""
    def _fit(s_xy: np.ndarray, d_xy: np.ndarray) -> Tuple[float, np.ndarray, np.ndarray, np.ndarray]:
        src_mean = s_xy.mean(axis=0)
        dst_mean = d_xy.mean(axis=0)
        src_c = s_xy - src_mean
        dst_c = d_xy - dst_mean

        var_src = float(np.mean(np.sum(src_c ** 2, axis=1)))
        if var_src < 1e-12:
            return 1.0, np.eye(2), np.zeros(2), np.full(len(s_xy), 999.0)

        cov = (dst_c.T @ src_c) / len(s_xy)
        U, D, Vt = np.linalg.svd(cov)
        S = np.eye(2)
        if np.linalg.det(U) * np.linalg.det(Vt) < 0:
            S[1, 1] = -1.0
        R = U @ S @ Vt
        scale = float(np.trace(np.diag(D) @ S) / var_src)
        t = dst_mean - scale * (R @ src_mean)

        pred = (scale * (s_xy @ R.T)) + t
        errs = np.linalg.norm(pred - d_xy, axis=1)
        return scale, R, t, errs

    scale, R, t, errs = _fit(src_xy, dst_xy)
    # 2-pass robust outlier pruning (rejects any corner warped by a part shadow/overhang)
    if len(src_xy) >= 12:
        med = float(np.median(errs))
        inliers = errs <= max(0.8, 2.5 * med)
        if int(np.sum(inliers)) >= 8 and int(np.sum(inliers)) < len(src_xy):
            scale, R, t, errs = _fit(src_xy[inliers], dst_xy[inliers])

    rms = float(np.sqrt(np.mean(errs ** 2)))
    max_err = float(np.max(errs))
    return scale, R, t, rms, max_err


def solve_umeyama_3d(
    src_xyz: np.ndarray,
    dst_xyz: np.ndarray,
) -> Tuple[float, np.ndarray, np.ndarray, float, float]:
    """Solve optimal proper 3D similarity transform `dst = s * (R @ src) + t` (det(R) == +1)."""
    s_pts = np.asarray(src_xyz, dtype=np.float64).reshape(-1, 3)
    d_pts = np.asarray(dst_xyz, dtype=np.float64).reshape(-1, 3)
    if len(s_pts) < 3 or len(s_pts) != len(d_pts):
        raise ValueError("solve_umeyama_3d requires >= 3 matched 3D point pairs")

    src_mean = s_pts.mean(axis=0)
    dst_mean = d_pts.mean(axis=0)
    src_c = s_pts - src_mean
    dst_c = d_pts - dst_mean

    var_src = float(np.mean(np.sum(src_c ** 2, axis=1)))
    if var_src < 1e-12:
        return 1.0, np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), 999.0, 999.0

    cov = (dst_c.T @ src_c) / float(len(s_pts))
    U, D, Vt = np.linalg.svd(cov)
    S = np.eye(3, dtype=np.float64)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        S[2, 2] = -1.0
    R = U @ S @ Vt
    scale = float(np.trace(np.diag(D) @ S) / var_src)
    if not math.isfinite(scale) or scale <= 0.0:
        return 1.0, np.eye(3, dtype=np.float64), np.zeros(3, dtype=np.float64), 999.0, 999.0
    t = dst_mean - scale * (R @ src_mean)
    pred = (scale * (s_pts @ R.T)) + t
    errs = np.linalg.norm(pred - d_pts, axis=1)
    rms = float(np.sqrt(np.mean(errs ** 2)))
    max_err = float(np.max(errs))
    return scale, R, t, rms, max_err


def _extract_aruco_camera_center_mm(entry: Any) -> Optional[np.ndarray]:
    """Extract 3D camera optical center in mat mm frame from a `frame_aruco_poses` entry."""
    if not isinstance(entry, dict):
        return None
    if entry.get("pose_valid") is False:
        return None
    for key in ("camera_center_mm", "camera_pos_mm", "position_mm"):
        val = entry.get(key)
        if val is not None:
            arr = np.asarray(val, dtype=np.float64).reshape(-1)
            if len(arr) == 3 and np.all(np.isfinite(arr)):
                return arr
    if entry.get("rvec") is not None and (entry.get("tvec_mm") is not None or entry.get("tvec") is not None):
        rvec = np.asarray(entry["rvec"], dtype=np.float64).reshape(3, 1)
        tvec = np.asarray(
            entry["tvec_mm"] if entry.get("tvec_mm") is not None else entry["tvec"],
            dtype=np.float64,
        ).reshape(3)
        if np.all(np.isfinite(rvec)) and np.all(np.isfinite(tvec)):
            R, _ = cv2.Rodrigues(rvec)
            return (-R.T @ tvec).reshape(3)
    if entry.get("T_mat_to_cam") is not None:
        T = np.asarray(entry["T_mat_to_cam"], dtype=np.float64)
        if T.shape == (4, 4) and np.all(np.isfinite(T)):
            R = T[:3, :3]
            t = T[:3, 3]
            return (-R.T @ t).reshape(3)
    return None


def _extract_rk_pose_position(pose_entry: Any) -> Optional[np.ndarray]:
    """Extract 3D camera position from a RealityKit `Request.poses` JSON entry."""
    if not isinstance(pose_entry, dict):
        return None
    pos = pose_entry.get("position")
    if pos is not None:
        arr = np.asarray(pos, dtype=np.float64).reshape(-1)
        if len(arr) == 3 and np.all(np.isfinite(arr)):
            return arr
    if pose_entry.get("transform_4x4") is not None:
        T = np.asarray(pose_entry["transform_4x4"], dtype=np.float64)
        if T.shape == (4, 4) and np.all(np.isfinite(T)):
            return T[:3, 3].copy()
    return None


_MAX_RK_POSES_BYTES = 16 * 1024 * 1024  # 16 MB cap on Request.poses JSON before read_text()


def solve_pose_direct_aruco_sim3(
    rk_poses_path: Path,
    frame_aruco_poses: Dict[str, Dict[str, Any]],
    *,
    max_rms_mm: float = 2.0,
    min_matches: int = 4,
) -> Dict[str, Any]:
    """Solve robust RANSAC + MAD 3D Umeyama Sim(3) between RealityKit and ArUco camera centers."""
    p = Path(rk_poses_path)
    _reject_path_symlink(p, "rk_poses_path")
    if not p.is_file() or not isinstance(frame_aruco_poses, dict) or not frame_aruco_poses:
        return {"calibrated": False, "matched_poses": 0, "reason": "poses_missing"}

    try:
        st = p.stat()
    except OSError:
        return {"calibrated": False, "matched_poses": 0, "reason": "poses_unreadable"}
    if st.st_size > _MAX_RK_POSES_BYTES:
        return {"calibrated": False, "matched_poses": 0, "reason": "poses_file_too_large"}

    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"calibrated": False, "matched_poses": 0, "reason": "poses_unreadable"}

    poses_list = raw.get("poses") if isinstance(raw, dict) else (raw if isinstance(raw, list) else None)
    if not isinstance(poses_list, list) or not poses_list:
        return {"calibrated": False, "matched_poses": 0, "reason": "poses_empty"}

    # Build flexible lookup table: exact key, basename, lowercase basename, lowercase stem
    aruco_exact: Dict[str, np.ndarray] = {}
    aruco_base: Dict[str, np.ndarray] = {}
    aruco_stem: Dict[str, np.ndarray] = {}
    for k, v in frame_aruco_poses.items():
        center = _extract_aruco_camera_center_mm(v)
        if center is None:
            continue
        ks = str(k)
        aruco_exact[ks] = center
        kp = Path(ks)
        aruco_base[kp.name.lower()] = center
        aruco_stem[kp.stem.lower()] = center

    src_list: List[np.ndarray] = []
    dst_list: List[np.ndarray] = []
    for entry in poses_list:
        if not isinstance(entry, dict):
            continue
        rk_pos = _extract_rk_pose_position(entry)
        if rk_pos is None:
            continue
        fname = str(entry.get("filename") or entry.get("id") or "")
        if not fname:
            continue
        fp = Path(fname)
        target = (
            aruco_exact.get(fname)
            if fname in aruco_exact
            else aruco_base.get(fp.name.lower())
        )
        if target is None:
            target = aruco_stem.get(fp.stem.lower())
        if target is not None:
            src_list.append(rk_pos)
            dst_list.append(target)

    n = len(src_list)
    if n < min_matches:
        return {"calibrated": False, "matched_poses": n, "reason": f"only_{n}_matched_poses"}

    src = np.vstack(src_list)
    dst = np.vstack(dst_list)

    # RANSAC hypothesis generation over 3-point minimal sets + full set
    inlier_thresh_mm = max(2.5, float(max_rms_mm) * 1.5)
    best_inliers: Optional[np.ndarray] = None
    best_score: Tuple[int, float] = (-1, float("inf"))

    def _eval_subset(idxs: Sequence[int]) -> None:
        nonlocal best_inliers, best_score
        idx_arr = np.asarray(idxs, dtype=np.intp)
        try:
            s_c, R_c, t_c, _, _ = solve_umeyama_3d(src[idx_arr], dst[idx_arr])
        except Exception:
            return
        if not math.isfinite(s_c) or s_c <= 0.0:
            return
        pred = (s_c * (src @ R_c.T)) + t_c
        errs = np.linalg.norm(pred - dst, axis=1)
        inl = errs <= inlier_thresh_mm
        cnt = int(np.sum(inl))
        if cnt < min_matches:
            return
        inl_rms = float(np.sqrt(np.mean(errs[inl] ** 2)))
        if cnt > best_score[0] or (cnt == best_score[0] and inl_rms < best_score[1]):
            best_score = (cnt, inl_rms)
            best_inliers = inl

    _eval_subset(list(range(n)))
    rng = np.random.default_rng(42)
    sample_k = 4 if n >= 5 else 3
    if n <= 10:
        from itertools import combinations

        for comb in combinations(range(n), sample_k):
            _eval_subset(list(comb))
    else:
        for _ in range(250):
            comb = rng.choice(n, size=sample_k, replace=False)
            _eval_subset(comb.tolist())

    inlier_mask = best_inliers if (best_inliers is not None and int(np.sum(best_inliers)) >= min_matches) else np.ones(n, dtype=bool)
    scale, R, t, rms_mm, max_mm = solve_umeyama_3d(src[inlier_mask], dst[inlier_mask])

    # 1-pass MAD refinement on all points so valid near-inliers are included and subtle outliers dropped
    all_pred = (scale * (src @ R.T)) + t
    all_errs = np.linalg.norm(all_pred - dst, axis=1)
    inlier_errs = all_errs[inlier_mask]
    med_err = float(np.median(inlier_errs))
    mad = float(np.median(np.abs(inlier_errs - med_err)))
    mad_thresh = max(1.5, min(inlier_thresh_mm, med_err + 3.0 * 1.4826 * mad))
    refined_mask = all_errs <= mad_thresh
    if int(np.sum(refined_mask)) >= min_matches:
        inlier_mask = refined_mask
        scale, R, t, rms_mm, max_mm = solve_umeyama_3d(src[inlier_mask], dst[inlier_mask])

    inlier_count = int(np.sum(inlier_mask))
    ok = (
        inlier_count >= min_matches
        and math.isfinite(scale)
        and scale > 0.0
        and math.isfinite(rms_mm)
        and rms_mm <= float(max_rms_mm)
    )
    return {
        "calibrated": bool(ok),
        "scale": float(scale),
        "R": R,
        "t": t,
        "rms_mm": float(rms_mm),
        "max_mm": float(max_mm),
        "matched_poses": n,
        "inlier_poses": inlier_count,
        "reason": "ok" if ok else f"rms_{rms_mm:.3f}mm_exceeds_{max_rms_mm:.1f}mm",
    }


def _sample_face_albedo_lab(
    faces: np.ndarray,
    uv: Optional[np.ndarray],
    albedo_rgb: Optional[np.ndarray],
) -> Optional[np.ndarray]:
    """Sample mean CIE LAB color per triangle from UV coordinates and albedo texture."""
    if uv is None or albedo_rgb is None or len(faces) == 0:
        return None
    if len(uv) <= int(faces.max()):
        return None
    tex_h, tex_w = albedo_rgb.shape[:2]
    if tex_h < 2 or tex_w < 2:
        return None
    face_uv = np.mean(uv[faces], axis=1)  # (F, 2)
    px = np.clip(np.round(np.clip(face_uv[:, 0], 0.0, 1.0) * (tex_w - 1)).astype(np.int32), 0, tex_w - 1)
    py = np.clip(np.round((1.0 - np.clip(face_uv[:, 1], 0.0, 1.0)) * (tex_h - 1)).astype(np.int32), 0, tex_h - 1)
    rgb_f = albedo_rgb[py, px]  # (F, 3) uint8
    lab_f = cv2.cvtColor(rgb_f.reshape(-1, 1, 3), cv2.COLOR_RGB2LAB).reshape(-1, 3).astype(np.float64)
    return lab_f


def _face_normals_and_areas(verts: np.ndarray, faces: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Compute unit face normals and triangle areas."""
    fv = verts[faces]
    cross = np.cross(fv[:, 1] - fv[:, 0], fv[:, 2] - fv[:, 0])
    lens = np.linalg.norm(cross, axis=1)
    areas = 0.5 * lens
    normals = cross / np.maximum(lens[:, None], 1e-12)
    return normals, areas


def _connected_face_components(n_verts: int, faces: np.ndarray) -> Tuple[int, np.ndarray]:
    """Partition triangles into connected components via vertex adjacency graph."""
    if len(faces) == 0:
        return 0, np.empty(0, dtype=np.int32)
    u = np.concatenate([faces[:, 0], faces[:, 1], faces[:, 2]])
    v = np.concatenate([faces[:, 1], faces[:, 2], faces[:, 0]])
    rows = np.concatenate([u, v])
    cols = np.concatenate([v, u])
    data = np.ones(len(rows), dtype=np.int8)
    adj = csr_matrix((data, (rows, cols)), shape=(n_verts, n_verts))
    n_comp, v_labels = connected_components(adj, directed=False)
    f_labels = v_labels[faces[:, 0]]
    return int(n_comp), f_labels


def extract_handheld_foreground_mesh(
    verts_leveled_mm: np.ndarray,
    faces: np.ndarray,
    *,
    uv: Optional[np.ndarray] = None,
    albedo_rgb: Optional[np.ndarray] = None,
    close_watertight: bool = True,
    taubin_iterations: int = 4,
    allow_support_plane_removal: bool = True,
) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Surgically remove background support planes (carpet/table/floor), extract the
    salient central 3D foreground object, and close it into a watertight solid.

    Used for uncalibrated handheld scans (`calibrated == False`) instead of blind
    turntable-radius cropping.
    """
    verts = np.asarray(verts_leveled_mm, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    if len(faces) < 4 or len(verts) < 4:
        empty = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
        return empty, {"support_plane_removed": False, "components_evaluated": 0, "closure_method": "none"}

    face_lab = _sample_face_albedo_lab(faces, uv, albedo_rgb)
    f_normals, f_areas = _face_normals_and_areas(verts, faces)
    f_verts = verts[faces]
    f_z_mean = np.mean(f_verts[:, :, 2], axis=1)
    f_z_max = np.max(f_verts[:, :, 2], axis=1)
    f_xy_mean = np.mean(f_verts[:, :, :2], axis=1)
    f_nz_abs = np.abs(f_normals[:, 2])

    bbox_ext = verts.max(axis=0) - verts.min(axis=0)
    bbox_diag = float(np.linalg.norm(bbox_ext))
    total_area = max(float(np.sum(f_areas)), 1e-9)

    # Pass 1: Determine whether an extended horizontal support plane (carpet/table/floor) exists at Z ~= 0
    cand_band = max(2.5, 0.016 * bbox_diag)
    plane_cand = (np.abs(f_z_mean) <= cand_band) & (f_nz_abs >= 0.65)
    plane_area_frac = float(np.sum(f_areas[plane_cand])) / total_area
    plane_face_frac = float(np.mean(plane_cand))

    elev_thresh = max(6.0, 0.025 * bbox_diag)
    elev_mask = f_z_mean > elev_thresh
    support_plane_detected = False
    if allow_support_plane_removal and int(np.sum(plane_cand)) >= 20 and int(np.sum(elev_mask)) >= 20 and plane_area_frac >= 0.16:
        p_xy = f_xy_mean[plane_cand]
        e_xy = f_xy_mean[elev_mask]
        p_span = p_xy.max(axis=0) - p_xy.min(axis=0)
        e_span = e_xy.max(axis=0) - e_xy.min(axis=0)
        p_xy_area = max(float(p_span[0] * p_span[1]), 1e-6)
        e_xy_area = max(float(e_span[0] * e_span[1]), 1e-6)
        p_xy_diag = float(np.hypot(p_span[0], p_span[1]))
        e_xy_diag = max(float(np.hypot(e_span[0], e_span[1])), 1e-6)
        if p_xy_area >= 1.35 * e_xy_area or p_xy_diag >= 1.18 * e_xy_diag or plane_face_frac >= 0.28:
            support_plane_detected = True

    plane_lab_median: Optional[np.ndarray] = None
    plane_z0 = float(verts[:, 2].min())
    scene_xy_center = np.mean(verts[:, :2], axis=0)
    scene_xy_radius = max(float(np.percentile(np.hypot(verts[:, 0] - scene_xy_center[0], verts[:, 1] - scene_xy_center[1]), 92)), 1e-3)
    keep_mask = np.ones(len(faces), dtype=bool)
    z_cut_applied = 0.0

    if support_plane_detected:
        p_z = f_z_mean[plane_cand]
        plane_z0 = float(np.median(p_z))
        mad_z = float(np.median(np.abs(p_z - plane_z0)))
        # Adaptive roughness sigma: ~0.6mm for smooth desks, ~3-6mm for plush carpet
        sigma_z = float(np.clip(1.4826 * mad_z, 0.55, max(2.0, 0.015 * bbox_diag)))

        w_plane = f_areas[plane_cand]
        w_sum = max(float(np.sum(w_plane)), 1e-9)
        scene_xy_center = np.sum(f_xy_mean[plane_cand] * w_plane[:, None], axis=0) / w_sum
        r_plane = np.hypot(f_xy_mean[plane_cand, 0] - scene_xy_center[0], f_xy_mean[plane_cand, 1] - scene_xy_center[1])
        scene_xy_radius = max(float(np.percentile(r_plane, 92)), 1e-3)

        if face_lab is not None:
            plane_lab_median = np.median(face_lab[plane_cand], axis=0)

        # Normal-aware Pass-1 plane cut: aggressively removes horizontal carpet/table fibers
        # while preserving vertical object sidewalls down close to the contact line
        horiz_margin = max(2.2, min(8.5, 3.0 * sigma_z))
        wall_margin = max(1.0, min(3.8, 1.3 * sigma_z))
        z_cut_applied = horiz_margin

        is_flat_floor = (f_nz_abs >= 0.58) & (f_z_mean <= plane_z0 + horiz_margin)
        is_below_floor = f_z_max <= plane_z0 + wall_margin
        is_low_skirt = f_z_mean <= plane_z0 + wall_margin
        keep_mask = ~(is_flat_floor | is_below_floor | is_low_skirt)

        # Pass 2: Secondary RANSAC check on any residual warped/tilted carpet apron near floor level
        rem_idx = np.flatnonzero(keep_mask)
        if len(rem_idx) >= 200:
            rem_z = f_z_mean[rem_idx]
            z_span_rem = max(float(np.percentile(rem_z, 98) - plane_z0), 1e-3)
            low_rem = rem_idx[(rem_z <= plane_z0 + max(horiz_margin * 2.4, 0.14 * z_span_rem)) & (f_nz_abs[rem_idx] >= 0.68)]
            if len(low_rem) >= max(80, int(0.18 * len(rem_idx))):
                low_pts = verts[np.unique(faces[low_rem].reshape(-1))]
                n2, d2 = fit_dominant_mat_plane_ransac(low_pts, iterations=180, seed=101)
                if abs(float(n2[2])) >= 0.85:
                    f_dist2 = np.abs(np.mean(verts[faces[rem_idx]], axis=1) @ n2 + d2)
                    in2 = (f_dist2 <= max(2.0, 2.5 * sigma_z)) & (f_nz_abs[rem_idx] >= 0.65)
                    # Only strip if it's predominantly in the outer apron or matches support color
                    in2_idx = rem_idx[in2]
                    if len(in2_idx) >= 50:
                        r2 = np.hypot(f_xy_mean[in2_idx, 0] - scene_xy_center[0], f_xy_mean[in2_idx, 1] - scene_xy_center[1])
                        outer_frac = float(np.mean(r2 > 0.45 * scene_xy_radius))
                        color_close = True
                        if face_lab is not None and plane_lab_median is not None:
                            de2 = float(np.linalg.norm(np.median(face_lab[in2_idx], axis=0) - plane_lab_median))
                            color_close = de2 < 22.0
                        if outer_frac >= 0.55 and color_close:
                            keep_mask[in2_idx] = False

    surv_faces = faces[keep_mask]
    surv_lab = face_lab[keep_mask] if face_lab is not None else None
    if len(surv_faces) < 4:
        surv_faces = faces
        surv_lab = face_lab

    # Weld coincident 3D vertices BEFORE connected-component partitioning!
    # RealityKit textured OBJs split vertices across UV seams; without spatial welding,
    # a single solid object fractures into separate UV-chart components.
    used_v, inv_v = np.unique(surv_faces.reshape(-1), return_inverse=True)
    raw_c_verts = verts[used_v]
    raw_c_faces = inv_v.reshape(-1, 3)
    weld_eps = max(1e-4, 1e-5 * bbox_diag)
    v_keys = np.ascontiguousarray(np.round(raw_c_verts / weld_eps).astype(np.int64))
    # 1D structured-void view unique is ~5-10x faster than np.unique(v_keys, axis=0)
    v_keys_1d = v_keys.view(np.dtype((np.void, v_keys.dtype.itemsize * 3))).ravel()
    _, first_v, weld_inv = np.unique(v_keys_1d, return_index=True, return_inverse=True)
    c_verts = raw_c_verts[first_v].copy()
    c_faces = weld_inv[raw_c_faces]
    c_normals, c_areas = _face_normals_and_areas(c_verts, c_faces)

    n_comp, f_comp = _connected_face_components(len(c_verts), c_faces)
    comp_counts = np.bincount(f_comp, minlength=n_comp)
    min_faces = max(20, int(0.0008 * len(c_faces)))

    # Group face indices by component ONCE in O(F log F) instead of scanning all faces per component O(C * F)
    comp_order = np.argsort(f_comp, kind="mergesort")
    comp_offsets = np.zeros(n_comp + 1, dtype=np.int64)
    np.cumsum(comp_counts, out=comp_offsets[1:])

    best_comp = -1
    best_score = -1.0
    evaluated = 0
    for cid in range(n_comp):
        cnt = int(comp_counts[cid])
        if cnt < min_faces:
            continue
        evaluated += 1
        c_idx = comp_order[comp_offsets[cid] : comp_offsets[cid + 1]]
        cf = c_faces[c_idx]
        cv_idx = np.unique(cf.reshape(-1))
        cv = c_verts[cv_idx]
        comp_area = float(np.sum(c_areas[c_idx]))

        # 1. Centrality to scene center (user aims camera at the target part)
        comp_xy = cv[:, :2].mean(axis=0)
        dist_xy = float(np.hypot(comp_xy[0] - scene_xy_center[0], comp_xy[1] - scene_xy_center[1]))
        centrality = math.exp(-2.4 * ((dist_xy / max(scene_xy_radius, 1e-3)) ** 2))

        # 2. Outer-rim penalty (rejects curled carpet perimeters & background room walls)
        if support_plane_detected:
            v_r = np.hypot(cv[:, 0] - scene_xy_center[0], cv[:, 1] - scene_xy_center[1])
            rim_frac = float(np.mean(v_r > 0.72 * scene_xy_radius))
            rim_factor = max(0.05, 1.0 - 0.92 * rim_frac)
        else:
            rim_factor = 1.0

        # 3. 3D elevation & compactness above support plane
        z_lo, z_hi = np.percentile(cv[:, 2], [2, 98])
        z_span = max(0.0, float(z_hi - z_lo))
        xy_ext = cv[:, :2].max(axis=0) - cv[:, :2].min(axis=0)
        xy_diag = max(float(np.hypot(xy_ext[0], xy_ext[1])), 1e-3)
        elev_ratio = min(1.0, (z_span / xy_diag) / 0.14)

        # 4. Normal diversity (3D parts have varied normals; residual flat sheets have parallel normals)
        cn = c_normals[c_idx]
        ca = c_areas[c_idx]
        mean_n = np.sum(cn * ca[:, None], axis=0) / max(comp_area, 1e-9)
        mean_n_len = float(np.linalg.norm(mean_n))
        normal_div = min(1.0, (1.0 - mean_n_len) * 2.4 + 0.22)

        # 5. Albedo/LAB color contrast against support plane (when textured)
        color_factor = 1.0
        if surv_lab is not None and plane_lab_median is not None:
            comp_lab = np.median(surv_lab[c_idx], axis=0)
            delta_e = float(np.linalg.norm(comp_lab - plane_lab_median))
            color_factor = 1.0 + 2.2 * min(1.0, delta_e / 32.0)

        size_factor = (max(comp_area, 1e-3) ** 0.32) * math.log1p(cnt)
        score = size_factor * centrality * rim_factor * (0.30 + 0.70 * elev_ratio) * normal_div * color_factor

        if score > best_score:
            best_score = score
            best_comp = cid

    if best_comp < 0:
        best_comp = int(np.argmax(comp_counts))

    win_mask = f_comp == best_comp
    win_faces = c_faces[win_mask]
    win_lab = surv_lab[win_mask] if surv_lab is not None else None

    # Surgical collar trim: strip any carpet/table-colored skirt fused onto the part's bottom
    if support_plane_detected and win_lab is not None and plane_lab_median is not None and len(win_faces) >= 80:
        wv_idx = np.unique(win_faces.reshape(-1))
        wz_min = float(c_verts[wv_idx, 2].min())
        wz_max = float(c_verts[wv_idx, 2].max())
        wz_span = max(wz_max - wz_min, 1e-3)
        wf_z = np.mean(c_verts[win_faces, 2], axis=1)
        upper_mask = wf_z >= wz_min + 0.25 * wz_span
        if int(np.sum(upper_mask)) >= 25:
            part_lab_median = np.median(win_lab[upper_mask], axis=0)
            part_plane_de = float(np.linalg.norm(part_lab_median - plane_lab_median))
            if part_plane_de >= 18.0:
                d_to_plane = np.linalg.norm(win_lab - plane_lab_median[None, :], axis=1)
                d_to_part = np.linalg.norm(win_lab - part_lab_median[None, :], axis=1)
                collar = (wf_z <= wz_min + 0.16 * wz_span) & (d_to_plane < 0.70 * d_to_part)
                if int(np.sum(~collar)) >= max(40, int(0.45 * len(win_faces))):
                    win_faces = win_faces[~collar]

    # Geometry-only base-rim trim (works even when face_lab is None / 0 textures):
    # Strips thin circular floor skirts (z <= base_z + 4 mm) protruding > 2 mm outside
    # the 2D convex hull of the elevated part body (z > base_z + 8 mm).
    if len(win_faces) >= 40:
        wv_idx2 = np.unique(win_faces.reshape(-1))
        wz_min2 = float(c_verts[wv_idx2, 2].min())
        wz_max2 = float(c_verts[wv_idx2, 2].max())
        base_z_ref = plane_z0 if (support_plane_detected and plane_z0 <= wz_min2 + 2.0) else wz_min2
        if (wz_max2 - base_z_ref) >= 12.0:
            elev_pts_xy = c_verts[wv_idx2][c_verts[wv_idx2, 2] > base_z_ref + 8.0, :2]
            if len(elev_pts_xy) >= 8:
                from scipy.spatial import ConvexHull

                try:
                    hull = ConvexHull(elev_pts_xy)
                except Exception:
                    hull = None
                if hull is not None and len(hull.vertices) >= 3:
                    wf_z_mean2 = np.mean(c_verts[win_faces, 2], axis=1)
                    wf_z_max2 = np.max(c_verts[win_faces, 2], axis=1)
                    low_mask = (wf_z_mean2 <= base_z_ref + 4.0) & (wf_z_max2 <= base_z_ref + 6.0)
                    low_indices = np.flatnonzero(low_mask)
                    if len(low_indices) > 0:
                        low_xy = np.mean(c_verts[win_faces[low_indices], :2], axis=1)  # (L, 2)
                        # Outward half-space check: strictly outside hull iff max_h(a*x + b*y + c) > 0
                        eq = hull.equations  # (H, 3), unit outward normal in [:, :2]
                        signed_h = low_xy @ eq[:, :2].T + eq[:, 2][None, :]
                        outside_sub = np.flatnonzero(np.max(signed_h, axis=1) > 0.0)
                        if len(outside_sub) > 0:
                            # Exact 2D Euclidean distance from each exterior point to hull polygon edges
                            h_verts = elev_pts_xy[hull.vertices]  # (H, 2)
                            a_seg = h_verts
                            b_seg = np.roll(h_verts, -1, axis=0)
                            ab = b_seg - a_seg  # (H, 2)
                            ab_sq = np.maximum(np.sum(ab * ab, axis=1), 1e-12)  # (H,)
                            pts_out = low_xy[outside_sub]  # (M, 2)
                            ap = pts_out[:, None, :] - a_seg[None, :, :]  # (M, H, 2)
                            t_proj = np.clip(np.sum(ap * ab[None, :, :], axis=2) / ab_sq[None, :], 0.0, 1.0)
                            closest = a_seg[None, :, :] + t_proj[:, :, None] * ab[None, :, :]
                            dists_mm = np.min(np.linalg.norm(pts_out[:, None, :] - closest, axis=2), axis=1)
                            rim_trim_idx = low_indices[outside_sub[dists_mm > 2.0]]
                            if len(rim_trim_idx) > 0 and (len(win_faces) - len(rim_trim_idx)) >= max(
                                40, int(0.45 * len(win_faces))
                            ):
                                keep_rim = np.ones(len(win_faces), dtype=bool)
                                keep_rim[rim_trim_idx] = False
                                win_faces = win_faces[keep_rim]

    final_v_idx, final_inv = np.unique(win_faces.reshape(-1), return_inverse=True)
    part_mesh = trimesh.Trimesh(
        vertices=c_verts[final_v_idx].copy(),
        faces=final_inv.reshape(-1, 3),
        process=True,
    )

    # Keep largest component after collar trim
    comps = part_mesh.split(only_watertight=False)
    if len(comps) > 1:
        comps.sort(key=lambda m: len(m.faces), reverse=True)
        part_mesh = comps[0]

    # Rigidly align handheld part's XY yaw to its principal horizontal axes & center at XY=(0,0)
    # so exported STL sits straight on the 3D printer build plate and AABB matches true L x W x H!
    pv = np.asarray(part_mesh.vertices, dtype=np.float64).copy()
    xy_mean = pv[:, :2].mean(axis=0)
    xy_centered = pv[:, :2] - xy_mean
    cov_xy = (xy_centered.T @ xy_centered) / max(len(pv), 1)
    ev, evec = np.linalg.eigh(cov_xy)
    ord_xy = np.argsort(ev)[::-1]
    R_xy_pca = evec[:, ord_xy]
    if np.linalg.det(R_xy_pca) < 0:
        R_xy_pca[:, 1] *= -1.0
    pv[:, :2] = xy_centered @ R_xy_pca
    part_mesh.vertices = pv

    closure_info: Dict[str, Any] = {"closure_method": "none", "is_watertight": bool(part_mesh.is_watertight)}
    if close_watertight:
        part_mesh, closure_info = close_mesh_watertight(
            part_mesh,
            taubin_iterations=taubin_iterations,
        )
    else:
        min_z = float(part_mesh.vertices[:, 2].min())
        part_mesh.vertices[:, 2] -= min_z

    diag = {
        "support_plane_removed": bool(support_plane_detected),
        "support_z_margin_mm": round(float(z_cut_applied), 3),
        "components_evaluated": int(evaluated),
        "selected_component_score": round(float(best_score), 3) if best_score > 0 else 0.0,
        "closure_method": closure_info["closure_method"],
        "is_watertight": bool(part_mesh.is_watertight),
    }
    return part_mesh, diag


def rescale_session_mesh(
    output_dir: Path,
    *,
    known_dimension_mm: float,
    axis: str = "longest",
    measured_mm: Optional[float] = None,
    measure_stl: Optional[Path] = None,
) -> Dict[str, Any]:
    """Uniformly rescale a reconstructed session mesh to match a known physical dimension (mm).

    Updates `calibrated_part_mm.{stl,obj,ply}` and `metrology_report.json` cleanly.
    `measure_stl` is the model the user sees, when that is an edited part: its size is compared with the known
    dimension. The result's `transform` says how points moved, so other meshes can follow.
    """
    if not isinstance(known_dimension_mm, (int, float)) or not math.isfinite(float(known_dimension_mm)):
        raise ValueError("known_dimension_mm must be a finite positive number")
    known_mm = float(known_dimension_mm)
    if known_mm <= 0.05 or known_mm > 50_000.0:
        raise ValueError("known_dimension_mm must be between 0.05 and 50000 mm")

    axis_norm = str(axis or "longest").strip().lower()
    if axis_norm not in ("longest", "x", "y", "z"):
        raise ValueError("axis must be one of: longest, x, y, z")

    stl_path = output_dir / "calibrated_part_mm.stl"
    if not stl_path.exists():
        raise FileNotFoundError("No reconstructed STL found in session output directory")

    mesh = trimesh.load(str(stl_path), force="mesh")
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise ValueError("Reconstructed STL mesh is empty or invalid")

    prev_ext = np.asarray(mesh.extents, dtype=np.float64)
    prev_dims = {
        "x": round(float(prev_ext[0]), 2),
        "y": round(float(prev_ext[1]), 2),
        "z": round(float(prev_ext[2]), 2),
    }

    seen = trimesh.load(str(measure_stl), force="mesh") if measure_stl is not None else mesh
    seen_ext = np.asarray(seen.extents, dtype=np.float64)
    if measured_mm is not None:
        if not isinstance(measured_mm, (int, float)) or not math.isfinite(float(measured_mm)) or float(measured_mm) <= 1e-4:
            raise ValueError("measured_mm must be a finite positive number")
        ref_dim = float(measured_mm)
    elif axis_norm == "longest":
        try:
            obb_box = seen.bounding_box_oriented
            prim = getattr(obb_box, "primitive", None)
            obb_ext = np.asarray(prim.extents if prim is not None else obb_box.extents, dtype=np.float64)
            ref_dim = float(np.max(obb_ext))
        except Exception:
            ref_dim = float(np.max(seen_ext))
    elif axis_norm == "x":
        ref_dim = float(seen_ext[0])
    elif axis_norm == "y":
        ref_dim = float(seen_ext[1])
    else:
        ref_dim = float(seen_ext[2])

    if not math.isfinite(ref_dim) or ref_dim <= 1e-6:
        raise ValueError(f"Current mesh extent along '{axis_norm}' is zero; cannot rescale")

    scale_mult = known_mm / ref_dim
    if not math.isfinite(scale_mult) or scale_mult <= 1e-4 or scale_mult >= 1e4:
        raise ValueError("Computed scale factor is outside safe bounds (1e-4 .. 1e4)")

    # Rescale around XY centroid while keeping resting base cleanly seated at Z = 0
    v = np.asarray(mesh.vertices, dtype=np.float64).copy()
    xy_c = v[:, :2].mean(axis=0)
    z_min = float(v[:, 2].min())
    v[:, :2] = (v[:, :2] - xy_c) * scale_mult + xy_c
    v[:, 2] = (v[:, 2] - z_min) * scale_mult
    mesh.vertices = v

    obj_path = output_dir / "calibrated_part_mm.obj"
    ply_path = output_dir / "calibrated_part_mm.ply"
    mesh.export(stl_path)
    mesh.export(obj_path)
    mesh.export(ply_path)

    new_ext = np.asarray(mesh.extents, dtype=np.float64)
    new_dims = {
        "x": round(float(new_ext[0]), 2),
        "y": round(float(new_ext[1]), 2),
        "z": round(float(new_ext[2]), 2),
    }
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 3) if mesh.is_watertight else None
    area_cm2 = round(float(mesh.area) / 100.0, 2)

    report_path = output_dir / "metrology_report.json"
    report: Dict[str, Any] = {}
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text())
        except Exception:
            report = {}

    prev_scale = float(report.get("scale_factor_applied") or 1000.0)
    report.update({
        "calibrated": True,
        "calibration_method": "handheld_known_dimension",
        "scale_factor_applied": round(prev_scale * scale_mult, 6),
        "rescale_multiplier": round(scale_mult, 6),
        "known_dimension_calibration": {
            "known_dimension_mm": round(known_mm, 3),
            "axis": axis_norm,
            "measured_mm": round(ref_dim, 3),
            "multiplier": round(scale_mult, 6),
        },
        "dimensions_mm": new_dims,
        "triangle_count": int(len(mesh.faces)),
        "vertex_count": int(len(mesh.vertices)),
        "is_watertight": bool(mesh.is_watertight),
        "volume_cm3": vol_cm3,
        "surface_area_cm2": area_cm2,
        "outputs": {
            **(report.get("outputs") or {}),
            "stl": str(stl_path),
            "obj": str(obj_path),
            "ply": str(ply_path),
        },
    })
    report_path.write_text(json.dumps(report, indent=2))

    return {
        "ok": True,
        "scale_factor": round(scale_mult, 6),
        "previous_dimensions_mm": prev_dims,
        "dimensions_mm": new_dims,
        "metrology": report,
        "transform": {
            "scale": scale_mult,
            "old_origin": [float(xy_c[0]), float(xy_c[1]), z_min],
            "new_origin": [float(xy_c[0]), float(xy_c[1]), 0.0],
        },
    }


_CALIPER_BACKUP_META = "_caliper_rescale_backup.json"
_CALIPER_BACKUP_STL = "_caliper_backup_calibrated_part_mm.stl"
_CALIPER_DERIVED_FILES = (
    "print_ready_cad_mm.stl",
    "rebuilt_cad_mm.stl",
    "stitched_full_360_mm.stl",
    "edited_part_mm.stl",
)


def _parse_caliper_point(raw: Any, label: str) -> np.ndarray:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise ValueError(f"{label} must be a 3-element [x, y, z] list")
    vals: List[float] = []
    for coord in raw:
        if isinstance(coord, bool) or not isinstance(coord, (int, float)):
            raise ValueError(f"{label} coordinates must be finite numbers")
        f = float(coord)
        if not math.isfinite(f):
            raise ValueError(f"{label} coordinates must be finite numbers")
        vals.append(f)
    return np.asarray(vals, dtype=np.float64)


def _reject_path_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}")


def rescale_session_mesh_caliper(
    output_dir: Path,
    *,
    point_a: Sequence[float],
    point_b: Sequence[float],
    true_distance_mm: float,
    previous_session_metrology: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Uniformly rescale `calibrated_part_mm.stl` from a 2-point 3D caliper measurement.

    Saves an atomic pre-scale backup inside `output_dir` (refusing symlinks), marks
    existing derived outputs outdated, sets `calibration_source = "caliper_2pt"`,
    and supports one-click restore via :func:`undo_caliper_rescale`.
    """
    pa = _parse_caliper_point(point_a, "point_a")
    pb = _parse_caliper_point(point_b, "point_b")

    if isinstance(true_distance_mm, bool) or not isinstance(true_distance_mm, (int, float)):
        raise ValueError("true_distance_mm must be a finite positive number")
    true_mm = float(true_distance_mm)
    if not math.isfinite(true_mm) or true_mm <= 0.0 or true_mm > 50_000.0:
        raise ValueError("true_distance_mm must be > 0 and <= 50000 mm")

    measured_mm = float(np.linalg.norm(pb - pa))
    if not math.isfinite(measured_mm) or measured_mm < 0.1:
        raise ValueError("Caliper points must be at least 0.1 mm apart")

    scale_factor = true_mm / measured_mm
    if not math.isfinite(scale_factor) or scale_factor < 0.05 or scale_factor > 20.0:
        raise ValueError("Computed scale factor is outside safe caliper bounds (0.05 .. 20.0)")

    _reject_path_symlink(output_dir, "output directory")
    stl_path = output_dir / "calibrated_part_mm.stl"
    _reject_path_symlink(stl_path, "calibrated_part_mm.stl")
    if not stl_path.is_file():
        raise FileNotFoundError("No reconstructed STL found in session output directory")

    mesh = trimesh.load(str(stl_path), force="mesh")
    if not isinstance(mesh, trimesh.Trimesh) or len(mesh.faces) == 0:
        raise ValueError("Reconstructed STL mesh is empty or invalid")

    before_ext = np.asarray(mesh.extents, dtype=np.float64)
    before_dims = {
        "x": round(float(before_ext[0]), 2),
        "y": round(float(before_ext[1]), 2),
        "z": round(float(before_ext[2]), 2),
    }

    report_path = output_dir / "metrology_report.json"
    _reject_path_symlink(report_path, "metrology_report.json")
    prior_report: Optional[Dict[str, Any]] = None
    if report_path.is_file():
        try:
            loaded_rep = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(loaded_rep, dict):
                prior_report = loaded_rep
        except Exception:
            prior_report = None

    # Save pre-scale backup safely inside output_dir (refusing symlinks)
    backup_stl = output_dir / _CALIPER_BACKUP_STL
    backup_meta = output_dir / _CALIPER_BACKUP_META
    _reject_path_symlink(backup_stl, "caliper backup STL")
    _reject_path_symlink(backup_meta, "caliper backup metadata")

    tmp_bak_stl = output_dir / f".{_CALIPER_BACKUP_STL}.{os.getpid()}.tmp"
    _reject_path_symlink(tmp_bak_stl, "caliper backup STL temp")
    shutil.copy2(stl_path, tmp_bak_stl)
    os.replace(tmp_bak_stl, backup_stl)

    backup_payload = {
        "version": 1,
        "before_extents_mm": before_dims,
        "prior_metrology_report": prior_report,
        "prior_session_metrology": previous_session_metrology,
    }
    tmp_bak_meta = output_dir / f".{_CALIPER_BACKUP_META}.{os.getpid()}.tmp"
    _reject_path_symlink(tmp_bak_meta, "caliper backup metadata temp")
    tmp_bak_meta.write_text(json.dumps(backup_payload, indent=2), encoding="utf-8")
    os.replace(tmp_bak_meta, backup_meta)

    # Rescale around XY centroid while keeping resting base cleanly seated at Z = 0
    v = np.asarray(mesh.vertices, dtype=np.float64).copy()
    xy_c = v[:, :2].mean(axis=0)
    z_min = float(v[:, 2].min())
    v[:, :2] = (v[:, :2] - xy_c) * scale_factor + xy_c
    v[:, 2] = (v[:, 2] - z_min) * scale_factor
    mesh.vertices = v

    obj_path = output_dir / "calibrated_part_mm.obj"
    ply_path = output_dir / "calibrated_part_mm.ply"
    for target_p, label in ((obj_path, "calibrated_part_mm.obj"), (ply_path, "calibrated_part_mm.ply")):
        _reject_path_symlink(target_p, label)

    tmp_stl = output_dir / f".calibrated_part_mm.{os.getpid()}.stl"
    _reject_path_symlink(tmp_stl, "temp STL")
    mesh.export(tmp_stl)
    os.replace(tmp_stl, stl_path)
    mesh.export(obj_path)
    mesh.export(ply_path)

    after_ext = np.asarray(mesh.extents, dtype=np.float64)
    after_dims = {
        "x": round(float(after_ext[0]), 2),
        "y": round(float(after_ext[1]), 2),
        "z": round(float(after_ext[2]), 2),
    }
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 3) if mesh.is_watertight else None
    area_cm2 = round(float(mesh.area) / 100.0, 2)

    derived_outdated = [
        name
        for name in _CALIPER_DERIVED_FILES
        if (output_dir / name).is_file() and not (output_dir / name).is_symlink()
    ]

    report: Dict[str, Any] = dict(prior_report or {})
    prev_scale = float(report.get("scale_factor_applied") or 1000.0)
    report.update({
        "calibrated": True,
        "calibration_method": "caliper_2pt",
        "calibration_source": "caliper_2pt",
        "scale_factor_applied": round(prev_scale * scale_factor, 6),
        "rescale_multiplier": round(scale_factor, 6),
        "caliper_2pt_calibration": {
            "point_a": [round(float(x), 4) for x in pa.tolist()],
            "point_b": [round(float(x), 4) for x in pb.tolist()],
            "measured_mm": round(measured_mm, 4),
            "true_distance_mm": round(true_mm, 4),
            "scale_factor": round(scale_factor, 6),
        },
        "derived_outputs_outdated": bool(derived_outdated),
        "derived_outdated": derived_outdated,
        "dimensions_mm": after_dims,
        "triangle_count": int(len(mesh.faces)),
        "vertex_count": int(len(mesh.vertices)),
        "is_watertight": bool(mesh.is_watertight),
        "volume_cm3": vol_cm3,
        "surface_area_cm2": area_cm2,
        "outputs": {
            **(report.get("outputs") or {}),
            "stl": str(stl_path),
            "obj": str(obj_path),
            "ply": str(ply_path),
        },
    })
    tmp_rep = output_dir / f".metrology_report.{os.getpid()}.tmp"
    _reject_path_symlink(tmp_rep, "temp metrology report")
    tmp_rep.write_text(json.dumps(report, indent=2), encoding="utf-8")
    os.replace(tmp_rep, report_path)

    return {
        "ok": True,
        "measured_mm": round(measured_mm, 4),
        "true_distance_mm": round(true_mm, 4),
        "scale_factor": round(scale_factor, 6),
        "before_extents_mm": before_dims,
        "after_extents_mm": after_dims,
        "calibration_source": "caliper_2pt",
        "derived_outdated": derived_outdated,
        "can_undo": True,
        "metrology": report,
    }


def undo_caliper_rescale(output_dir: Path) -> Dict[str, Any]:
    """Restore the pre-caliper-rescale STL and metrology metadata atomically."""
    _reject_path_symlink(output_dir, "output directory")
    backup_stl = output_dir / _CALIPER_BACKUP_STL
    backup_meta = output_dir / _CALIPER_BACKUP_META
    _reject_path_symlink(backup_stl, "caliper backup STL")
    _reject_path_symlink(backup_meta, "caliper backup metadata")

    if not backup_stl.is_file() or not backup_meta.is_file():
        raise FileNotFoundError("No 2-point caliper rescale backup available to undo")

    meta = json.loads(backup_meta.read_text(encoding="utf-8"))
    if not isinstance(meta, dict):
        raise ValueError("Corrupt caliper rescale backup metadata")

    stl_path = output_dir / "calibrated_part_mm.stl"
    obj_path = output_dir / "calibrated_part_mm.obj"
    ply_path = output_dir / "calibrated_part_mm.ply"
    report_path = output_dir / "metrology_report.json"
    for target_p, label in (
        (stl_path, "calibrated_part_mm.stl"),
        (obj_path, "calibrated_part_mm.obj"),
        (ply_path, "calibrated_part_mm.ply"),
        (report_path, "metrology_report.json"),
    ):
        _reject_path_symlink(target_p, label)

    tmp_restore = output_dir / f".restore_calibrated_part_mm.{os.getpid()}.stl"
    _reject_path_symlink(tmp_restore, "temp restore STL")
    shutil.copy2(backup_stl, tmp_restore)
    os.replace(tmp_restore, stl_path)

    restored_mesh = trimesh.load(str(stl_path), force="mesh")
    restored_mesh.export(obj_path)
    restored_mesh.export(ply_path)
    ext = np.asarray(restored_mesh.extents, dtype=np.float64)
    restored_dims = {
        "x": round(float(ext[0]), 2),
        "y": round(float(ext[1]), 2),
        "z": round(float(ext[2]), 2),
    }

    prior_report = meta.get("prior_metrology_report")
    if isinstance(prior_report, dict):
        tmp_rep = output_dir / f".metrology_report.{os.getpid()}.tmp"
        _reject_path_symlink(tmp_rep, "temp metrology report")
        tmp_rep.write_text(json.dumps(prior_report, indent=2), encoding="utf-8")
        os.replace(tmp_rep, report_path)
    elif report_path.is_file():
        report_path.unlink()

    backup_stl.unlink(missing_ok=True)
    backup_meta.unlink(missing_ok=True)

    return {
        "ok": True,
        "restored": True,
        "can_undo": False,
        "dimensions_mm": restored_dims,
        "metrology": meta.get("prior_session_metrology") or prior_report,
    }


_ALLOWED_DEPTH_SOURCES = frozenset({"truedepth", "lidar", "mvs"})


def _normalize_optional_depth_source(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    val = str(raw).strip().lower()
    if not val:
        return None
    if val not in _ALLOWED_DEPTH_SOURCES:
        raise ValueError(
            f"Unsupported depth_source {raw!r}; expected one of {sorted(_ALLOWED_DEPTH_SOURCES)} or None"
        )
    return val


def calibrate_led_directions_from_sphere(
    images: Sequence[np.ndarray],
    sphere_center_px: Tuple[float, float],
    sphere_radius_px: float,
    *,
    mode: str = "matte",
    led_masks: Optional[Sequence[int]] = None,
    highlight_threshold_frac: float = 0.92,
) -> Dict[str, Any]:
    """Calibrate per-LED 3D unit light directions in OpenCV camera coordinates from a sphere.

    OpenCV camera frame (`+X` right, `+Y` down, `+Z` forward; visible normals & front-hemisphere
    LED directions have `z < 0`):
      - `mode="matte"`: Solves least-squares Lambertian shading `N @ g_k = I_k` across the
        known sphere normals inside `r <= 0.90 * R` (with 1-pass MAD outlier rejection).
      - `mode="chrome"`: Locates the specular highlight centroid `(hx, hy)` on a mirror sphere
        and applies exact specular reflection `l = 2 (n . v) n - v` with `v = [0, 0, -1]`.
    """
    mode_clean = str(mode or "matte").strip().lower()
    if mode_clean not in ("matte", "chrome"):
        raise ValueError(f"Unsupported sphere calibration mode {mode!r}; expected 'matte' or 'chrome'")
    n_leds = len(images)
    if n_leds < 3:
        raise ValueError(f"LED calibration requires at least 3 images (got {n_leds})")
    if led_masks is not None and len(led_masks) != n_leds:
        raise ValueError(f"led_masks length ({len(led_masks)}) must match images ({n_leds})")

    if len(sphere_center_px) != 2:
        raise ValueError("sphere_center_px must be a (cx, cy) pair")
    cx, cy = float(sphere_center_px[0]), float(sphere_center_px[1])
    radius = float(sphere_radius_px)
    if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(radius) and radius >= 4.0):
        raise ValueError(f"Invalid sphere geometry: center=({cx}, {cy}), radius={radius}")

    frac = float(highlight_threshold_frac)
    if not (math.isfinite(frac) and 0.50 <= frac <= 0.999):
        raise ValueError(f"highlight_threshold_frac must be in [0.50, 0.999], got {highlight_threshold_frac}")

    first = np.asarray(images[0])
    if first.ndim not in (2, 3) or first.shape[0] < 8 or first.shape[1] < 8:
        raise ValueError("Calibration sphere images must be valid 2D grayscale or 3D RGB arrays")
    h, w = int(first.shape[0]), int(first.shape[1])

    # Precompute pixel grid inside the sphere bounding box only (low peak RAM!)
    x0 = max(0, int(math.floor(cx - radius)))
    x1 = min(w, int(math.ceil(cx + radius)) + 1)
    y0 = max(0, int(math.floor(cy - radius)))
    y1 = min(h, int(math.ceil(cy + radius)) + 1)
    if (x1 - x0) < 6 or (y1 - y0) < 6:
        raise ValueError("Calibration sphere does not overlap the image bounds sufficiently")

    yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float64)
    nx_grid = (xx - cx) / radius
    ny_grid = (yy - cy) / radius
    r2_grid = nx_grid * nx_grid + ny_grid * ny_grid
    disk_r2_limit = 0.81 if mode_clean == "matte" else 0.96  # r <= 0.90*R (matte) / 0.98*R (chrome)
    in_disk = r2_grid < disk_r2_limit
    if int(np.sum(in_disk)) < 25:
        raise ValueError("Too few valid interior pixels inside the calibration sphere disk")

    nz_disk = -np.sqrt(np.maximum(1.0 - r2_grid[in_disk], 1e-9))
    N_disk = np.column_stack([nx_grid[in_disk], ny_grid[in_disk], nz_disk])  # (P, 3) OpenCV normals

    def _to_linear_luma_roi(img: np.ndarray) -> np.ndarray:
        arr = np.asarray(img)
        if arr.shape[:2] != (h, w):
            raise ValueError(f"All calibration sphere images must share shape ({h}, {w}), got {arr.shape[:2]}")
        roi = arr[y0:y1, x0:x1]
        if roi.ndim == 3:
            rgb_f = roi[:, :, :3].astype(np.float64)
            if roi.dtype == np.uint8:
                rgb_f /= 255.0
                rgb_f = np.where(rgb_f <= 0.04045, rgb_f / 12.92, np.power((rgb_f + 0.055) / 1.055, 2.4))
            luma = 0.2126 * rgb_f[:, :, 0] + 0.7152 * rgb_f[:, :, 1] + 0.0722 * rgb_f[:, :, 2]
        else:
            luma = roi.astype(np.float64)
            if roi.dtype == np.uint8:
                luma /= 255.0
                luma = np.where(luma <= 0.04045, luma / 12.92, np.power((luma + 0.055) / 1.055, 2.4))
        if not np.all(np.isfinite(luma)):
            raise ValueError("Calibration sphere image contains non-finite pixel values")
        return luma

    dirs_out: List[List[float]] = []
    residuals_out: List[float] = []

    for idx, img in enumerate(images):
        luma = _to_linear_luma_roi(img)
        vals = luma[in_disk]
        vmax = float(np.max(vals))
        if vmax <= 1e-6:
            raise ValueError(f"Calibration sphere image {idx} has zero signal inside the sphere disk")

        if mode_clean == "chrome":
            # Locate bright specular highlight centroid inside the chrome sphere disk
            hi_mask = vals >= (frac * vmax)
            hi_weights = np.maximum(vals[hi_mask] - frac * vmax * 0.5, 1e-9)
            n_hi = N_disk[hi_mask]
            n_mean = np.sum(n_hi * hi_weights[:, None], axis=0) / float(np.sum(hi_weights))
            n_norm = float(np.linalg.norm(n_mean))
            if n_norm <= 1e-8 or not np.all(np.isfinite(n_mean)):
                raise ValueError(f"Failed to locate valid specular highlight in chrome sphere image {idx}")
            n_unit = n_mean / n_norm
            # Exact reflection l = 2 * (n . v) * n - v with v = [0, 0, -1]
            v_cam = np.array([0.0, 0.0, -1.0], dtype=np.float64)
            l_vec = 2.0 * float(np.dot(n_unit, v_cam)) * n_unit - v_cam
            l_norm = float(np.linalg.norm(l_vec))
            if l_norm <= 1e-8 or not np.all(np.isfinite(l_vec)):
                raise ValueError(f"Degenerate chrome sphere light direction for image {idx}")
            l_unit = l_vec / l_norm
            # Angular spread of highlight pixels as residual indicator
            spread_rms = float(np.sqrt(np.mean(np.sum((n_hi - n_unit[None, :]) ** 2, axis=1))))
            residuals_out.append(round(spread_rms, 6))
        else:
            # Matte Lambertian least-squares solve over lit, non-saturated interior pixels
            lit = (vals >= 0.08 * vmax) & (vals <= 0.97 * vmax)
            if int(np.sum(lit)) < 16:
                lit = vals >= 0.05 * vmax
            if int(np.sum(lit)) < 12:
                raise ValueError(f"Insufficient lit pixels on matte calibration sphere in image {idx}")

            N_lit = N_disk[lit]
            I_lit = vals[lit]
            g, _, _, _ = np.linalg.lstsq(N_lit, I_lit, rcond=None)
            pred0 = N_lit @ g
            err0 = np.abs(I_lit - pred0)
            # 1-pass MAD robust trim against cast shadows / weak specular glints
            med_e = float(np.median(err0))
            mad_e = float(np.median(np.abs(err0 - med_e)))
            inl = err0 <= max(0.02 * vmax, med_e + 3.0 * 1.4826 * mad_e)
            if int(np.sum(inl)) >= 12:
                g, _, _, _ = np.linalg.lstsq(N_lit[inl], I_lit[inl], rcond=None)
                pred_f = N_lit[inl] @ g
                rms_res = float(np.sqrt(np.mean((I_lit[inl] - pred_f) ** 2))) / vmax
            else:
                rms_res = float(np.sqrt(np.mean(err0 ** 2))) / vmax

            g_norm = float(np.linalg.norm(g))
            if g_norm <= 1e-8 or not np.all(np.isfinite(g)):
                raise ValueError(f"Degenerate matte sphere light fit for image {idx}")
            l_unit = g / g_norm
            residuals_out.append(round(rms_res, 6))

        if l_unit[2] >= 0.0:
            raise ValueError(
                f"Calibrated LED {idx} direction points behind camera (lz={l_unit[2]:.4f}); check sphere mask/lighting"
            )
        dirs_out.append([round(float(x), 8) for x in l_unit.tolist()])

    by_mask: Optional[Dict[str, List[float]]] = None
    if led_masks is not None:
        by_mask = {}
        for m_val, d_vec in zip(led_masks, dirs_out, strict=True):
            if isinstance(m_val, bool) or not isinstance(m_val, (int, np.integer)) or not (1 <= int(m_val) <= 15):
                raise ValueError(f"Invalid led_mask value in led_masks: {m_val!r}")
            by_mask[str(int(m_val))] = d_vec

    return {
        "mode": mode_clean,
        "led_count": n_leds,
        "led_directions_cam": dirs_out,
        "led_directions_by_mask": by_mask,
        "per_led_residual": residuals_out,
        "mean_residual": round(float(np.mean(residuals_out)), 6),
        "sphere_center_px": [round(cx, 3), round(cy, 3)],
        "sphere_radius_px": round(radius, 3),
    }


def _layout_ring_geometry(layout: Dict[str, Any]) -> Tuple[float, float]:
    """Return `(marker_ring_radius_mm, marker_size_mm)` for circular or square mat layouts."""
    raw_r = layout.get("ring_radius_mm")
    ring_r = 0.0
    if raw_r is not None and not isinstance(raw_r, bool):
        try:
            rv = float(raw_r)
            if math.isfinite(rv) and rv > 0.0:
                ring_r = rv
        except (TypeError, ValueError):
            pass
    if ring_r <= 0.0:
        radii = [
            math.hypot(float(m["center_mm"][0]), float(m["center_mm"][1]))
            for m in (layout.get("markers") or {}).values()
            if isinstance(m, dict) and isinstance(m.get("center_mm"), (list, tuple)) and len(m["center_mm"]) >= 2
        ]
        ring_r = float(np.median(radii)) if radii else 80.0
    raw_sz = layout.get("marker_size_mm")
    if raw_sz is None:
        raw_sz = (layout.get("preset") or {}).get("marker_size_mm")
    try:
        marker_sz = float(raw_sz) if raw_sz is not None else 22.0
    except (TypeError, ValueError):
        marker_sz = 22.0
    return ring_r, max(4.0, marker_sz)


def _detect_platter_ring_stats(
    verts_mm: np.ndarray,
    faces: np.ndarray,
    layout: Dict[str, Any],
    *,
    min_faces: int = 150,
) -> Dict[str, Any]:
    """Detect whether a reconstructed turntable platter ring is present around the origin."""
    ring_r, marker_sz = _layout_ring_geometry(layout)
    part_zone_r = 0.5 * float(layout.get("part_zone_diameter_mm") or 108.0)
    r_lo = max(part_zone_r * 0.50, 0.48 * ring_r, 60.0 if ring_r >= 100.0 else 40.0)
    r_hi = ring_r + 35.0
    if len(faces) < min_faces or len(verts_mm) < 16:
        return {"has_platter": False, "face_count": 0, "r_lo": r_lo, "r_hi": r_hi, "ring_r": ring_r, "marker_sz": marker_sz}

    fv = verts_mm[faces]
    fn = np.cross(fv[:, 1] - fv[:, 0], fv[:, 2] - fv[:, 0])
    fn_len = np.linalg.norm(fn, axis=1)
    nz = np.divide(fn[:, 2], fn_len, out=np.zeros_like(fn_len), where=fn_len > 1e-12)
    f_center = np.mean(fv, axis=1)
    f_r = np.hypot(f_center[:, 0], f_center[:, 1])
    f_z = f_center[:, 2]

    ring_mask = (np.abs(f_z) <= 12.0) & (np.abs(nz) >= 0.85) & (f_r >= r_lo) & (f_r <= r_hi)
    # Prefer upward-facing platter normals; flip sign check if majority faces -Z
    up_cnt = int(np.sum(ring_mask & (nz >= 0.85)))
    dn_cnt = int(np.sum(ring_mask & (nz <= -0.85)))
    if up_cnt >= dn_cnt:
        ring_mask &= nz >= 0.85
    else:
        ring_mask &= nz <= -0.85
    cnt = int(np.sum(ring_mask))
    if cnt < min_faces:
        return {"has_platter": False, "face_count": cnt, "r_lo": r_lo, "r_hi": r_hi, "ring_r": ring_r, "marker_sz": marker_sz}

    return {
        "has_platter": True,
        "face_count": cnt,
        "ring_mask": ring_mask,
        "r_lo": r_lo,
        "r_hi": r_hi,
        "ring_r": ring_r,
        "marker_sz": marker_sz,
    }


def _fit_platter_plane_mad(pts: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float, float]:
    """2-pass MAD-trimmed SVD plane fit returning `(unit_normal_z_pos, centroid, tilt_deg, rms_mm)`."""
    p = np.asarray(pts, dtype=np.float64)
    inliers = np.ones(len(p), dtype=bool)
    normal = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    centroid = p.mean(axis=0)
    rms_mm = 0.0
    for _pass in range(2):
        sub = p[inliers]
        if len(sub) < 12:
            break
        centroid = sub.mean(axis=0)
        _, _, vt = np.linalg.svd(sub - centroid, full_matrices=False)
        normal = vt[-1]
        norm_len = float(np.linalg.norm(normal))
        if norm_len <= 1e-12:
            normal = np.array([0.0, 0.0, 1.0], dtype=np.float64)
            break
        normal /= norm_len
        if normal[2] < 0.0:
            normal = -normal
        dists = np.abs((p - centroid) @ normal)
        med_d = float(np.median(dists))
        mad_d = float(np.median(np.abs(dists - med_d)))
        thresh = max(0.5, med_d + 3.0 * 1.4826 * mad_d)
        next_in = dists <= thresh
        if int(np.sum(next_in)) >= 12:
            inliers = next_in
        sub_d = np.abs((p[inliers] - centroid) @ normal)
        rms_mm = float(np.sqrt(np.mean(sub_d ** 2)))
    tilt_deg = float(math.degrees(math.acos(max(-1.0, min(1.0, float(normal[2]))))))
    return normal, centroid, tilt_deg, rms_mm


def _detect_ortho_aruco_polarity(
    detector: Any,
    gray_img: np.ndarray,
    layout: Dict[str, Any],
    printer_scale_factor: float,
) -> Tuple[Any, Any, int]:
    """Detect ArUco markers on an orthographic mat render across standard/inverted polarity & CLAHE."""
    clahe_obj = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))

    def _run_one_pol(img_g: np.ndarray) -> Tuple[Any, Any, int]:
        c_best, ids_best = detector.detectMarkers(img_g)[:2]
        f_best = [int(v) for v in np.asarray(ids_best).reshape(-1)] if ids_best is not None and len(ids_best) > 0 else []
        l_best = select_matching_layout(layout, f_best, printer_scale_factor=printer_scale_factor) if f_best else layout
        h_best = sum(1 for mid in f_best if str(mid) in l_best["markers"])
        if h_best < 6:
            c_eq, ids_eq = detector.detectMarkers(clahe_obj.apply(img_g))[:2]
            if ids_eq is not None and len(ids_eq) > 0:
                f_eq = [int(v) for v in np.asarray(ids_eq).reshape(-1)]
                l_eq = select_matching_layout(layout, f_eq, printer_scale_factor=printer_scale_factor)
                h_eq = sum(1 for mid in f_eq if str(mid) in l_eq["markers"])
                if h_eq > h_best or (h_eq == h_best and len(f_eq) > len(f_best)):
                    c_best, ids_best, h_best = c_eq, ids_eq, h_eq
        return c_best, ids_best, h_best

    c_std, ids_std, h_std = _run_one_pol(gray_img)
    if h_std < 6:
        c_inv, ids_inv, h_inv = _run_one_pol(cv2.bitwise_not(gray_img))
        if h_inv > h_std:
            return c_inv, ids_inv, h_inv
    return c_std, ids_std, h_std


def _platter_color(
    layout: Dict[str, Any], face_lab: Optional[np.ndarray], face_r: np.ndarray, flat: np.ndarray
) -> Optional[np.ndarray]:
    """The color of the platter or the printed mat, taken outside the part zone: a sheet under the part ends there."""
    if face_lab is None:
        return None
    zone_r, edge_r = 0.5 * float(layout["part_zone_diameter_mm"]), 0.5 * float(layout["outer_border_mm"])
    for low, high in ((zone_r, edge_r), (0.5 * zone_r, zone_r)):  # some scans end before the edge of the platter
        ring = flat & (face_r >= low) & (face_r <= high)
        if int(np.sum(ring)) >= 100:
            return np.median(face_lab[ring], axis=0)
    return None


def _cut_out_part(verts_mm: np.ndarray, faces: np.ndarray, *, keep_largest_component: bool = True) -> trimesh.Trimesh:
    """The faces that belong to the part as a mesh of their own, standing on Z = 0."""
    # Remap vertex indices cleanly
    used_verts, inv_idx = np.unique(faces.reshape(-1), return_inverse=True)
    part_verts = verts_mm[used_verts].copy()
    part_faces = inv_idx.reshape(-1, 3)

    part_mesh = trimesh.Trimesh(vertices=part_verts, faces=part_faces, process=True)

    # Keep largest physical component (effective volume, not triangle count) to drop floating noise specks (M13)
    if keep_largest_component:
        comps = part_mesh.split(only_watertight=False)
        if len(comps) > 1:
            def _comp_size(c: trimesh.Trimesh) -> tuple[float, float, float]:
                if c.is_watertight:
                    eff_vol = abs(float(c.volume))
                else:
                    try:
                        eff_vol = float(c.convex_hull.volume) * 0.5
                    except Exception:
                        ext = np.asarray(c.extents, dtype=np.float64)
                        eff_vol = float(ext[0] * ext[1] * ext[2]) * 0.25
                return (eff_vol, float(c.area), float(np.linalg.norm(c.extents)) if len(c.vertices) else 0.0)

            comps.sort(key=_comp_size, reverse=True)
            part_mesh = comps[0]

    # Clamp resting base cleanly to Z = 0.0 mm
    min_z = float(part_mesh.vertices[:, 2].min())
    part_mesh.vertices[:, 2] -= min_z
    return part_mesh


def _close_part(part_mesh: trimesh.Trimesh) -> Tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Closes the open lower side of a part where that is safe. Returns the part and how it was closed."""
    # H6: Close open mat-resting base into a watertight solid while preserving calibrated geometry
    # and refusing flat-slab bridging across hollow open arches between separate contact ears.
    closure_info: Dict[str, Any] = {"closure_method": "already_watertight" if part_mesh.is_watertight else "open"}
    try:
        trimesh.repair.fix_normals(part_mesh)
        if not part_mesh.is_watertight:
            from backend.cad_cleanup import close_mesh_watertight

            closed_part, closure_info = close_mesh_watertight(part_mesh, taubin_iterations=0)
            if closed_part is not None and len(closed_part.faces) >= 4:
                part_mesh = closed_part
                min_z2 = float(part_mesh.vertices[:, 2].min())
                part_mesh.vertices[:, 2] -= min_z2
    except Exception:
        try:
            if not part_mesh.is_watertight and closure_info.get("closure_method") != "skipped_arch_bridge":
                trimesh.repair.fill_holes(part_mesh)
        except Exception:
            pass
    return part_mesh, closure_info


def calibrate_and_export_mesh(
    raw_mesh_path: Path,
    output_dir: Path,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    z_crop_mm: float = 0.45,
    crop_outside_mat_zone: bool = True,
    keep_largest_component: bool = True,
    manual_scale_override: Optional[float] = None,
    detect_aruco_mat: bool = True,
    preserve_y_up: bool = False,
    rk_poses_path: Optional[Path] = None,
    frame_aruco_poses: Optional[Dict[str, Dict[str, Any]]] = None,
    rig_camera_poses_mm: Optional[Dict[str, Dict[str, Any]]] = None,
    export_alt_formats: bool = True,
    already_calibrated_mm: bool = False,
    verified_rms_mm: Optional[float] = None,
    verified_max_error_mm: Optional[float] = None,
    verified_markers: int = 0,
    depth_source: Optional[str] = None,
    photometric_stereo_meta: Optional[Dict[str, Any]] = None,
    under_part: str = "auto",
) -> Dict:
    """Level, ArUco-calibrate to exact millimeters, crop turntable mat, and export CAD meshes.

    `under_part` says what to do with something the part was standing on: "auto", "remove" or "keep".
    """
    norm_depth_source = _normalize_optional_depth_source(depth_source)
    ps_meta_clean = dict(photometric_stereo_meta) if isinstance(photometric_stereo_meta, dict) else None
    output_dir.mkdir(parents=True, exist_ok=True)
    mesh_file = _find_obj_in_dir(raw_mesh_path)
    if mesh_file is None:
        raise FileNotFoundError(f"Could not find mesh file at {raw_mesh_path}")

    layout = compute_mat_layout(preset_name, printer_scale_factor=printer_scale_factor)

    # Ultra-fast HyperMesh bypass: mesh is already in calibrated world mm (Z-up) from the Metal engine.
    # Skips RANSAC plane leveling, albedo texture loading, ortho ArUco rasterization, and rescaling (< 0.3 s).
    if already_calibrated_mm:
        part_mesh = _load_mesh_geometry_only(mesh_file)
        if len(part_mesh.vertices) == 0 or len(part_mesh.faces) == 0:
            raise ValueError(f"Empty mesh at {mesh_file}")

        verts_fast = np.asarray(part_mesh.vertices, dtype=np.float64).copy()
        faces_fast = np.asarray(part_mesh.faces, dtype=np.int64)
        if manual_scale_override is not None and manual_scale_override > 0:
            verts_fast *= float(manual_scale_override)
            applied_scale = float(manual_scale_override)
        else:
            applied_scale = 1.0
        min_z = float(verts_fast[:, 2].min())
        if abs(min_z) > 1e-9:
            verts_fast[:, 2] -= min_z

        # Binary STL files are unindexed triangle soups (3*F vertices); weld exact float32
        # coincident vertices in O(V log V) so watertightness & volume audits are exact!
        if mesh_file.suffix.lower() == ".stl" or len(verts_fast) >= 3 * len(faces_fast):
            v_q = np.round(verts_fast.astype(np.float32).astype(np.float64), decimals=8)
            v_q[v_q == 0.0] = 0.0
            v_c = np.ascontiguousarray(v_q)
            v_void = v_c.view(np.dtype((np.void, v_c.strides[0]))).ravel()
            _, uniq_idx, inv_idx = np.unique(v_void, return_index=True, return_inverse=True)
            verts_fast = verts_fast[uniq_idx]
            faces_fast = inv_idx[faces_fast]
            part_mesh = trimesh.Trimesh(vertices=verts_fast, faces=faces_fast, process=False)
        else:
            part_mesh.vertices = verts_fast

        # Fast watertight audit (O(F log F) uint64 edge check, zero Trimesh(process=True) rebuild)
        from backend.cad_cleanup import _is_watertight_after_stl_f32

        is_wt = _is_watertight_after_stl_f32(part_mesh)
        if not is_wt:
            try:
                trimesh.repair.fill_holes(part_mesh)
                is_wt = _is_watertight_after_stl_f32(part_mesh)
            except Exception:
                pass
        if is_wt and float(part_mesh.volume) < 0.0:
            part_mesh.invert()

        stl_path = output_dir / "calibrated_part_mm.stl"
        part_mesh.export(stl_path)

        obj_path: Optional[Path] = None
        ply_path: Optional[Path] = None
        if export_alt_formats:
            obj_path = output_dir / "calibrated_part_mm.obj"
            ply_path = output_dir / "calibrated_part_mm.ply"
            part_mesh.export(obj_path)
            part_mesh.export(ply_path)

        extents = np.asarray(part_mesh.extents, dtype=np.float64)
        vol_cm3 = round(abs(float(part_mesh.volume)) / 1000.0, 3) if is_wt else None
        area_cm2 = round(float(part_mesh.area) / 100.0, 2)

        has_verified_rms = (
            verified_rms_mm is not None
            and not isinstance(verified_rms_mm, bool)
            and math.isfinite(float(verified_rms_mm))
            and float(verified_rms_mm) >= 0.0
        )
        ver_max = (
            round(float(verified_max_error_mm), 4)
            if (
                has_verified_rms
                and verified_max_error_mm is not None
                and not isinstance(verified_max_error_mm, bool)
                and math.isfinite(float(verified_max_error_mm))
                and float(verified_max_error_mm) >= 0.0
            )
            else None
        )
        report = {
            "calibrated": bool(has_verified_rms),
            "scale_verified": bool(has_verified_rms),
            "calibration_warning": (
                None
                if has_verified_rms
                else "HyperMesh metric scale was inferred from camera poses and not independently verified on the finished mesh. Verify one dimension with calipers or rebuild with RealityKit ArUco metrology."
            ),
            "calibration_method": "hypermesh_already_calibrated_mm",
            "preset": preset_name,
            "printer_scale_factor": printer_scale_factor,
            "markers_detected_on_mesh": int(verified_markers) if has_verified_rms else 0,
            "markers_total": layout["marker_count"],
            "scale_factor_applied": round(applied_scale, 6),
            "rms_error_mm": round(float(verified_rms_mm), 4) if has_verified_rms else None,
            "max_error_mm": ver_max,
            "pose_direct_calibration": None,
            "handheld_extraction": None,
            "depth_source": norm_depth_source,
            "photometric_stereo": ps_meta_clean,
            "dimensions_mm": {
                "x": round(float(extents[0]), 2),
                "y": round(float(extents[1]), 2),
                "z": round(float(extents[2]), 2),
            },
            "triangle_count": int(len(part_mesh.faces)),
            "vertex_count": int(len(part_mesh.vertices)),
            "is_watertight": bool(is_wt),
            "volume_cm3": vol_cm3,
            "surface_area_cm2": area_cm2,
            "outputs": {
                "stl": str(stl_path),
                "obj": str(obj_path) if obj_path else None,
                "ply": str(ply_path) if ply_path else None,
                "with_mat_obj": None,
                "ortho_debug_png": None,
            },
        }
        (output_dir / "metrology_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report

    calibrated = False
    calibration_method = "uncalibrated_handheld_foreground_extract"
    calibration_warning: Optional[str] = None
    markers_found = 0
    scale_mm_per_unit = 1000.0  # Default assumption if RealityKit meters -> mm
    R_xy = np.eye(2, dtype=np.float64)
    t_xy = np.zeros(2, dtype=np.float64)
    rms_error_mm: Optional[float] = None
    max_error_mm: Optional[float] = None
    debug_ortho_path: Optional[Path] = None
    pose_direct_meta: Optional[Dict[str, Any]] = None
    platter_crop_ctx: Optional[Dict[str, Any]] = None
    platter_crop_diag: Optional[Dict[str, Any]] = None
    under_part_info: Optional[Dict[str, Any]] = None
    under_part_notes: Dict[str, Any] = {}

    # Fast Path: Pose-Direct 3D Umeyama Sim(3) from RealityKit Request.poses paired with EITHER:
    #   (a) 2D ArUco camera centers (when detect_aruco_mat=True; skips 4K albedo + 1600px ortho
    #       unless a reconstructed turntable platter ring is present for Stage-2 refinement), OR
    #   (b) Calibrated bare-platter rig kinematics camera centers (when detect_aruco_mat=False;
    #       permanently eliminates 400-600 mm uncalibrated RealityKit scale drift without mat cropping!).
    pose_direct_res: Optional[Dict[str, Any]] = None
    pose_direct_mode: Optional[str] = None
    if detect_aruco_mat and rk_poses_path is not None and frame_aruco_poses:
        cand_res = solve_pose_direct_aruco_sim3(rk_poses_path, frame_aruco_poses, max_rms_mm=2.0)
        if cand_res is not None and cand_res.get("calibrated"):
            pose_direct_res = cand_res
            pose_direct_mode = "pose_direct_aruco_sim3"
    if (pose_direct_res is None or not pose_direct_res.get("calibrated")) and rk_poses_path is not None and rig_camera_poses_mm:
        cand_res = solve_pose_direct_aruco_sim3(rk_poses_path, rig_camera_poses_mm, max_rms_mm=3.5)
        if cand_res is not None and cand_res.get("calibrated"):
            pose_direct_res = cand_res
            pose_direct_mode = "pose_direct_rig_kinematics_sim3"

    if pose_direct_res is not None and pose_direct_res.get("calibrated"):
        if pose_direct_mode == "pose_direct_rig_kinematics_sim3":
            # Bare-platter scan routes to extract_handheld_foreground_mesh; keep low-res 1024px albedo if present
            mesh, uv, albedo_rgb = _load_mesh_and_albedo(mesh_file, max_albedo_dim=1024)
        else:
            mesh = _load_mesh_geometry_only(mesh_file)
            uv = None
            albedo_rgb = None
        verts = np.asarray(mesh.vertices, dtype=np.float64).copy()
        faces = np.asarray(mesh.faces, dtype=np.int64)

        scale_mm_per_unit = float(pose_direct_res["scale"])
        if manual_scale_override is not None and manual_scale_override > 0:
            scale_mm_per_unit = float(manual_scale_override)
        R_sim3 = np.asarray(pose_direct_res["R"], dtype=np.float64)
        t_sim3 = np.asarray(pose_direct_res["t"], dtype=np.float64)
        verts_mm = (scale_mm_per_unit * (verts @ R_sim3.T)) + t_sim3

        calibrated = True
        calibration_method = str(pose_direct_mode or "pose_direct_aruco_sim3")
        rms_error_mm = float(pose_direct_res["rms_mm"])
        max_error_mm = float(pose_direct_res["max_mm"])
        markers_found = int(pose_direct_res["inlier_poses"]) if pose_direct_mode == "pose_direct_aruco_sim3" else 0
        pose_direct_meta = {
            "matched_poses": int(pose_direct_res["matched_poses"]),
            "inlier_poses": int(pose_direct_res["inlier_poses"]),
            "rms_mm": round(rms_error_mm, 4),
            "max_mm": round(max_error_mm, 4),
            "scale_mm_per_unit": round(scale_mm_per_unit, 6),
        }

        # Stage 2: When a reconstructed platter ring is present on a pose-direct ArUco scan,
        # level the platter exactly to Z=0.000, refine isotropic scale directly against the
        # reconstructed platter's ArUco markers, and enable albedo-aware platter cropping.
        if pose_direct_mode == "pose_direct_aruco_sim3":
            ring_stats = _detect_platter_ring_stats(verts_mm, faces, layout)
            if ring_stats["has_platter"]:
                ring_mask = ring_stats["ring_mask"]
                ring_v_idx = np.unique(faces[ring_mask].reshape(-1))
                p_normal, p_centroid, tilt_deg, plane_rms_mm = _fit_platter_plane_mad(verts_mm[ring_v_idx])
                leveled = False
                if tilt_deg <= 10.0 and plane_rms_mm <= 1.5:
                    R_lvl = rotation_align_vector_to_z(p_normal)
                    # Preserve Stage-1 XY mat origin even on partial/asymmetric platter rings.
                    verts_mm = (verts_mm - p_centroid) @ R_lvl.T + np.array(
                        [p_centroid[0], p_centroid[1], 0.0],
                        dtype=np.float64,
                    )
                    ring_z_med = float(np.median(verts_mm[ring_v_idx, 2]))
                    verts_mm[:, 2] -= ring_z_med
                    leveled = True

                try:
                    _, uv_tex, albedo_tex = _load_mesh_and_albedo(mesh_file, max_albedo_dim=4096)
                    uv = uv_tex if (uv_tex is not None and len(uv_tex) == len(verts_mm)) else None
                    albedo_rgb = albedo_tex if uv is not None else None
                except Exception:
                    uv = None
                    albedo_rgb = None

                ortho_ref_meta: Dict[str, Any] = {
                    "platter_faces": int(ring_stats["face_count"]),
                    "platter_leveled": leveled,
                    "platter_tilt_deg": round(tilt_deg, 4),
                    "platter_plane_rms_mm": round(plane_rms_mm, 4),
                    "ortho_applied": False,
                }
                if uv is not None and albedo_rgb is not None:
                    detector = _get_aruco_detector(layout["dictionary"])
                    ortho_rgb, ortho_info = rasterize_ortho_mat_texture(verts_mm, faces, uv, albedo_rgb, resolution=1600)
                    gray_ortho = cv2.cvtColor(ortho_rgb, cv2.COLOR_RGB2GRAY)
                    o_corners, o_ids, _ = _detect_ortho_aruco_polarity(detector, gray_ortho, layout, printer_scale_factor)
                    debug_img = ortho_rgb.copy()
                    if o_ids is not None and len(o_ids) > 0:
                        layout = select_matching_layout(
                            layout,
                            [int(v) for v in np.asarray(o_ids).reshape(-1)],
                            printer_scale_factor=printer_scale_factor,
                        )
                        markers_map = layout["markers"]
                        upp = ortho_info["units_per_px"]
                        x_min = ortho_info["x_min"]
                        y_max = ortho_info["y_max"]
                        src_xy: List[List[float]] = []
                        dst_xy: List[List[float]] = []
                        matched_o = 0
                        for c_arr, mid_val in zip(o_corners, np.asarray(o_ids).reshape(-1), strict=True):
                            m_spec = markers_map.get(str(int(mid_val)))
                            if m_spec is None:
                                continue
                            matched_o += 1
                            c2d = c_arr.reshape(4, 2)
                            for k in range(4):
                                src_xy.append([x_min + c2d[k, 0] * upp, y_max - c2d[k, 1] * upp])
                                dst_xy.append([m_spec["corners_mm"][k][0], m_spec["corners_mm"][k][1]])
                        ortho_ref_meta["ortho_markers_found"] = matched_o
                        if matched_o >= 4:
                            o_scale, o_R, o_t, o_rms, o_max = solve_umeyama_2d(
                                np.asarray(src_xy, dtype=np.float64),
                                np.asarray(dst_xy, dtype=np.float64),
                            )
                            max_o_rms = 1.2 if matched_o >= 6 else 0.8
                            ortho_ref_meta["ortho_scale_correction"] = round(float(o_scale), 6)
                            ortho_ref_meta["ortho_rms_mm"] = round(float(o_rms), 4)
                            ortho_ref_meta["ortho_max_mm"] = round(float(o_max), 4)
                            ortho_ref_meta["ortho_rms_gate_mm"] = max_o_rms
                            if (
                                manual_scale_override is None
                                and math.isfinite(o_scale)
                                and 0.90 <= o_scale <= 1.10
                                and math.isfinite(o_rms)
                                and o_rms <= max_o_rms
                            ):
                                verts_mm[:, :2] = (o_scale * (verts_mm[:, :2] @ o_R.T)) + o_t
                                verts_mm[:, 2] *= o_scale
                                verts_mm[:, 2] -= float(np.median(verts_mm[ring_v_idx, 2]))
                                scale_mm_per_unit *= float(o_scale)
                                rms_error_mm = float(o_rms)
                                max_error_mm = float(o_max)
                                markers_found = int(matched_o)
                                calibration_method = "pose_direct_plus_ortho_aruco"
                                ortho_ref_meta["ortho_applied"] = True
                                pose_direct_meta["scale_mm_per_unit"] = round(scale_mm_per_unit, 6)
                        cv2.aruco.drawDetectedMarkers(debug_img, o_corners, o_ids, (0, 220, 90))
                        label = (
                            f"Ortho Refinement: {matched_o} mk | RMS: {ortho_ref_meta.get('ortho_rms_mm')} mm | "
                            f"x{ortho_ref_meta.get('ortho_scale_correction')}"
                        )
                        cv2.rectangle(debug_img, (16, 16), (1180, 74), (15, 20, 28), -1)
                        cv2.putText(debug_img, label, (30, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (90, 255, 160), 2, cv2.LINE_AA)
                    debug_ortho_path = output_dir / "ortho_metrology_debug.png"
                    _reject_path_symlink(debug_ortho_path, "ortho_metrology_debug.png")
                    Image.fromarray(debug_img).save(debug_ortho_path)

                pose_direct_meta["ortho_refinement"] = ortho_ref_meta
                ring_stats_after = _detect_platter_ring_stats(verts_mm, faces, layout)
                active_ring = ring_stats_after if ring_stats_after["has_platter"] else ring_stats
                platter_crop_ctx = {
                    "ring_stats": active_ring,
                    "r_lo": active_ring["r_lo"],
                    "r_hi": active_ring["r_hi"],
                }
    else:
        # Handheld (no-mat) scans only need low-res albedo for carpet vs part LAB color contrast;
        # ArUco mat scans need crisp 4K texture for 1600px ortho marker detection.
        albedo_cap = 4096 if detect_aruco_mat else 1024
        mesh, uv, albedo_rgb = _load_mesh_and_albedo(mesh_file, max_albedo_dim=albedo_cap)
        verts = np.asarray(mesh.vertices, dtype=np.float64).copy()
        faces = np.asarray(mesh.faces, dtype=np.int64)

        # 1. Establish CAD Z-up orientation & seat base at Z = 0.
        # For RealityKit masked objects (no floor/mat plane present), preserve RealityKit's
        # gravity-aligned Y-up orientation via exact +90° X rotation (x, y, z) -> (x, -z, y)
        # so RANSAC never latches onto a vertical sidewall and tips tall objects onto their side.
        if preserve_y_up:
            verts_leveled = np.column_stack([verts[:, 0], -verts[:, 2], verts[:, 1]])
            verts_leveled[:, 2] -= float(verts_leveled[:, 2].min())
        else:
            normal, d = fit_dominant_mat_plane_ransac(verts, faces=faces)
            R_level = rotation_align_vector_to_z(normal)
            # Point on plane: p0 = -d * normal
            p0 = -d * normal
            verts_leveled = (verts - p0) @ R_level.T

        # 2. Ortho top-down ArUco metrology directly on the reconstructed textured mesh
        detector = _get_aruco_detector(layout["dictionary"])

        if detect_aruco_mat and uv is not None and albedo_rgb is not None:
            def _detect_ortho_polarity(gray_img: np.ndarray) -> Tuple[Any, Any, int]:
                return _detect_ortho_aruco_polarity(detector, gray_img, layout, printer_scale_factor)

            ortho_rgb, ortho_info = rasterize_ortho_mat_texture(verts_leveled, faces, uv, albedo_rgb, resolution=1600)
            gray = cv2.cvtColor(ortho_rgb, cv2.COLOR_RGB2GRAY)
            corners, ids, matched_hits = _detect_ortho_polarity(gray)

            # If < 2 matched markers found, also try horizontally flipped (in case normal was inverted)
            if matched_hits < 2:
                gray_flip = cv2.flip(gray, 1)
                _, _, flip_hits = _detect_ortho_polarity(gray_flip)
                if flip_hits >= 2:
                    # Flip mesh around X-axis so +Z points upward from mat
                    verts_leveled[:, 1] *= -1.0
                    verts_leveled[:, 2] *= -1.0
                    ortho_rgb, ortho_info = rasterize_ortho_mat_texture(verts_leveled, faces, uv, albedo_rgb, resolution=1600)
                    gray = cv2.cvtColor(ortho_rgb, cv2.COLOR_RGB2GRAY)
                    corners, ids, _ = _detect_ortho_polarity(gray)

            debug_img = ortho_rgb.copy()
            if ids is not None and len(ids) > 0:
                src_xy = []
                dst_xy = []
                # Auto-recognize built-in multi-color XL platter ArUco IDs (100..123) seamlessly!
                layout = select_matching_layout(
                    layout,
                    [int(v) for v in np.asarray(ids).reshape(-1)],
                    printer_scale_factor=printer_scale_factor,
                )
                markers_map = layout["markers"]
                upp = ortho_info["units_per_px"]
                x_min = ortho_info["x_min"]
                y_max = ortho_info["y_max"]

                matched = 0
                for c_arr, mid_val in zip(corners, np.asarray(ids).reshape(-1), strict=True):
                    mid = int(mid_val)
                    m_spec = markers_map.get(str(mid))
                    if m_spec is None:
                        continue
                    matched += 1
                    c2d = c_arr.reshape(4, 2)
                    for k in range(4):
                        mx = x_min + c2d[k, 0] * upp
                        my = y_max - c2d[k, 1] * upp
                        src_xy.append([mx, my])
                        dst_xy.append([m_spec["corners_mm"][k][0], m_spec["corners_mm"][k][1]])

                markers_found = matched
                if matched >= 2:
                    src_np = np.asarray(src_xy, dtype=np.float64)
                    dst_np = np.asarray(dst_xy, dtype=np.float64)
                    scale_mm_per_unit, R_xy, t_xy, rms_error_mm, max_error_mm = solve_umeyama_2d(src_np, dst_np)
                    # Require at least 4 matched markers and <= 2.0 mm RMS to mark true-mm calibrated
                    if matched >= 4 and scale_mm_per_unit > 0 and rms_error_mm is not None and rms_error_mm <= 2.0:
                        calibrated = True
                        calibration_method = "ortho_mesh_aruco_metrology"
                    else:
                        calibrated = False
                        reasons = []
                        if matched < 4:
                            reasons.append(f"only {matched} markers detected (need >= 4)")
                        if rms_error_mm is None or rms_error_mm > 2.0:
                            reasons.append(
                                f"RMS error {rms_error_mm:.2f} mm exceeds 2.0 mm limit"
                                if rms_error_mm is not None
                                else "invalid RMS"
                            )
                        calibration_warning = (
                            "ArUco calibration not verified ("
                            + "; ".join(reasons)
                            + "). Use 1-click known-dimension rescale or re-shoot with >= 4 sharp mat markers visible."
                        )
                elif matched > 0:
                    calibration_warning = f"Only {matched} ArUco marker detected (need >= 4 for verified millimeter scale)."

                cv2.aruco.drawDetectedMarkers(debug_img, corners, ids, (0, 220, 90))
                label = (
                    f"ArUco Mesh Metrology: {matched}/20 markers | RMS: {rms_error_mm:.3f} mm | Scale: {scale_mm_per_unit:.4f}"
                    if calibrated and rms_error_mm is not None
                    else f"ArUco Mesh Metrology: {matched}/20 markers (uncalibrated)"
                )
                cv2.rectangle(debug_img, (16, 16), (1180, 74), (15, 20, 28), -1)
                cv2.putText(debug_img, label, (30, 54), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (90, 255, 160), 2, cv2.LINE_AA)

            debug_ortho_path = output_dir / "ortho_metrology_debug.png"
            Image.fromarray(debug_img).save(debug_ortho_path)

        if manual_scale_override is not None and manual_scale_override > 0:
            scale_mm_per_unit = float(manual_scale_override)

        # 3. Apply calibrated millimeter similarity transform to entire 3D mesh
        verts_mm = np.empty_like(verts_leveled)
        verts_mm[:, :2] = (scale_mm_per_unit * (verts_leveled[:, :2] @ R_xy.T)) + t_xy
        verts_mm[:, 2] = scale_mm_per_unit * verts_leveled[:, 2]

    # Save full calibrated mesh (with mat intact) only for calibrated ArUco mat scans when alt formats enabled
    full_calibrated = mesh.copy()
    full_calibrated.vertices = verts_mm
    full_obj_path: Optional[Path] = None
    if detect_aruco_mat and calibrated and export_alt_formats:
        full_obj_path = output_dir / "calibrated_with_mat.obj"
        full_calibrated.export(full_obj_path)

    # 4. Separate target object from calibration mat OR handheld/bare-platter background surface
    handheld_diag: Optional[Dict[str, Any]] = None
    closure_info: Dict[str, Any] = {"closure_method": "none"}
    if not calibrated or calibration_method == "pose_direct_rig_kinematics_sim3":
        # Handheld / bare-platter no-mat path: NEVER apply blind ArUco turntable-radius cropping!
        # Run surgical multi-pass RANSAC support-plane removal, salient foreground
        # extraction (centrality + elevation + normal diversity + color contrast),
        # and guaranteed watertight solid closure while preserving exact calibrated mm scale.
        part_mesh, handheld_diag = extract_handheld_foreground_mesh(
            verts_mm,
            faces,
            uv=uv,
            albedo_rgb=albedo_rgb,
            close_watertight=True,
            taubin_iterations=4,
            allow_support_plane_removal=(not preserve_y_up),
        )
        closure_info = {
            "closure_method": str(
                (handheld_diag or {}).get("closure_method")
                or ("already_watertight" if part_mesh.is_watertight else "open")
            ),
            "is_watertight": bool(part_mesh.is_watertight),
        }
    else:
        # Calibrated ArUco mat path: crop cleanly below z_crop_mm and outside part placement radius
        face_verts_mm = verts_mm[faces]
        face_z_max = np.max(face_verts_mm[:, :, 2], axis=1)
        face_z_min = np.min(face_verts_mm[:, :, 2], axis=1)
        face_z_mean = np.mean(face_verts_mm[:, :, 2], axis=1)
        face_r_min = np.min(np.hypot(face_verts_mm[:, :, 0], face_verts_mm[:, :, 1]), axis=1)
        face_r_mean = np.mean(np.hypot(face_verts_mm[:, :, 0], face_verts_mm[:, :, 1]), axis=1)

        v0 = face_verts_mm[:, 0, :]
        v1 = face_verts_mm[:, 1, :]
        v2 = face_verts_mm[:, 2, :]
        fn = np.cross(v1 - v0, v2 - v0)
        fn_norm = np.linalg.norm(fn, axis=1)
        nz = np.divide(fn[:, 2], fn_norm, out=np.zeros_like(fn_norm), where=fn_norm > 1e-12)

        if platter_crop_ctx is not None:
            marker_ring_r, marker_sz_mm = _layout_ring_geometry(layout)
            part_radius_mm = max(20.0, min(layout["part_zone_diameter_mm"] / 2.0, marker_ring_r - marker_sz_mm * 0.65))
            r_lo = float(platter_crop_ctx["r_lo"])
            r_hi = float(platter_crop_ctx["r_hi"])
            face_lab = _sample_face_albedo_lab(faces, uv, albedo_rgb)
            albedo_used = False
            color_delta_e: Optional[float] = None
            drop_mask = face_z_max <= max(0.6, z_crop_mm)
            if crop_outside_mat_zone:
                drop_mask |= face_r_min > part_radius_mm

            if face_lab is not None:
                p_ring_mask = (np.abs(face_z_mean) <= 2.0) & (nz >= 0.80) & (face_r_mean >= r_lo) & (face_r_mean <= r_hi)
                part_body_mask = (face_z_mean >= 15.0) & (face_r_mean <= part_radius_mm * 0.90)
                if int(np.sum(p_ring_mask)) >= 20 and int(np.sum(part_body_mask)) >= 20:
                    platter_lab = np.median(face_lab[p_ring_mask], axis=0)
                    part_lab = np.median(face_lab[part_body_mask], axis=0)
                    color_delta_e = float(np.linalg.norm(platter_lab - part_lab))
                    if color_delta_e >= 18.0:
                        de_platter = np.linalg.norm(face_lab - platter_lab[None, :], axis=1)
                        de_part = np.linalg.norm(face_lab - part_lab[None, :], axis=1)
                        # Preserve bright part-colored horizontal flanges/tabs while stripping black platter skirts.
                        thin_floor_z = max(1.2, z_crop_mm + 0.5)
                        drop_mask |= (
                            ((face_z_mean < thin_floor_z) & (nz > 0.78))
                            | ((face_z_mean < 4.0) & (de_platter < de_part))
                        )
                        albedo_used = True

            if not albedo_used:
                ring_band_mask = (np.abs(face_z_mean) <= 2.5) & (nz >= 0.80) & (face_r_mean >= r_lo) & (face_r_mean <= r_hi)
                platter_z_p95 = float(np.percentile(face_z_mean[ring_band_mask], 95)) if int(np.sum(ring_band_mask)) >= 12 else 0.3
                platter_z_p95 = min(2.0, max(0.0, platter_z_p95))
                drop_mask = (
                    (face_z_max <= max(z_crop_mm, platter_z_p95 + 0.3))
                    | ((face_z_mean < 3.5) & (nz > 0.80))
                )
                if crop_outside_mat_zone:
                    drop_mask |= face_r_min > part_radius_mm

            keep_mask = ~drop_mask
            platter_crop_diag = {
                "albedo_aware": bool(albedo_used),
                "color_delta_e": round(color_delta_e, 2) if color_delta_e is not None else None,
                "part_radius_mm": round(part_radius_mm, 2),
                "platter_faces_dropped": int(np.sum(drop_mask)),
            }
        else:
            part_radius_mm = (layout["part_zone_diameter_mm"] / 2.0) * 1.12  # Slight 12% margin around placement circle
            keep_mask = face_z_max > z_crop_mm
            if crop_outside_mat_zone:
                keep_mask &= face_r_min <= part_radius_mm

            # Remove flat upward-facing mat crust left inside through-hole openings (R3 Item 9)
            if int(np.sum(keep_mask)) >= 4:
                part_z_hi = float(np.percentile(face_z_max[keep_mask], 98))
                mat_hole_z_cap = min(1.5, max(z_crop_mm + 0.5, 0.12 * part_z_hi))
                if part_z_hi > mat_hole_z_cap * 1.5:
                    is_mat_crust = (
                        (nz > 0.90)
                        & (face_z_max <= mat_hole_z_cap)
                        & (face_z_min <= z_crop_mm + 0.45)
                    )
                    if int(np.sum(keep_mask & ~is_mat_crust)) >= 4:
                        keep_mask &= ~is_mat_crust

        if int(np.sum(keep_mask)) >= 4:
            part_mesh = _cut_out_part(verts_mm, faces[keep_mask], keep_largest_component=keep_largest_component)
        else:
            part_mesh = full_calibrated.copy()
            min_z = float(part_mesh.vertices[:, 2].min())
            part_mesh.vertices[:, 2] -= min_z
        part_mesh, closure_info = _close_part(part_mesh)

        # Paper, cardboard, a roll or putty under the part: finish the part without it, too.
        support_choice.forget_versions(output_dir)
        if crop_outside_mat_zone:
            try:
                if platter_crop_ctx is None:
                    face_lab = _sample_face_albedo_lab(faces, uv, albedo_rgb)
                platter_lab = _platter_color(layout, face_lab, face_r_mean, (np.abs(face_z_mean) <= 2.0) & (nz >= 0.80))
                if platter_lab is not None:
                    versions = support_choice.finish_both(
                        output_dir,
                        verts_mm,
                        faces,
                        face_lab,
                        platter_lab=platter_lab,
                        part_radius_mm=part_radius_mm,
                        scale_factor=scale_mm_per_unit,
                        whole=(part_mesh, closure_info),
                        finish=lambda v, f: _close_part(_cut_out_part(v, f)),
                        choice=under_part,
                        notes=under_part_notes,
                    )
                    if versions is not None:
                        part_mesh, closure_info, under_part_info = versions
            except Exception as exc:  # an extra: it must never cost the user the scan itself
                support_choice.forget_versions(output_dir)
                under_part_notes["error"] = f"{type(exc).__name__}: {exc}"[:300]

    # 5. Export CAD-ready millimeter STL synchronously; export optional OBJ/PLY when requested
    stl_path = output_dir / "calibrated_part_mm.stl"
    part_mesh.export(stl_path)

    obj_path: Optional[Path] = None
    ply_path: Optional[Path] = None
    if export_alt_formats:
        obj_path = output_dir / "calibrated_part_mm.obj"
        ply_path = output_dir / "calibrated_part_mm.ply"
        part_mesh.export(obj_path)
        part_mesh.export(ply_path)

    extents = part_mesh.extents  # [dx, dy, dz] in mm
    vol_cm3 = round(abs(float(part_mesh.volume)) / 1000.0, 3) if part_mesh.is_watertight else None
    area_cm2 = round(float(part_mesh.area) / 100.0, 2)

    flip_recommendation: Optional[Dict[str, Any]] = None
    try:
        from backend.flip_advisory import assess_flip_recommendation

        flip_recommendation = assess_flip_recommendation(
            part_mesh,
            closure_info=closure_info,
            platter_crop_diag=platter_crop_diag,
        )
    except Exception:
        flip_recommendation = None

    report = {
        "calibrated": calibrated,
        "calibration_warning": calibration_warning,
        "calibration_method": calibration_method,
        "preset": preset_name,
        "printer_scale_factor": printer_scale_factor,
        "markers_detected_on_mesh": markers_found,
        "markers_total": layout["marker_count"],
        "scale_factor_applied": round(float(scale_mm_per_unit), 6),
        "rms_error_mm": round(float(rms_error_mm), 4) if rms_error_mm is not None else None,
        "max_error_mm": round(float(max_error_mm), 4) if max_error_mm is not None else None,
        "pose_direct_calibration": pose_direct_meta,
        "platter_crop": platter_crop_diag,
        "closure": closure_info,
        "under_part": under_part_info,
        "under_part_notes": under_part_notes or None,
        "flip_recommendation": flip_recommendation,
        "handheld_extraction": handheld_diag,
        "depth_source": norm_depth_source,
        "photometric_stereo": ps_meta_clean,
        "dimensions_mm": {
            "x": round(float(extents[0]), 2),
            "y": round(float(extents[1]), 2),
            "z": round(float(extents[2]), 2),
        },
        "triangle_count": int(len(part_mesh.faces)),
        "vertex_count": int(len(part_mesh.vertices)),
        "is_watertight": bool(part_mesh.is_watertight),
        "volume_cm3": vol_cm3,
        "surface_area_cm2": area_cm2,
        "outputs": {
            "stl": str(stl_path),
            "obj": str(obj_path) if obj_path else None,
            "ply": str(ply_path) if ply_path else None,
            "with_mat_obj": str(full_obj_path) if full_obj_path else None,
            "ortho_debug_png": str(debug_ortho_path) if debug_ortho_path else None,
        },
    }

    (output_dir / "metrology_report.json").write_text(json.dumps(report, indent=2))
    return report
