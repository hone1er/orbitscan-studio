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
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple

import cv2
import numpy as np
import trimesh
from PIL import Image

from backend.calibration_mat import PresetName, compute_mat_layout, get_aruco_dictionary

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


def _load_mesh_and_albedo(mesh_path: Path) -> Tuple[trimesh.Trimesh, Optional[np.ndarray], Optional[np.ndarray]]:
    """Load mesh, flattening Scene if needed, and extract UV coords + albedo RGB image."""
    loaded = trimesh.load(mesh_path, process=False)
    if isinstance(loaded, trimesh.Scene):
        geoms = list(loaded.geometry.values())
        if not geoms:
            raise ValueError(f"No geometry found in {mesh_path}")
        mesh = trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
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
            if isinstance(img, Image.Image):
                albedo_rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)
            elif isinstance(img, np.ndarray):
                albedo_rgb = img[:, :, :3].astype(np.uint8)

    # Fallback: look for adjacent albedo PNG/JPG next to the OBJ
    if uv is not None and albedo_rgb is None:
        parent = mesh_path.parent
        for cand in sorted(parent.glob("*tex*.png")) + sorted(parent.glob("*albedo*.png")) + sorted(parent.glob("*.png")) + sorted(parent.glob("*.jpg")):
            if "normal" in cand.name.lower() or "rough" in cand.name.lower() or "ao" in cand.name.lower():
                continue
            with Image.open(cand) as img_file:
                albedo_rgb = np.asarray(img_file.convert("RGB"), dtype=np.uint8)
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


def calibrate_and_export_mesh(
    raw_mesh_path: Path,
    output_dir: Path,
    preset_name: PresetName = "standard",
    printer_scale_factor: float = 1.0,
    z_crop_mm: float = 0.45,
    crop_outside_mat_zone: bool = True,
    keep_largest_component: bool = True,
    manual_scale_override: Optional[float] = None,
) -> Dict:
    """Level, ArUco-calibrate to exact millimeters, crop turntable mat, and export CAD meshes."""
    output_dir.mkdir(parents=True, exist_ok=True)
    mesh_file = _find_obj_in_dir(raw_mesh_path)
    if mesh_file is None:
        raise FileNotFoundError(f"Could not find mesh file at {raw_mesh_path}")

    mesh, uv, albedo_rgb = _load_mesh_and_albedo(mesh_file)
    verts = np.asarray(mesh.vertices, dtype=np.float64).copy()
    faces = np.asarray(mesh.faces, dtype=np.int64)

    # 1. Fit mat plane via RANSAC and level to Z = 0
    normal, d = fit_dominant_mat_plane_ransac(verts, faces=faces)
    R_level = rotation_align_vector_to_z(normal)
    # Point on plane: p0 = -d * normal
    p0 = -d * normal
    verts_leveled = (verts - p0) @ R_level.T

    # 2. Ortho top-down ArUco metrology directly on the reconstructed textured mesh
    layout = compute_mat_layout(preset_name, printer_scale_factor=printer_scale_factor)
    detector = _get_aruco_detector(layout["dictionary"])

    calibrated = False
    markers_found = 0
    scale_mm_per_unit = 1000.0  # Default assumption if RealityKit meters -> mm
    R_xy = np.eye(2, dtype=np.float64)
    t_xy = np.zeros(2, dtype=np.float64)
    rms_error_mm: Optional[float] = None
    max_error_mm: Optional[float] = None
    debug_ortho_path: Optional[Path] = None

    if uv is not None and albedo_rgb is not None:
        ortho_rgb, ortho_info = rasterize_ortho_mat_texture(verts_leveled, faces, uv, albedo_rgb, resolution=1600)
        gray = cv2.cvtColor(ortho_rgb, cv2.COLOR_RGB2GRAY)
        corners, ids, _ = detector.detectMarkers(gray)
        if ids is None or len(ids) < 6:
            clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
            c_eq, ids_eq, _ = detector.detectMarkers(clahe.apply(gray))
            if ids_eq is not None and (ids is None or len(ids_eq) > len(ids)):
                corners, ids = c_eq, ids_eq

        # If 0 markers found, also try horizontally flipped (in case normal was inverted)
        if ids is None or len(ids) < 2:
            gray_flip = cv2.flip(gray, 1)
            c2, ids2, _ = detector.detectMarkers(gray_flip)
            if ids2 is not None and len(ids2) >= 2:
                # Flip mesh around X-axis so +Z points upward from mat
                verts_leveled[:, 1] *= -1.0
                verts_leveled[:, 2] *= -1.0
                ortho_rgb, ortho_info = rasterize_ortho_mat_texture(verts_leveled, faces, uv, albedo_rgb, resolution=1600)
                gray = cv2.cvtColor(ortho_rgb, cv2.COLOR_RGB2GRAY)
                corners, ids, _ = detector.detectMarkers(gray)
                if ids is None or len(ids) < 6:
                    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
                    c_eq, ids_eq, _ = detector.detectMarkers(clahe.apply(gray))
                    if ids_eq is not None and (ids is None or len(ids_eq) > len(ids)):
                        corners, ids = c_eq, ids_eq

        debug_img = ortho_rgb.copy()
        if ids is not None and len(ids) > 0:
            src_xy = []
            dst_xy = []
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
                calibrated = bool(scale_mm_per_unit > 0 and rms_error_mm is not None and rms_error_mm < 5.0)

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

    # Save full calibrated mesh (with mat intact) for inspection
    full_calibrated = mesh.copy()
    full_calibrated.vertices = verts_mm
    full_obj_path = output_dir / "calibrated_with_mat.obj"
    full_calibrated.export(full_obj_path)

    # 4. Crop away the calibration mat cleanly (below z_crop_mm and outside part placement radius)
    part_radius_mm = (layout["part_zone_diameter_mm"] / 2.0) * 1.12  # Slight 12% margin around placement circle
    face_verts_mm = verts_mm[faces]
    face_z_max = np.max(face_verts_mm[:, :, 2], axis=1)
    face_r_min = np.min(np.hypot(face_verts_mm[:, :, 0], face_verts_mm[:, :, 1]), axis=1)

    keep_mask = face_z_max > z_crop_mm
    if calibrated and crop_outside_mat_zone:
        keep_mask &= face_r_min <= part_radius_mm

    if int(np.sum(keep_mask)) >= 4:
        cropped_faces = faces[keep_mask]
        # Remap vertex indices cleanly
        used_verts, inv_idx = np.unique(cropped_faces.reshape(-1), return_inverse=True)
        part_verts = verts_mm[used_verts].copy()
        part_faces = inv_idx.reshape(-1, 3)

        part_mesh = trimesh.Trimesh(vertices=part_verts, faces=part_faces, process=True)

        # Keep largest connected component to remove stray floating noise specks
        if keep_largest_component:
            comps = part_mesh.split(only_watertight=False)
            if len(comps) > 1:
                comps.sort(key=lambda m: len(m.faces), reverse=True)
                part_mesh = comps[0]

        # Clamp resting base cleanly to Z = 0.0 mm
        min_z = float(part_mesh.vertices[:, 2].min())
        part_mesh.vertices[:, 2] -= min_z
    else:
        part_mesh = full_calibrated.copy()
        min_z = float(part_mesh.vertices[:, 2].min())
        part_mesh.vertices[:, 2] -= min_z

    # Fix normals & attempt gentle hole repair
    try:
        trimesh.repair.fix_normals(part_mesh)
        if not part_mesh.is_watertight:
            trimesh.repair.fill_holes(part_mesh)
    except Exception:
        pass

    # 5. Export CAD-ready millimeter STL, OBJ, and PLY
    stl_path = output_dir / "calibrated_part_mm.stl"
    obj_path = output_dir / "calibrated_part_mm.obj"
    ply_path = output_dir / "calibrated_part_mm.ply"

    part_mesh.export(stl_path)
    part_mesh.export(obj_path)
    part_mesh.export(ply_path)

    extents = part_mesh.extents  # [dx, dy, dz] in mm
    vol_cm3 = round(abs(float(part_mesh.volume)) / 1000.0, 3) if part_mesh.is_watertight else None
    area_cm2 = round(float(part_mesh.area) / 100.0, 2)

    report = {
        "calibrated": calibrated,
        "calibration_method": "ortho_mesh_aruco_metrology" if calibrated else "uncalibrated_default_meters_to_mm",
        "preset": preset_name,
        "printer_scale_factor": printer_scale_factor,
        "markers_detected_on_mesh": markers_found,
        "markers_total": layout["marker_count"],
        "scale_factor_applied": round(float(scale_mm_per_unit), 6),
        "rms_error_mm": round(float(rms_error_mm), 4) if rms_error_mm is not None else None,
        "max_error_mm": round(float(max_error_mm), 4) if max_error_mm is not None else None,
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
            "obj": str(obj_path),
            "ply": str(ply_path),
            "with_mat_obj": str(full_obj_path),
            "ortho_debug_png": str(debug_ortho_path) if debug_ortho_path else None,
        },
    }

    (output_dir / "metrology_report.json").write_text(json.dumps(report, indent=2))
    return report
