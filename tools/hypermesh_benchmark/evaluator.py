# SPDX-License-Identifier: AGPL-3.0-or-later
"""Zero-sampling-floor deterministic 3D mesh metrology evaluator for Project HyperMesh.

Computes:
  - Exact bidirectional point-to-triangle distances (zero sampling-noise floor):
    median_mm (P50), p95_mm, p99_mm, hausdorff_max_mm, rms_mm, chamfer_l1_mm
  - Signed surface deviation (cand -> ref): signed_mean_bias_mm, signed_p05_mm, signed_p95_mm
  - Fine F-scores (F@0.15mm, F@0.25mm, F@0.50mm, F@1.00mm) and completeness %
  - Metric scale drift % from Sim(3) ICP
  - Bounding-box X/Y/Z axis errors (mm)
  - Through-hole diameter & center error via Kasa circle fit at manifest slice planes
  - Sharp-edge (>= 60 deg) P95 retention error
  - Full manifold topology integrity including exact Euler genus `1 - (V - E + F) / 2`
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
import trimesh

from backend.mcp_mesh_tools import (
    _closest_surface_points_and_faces,
    _fast_sample_surface,
    _fit_circle_2d,
    _load_trimesh,
    _octahedral_rotations,
    _outward_sampled_normals,
    _principal_frame,
    _surface_to_mesh_distances,
    _trimmed_rigid_icp_from_init,
    _trimmed_umeyama_sim3_icp,
)


def compute_euler_genus(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    """Compute strict manifold topology checks and exact Euler genus `1 - (V - E + F) / 2`."""
    # Ensure coincident vertices are welded so Euler characteristic reflects true topology
    clean = trimesh.Trimesh(
        vertices=np.asarray(mesh.vertices, dtype=np.float64),
        faces=np.asarray(mesh.faces, dtype=np.int64),
        process=True,
    )
    n_verts = int(len(clean.vertices))
    n_faces = int(len(clean.faces))
    n_edges = int(len(clean.edges_unique))

    if n_faces == 0 or n_edges == 0:
        return {
            "watertight": False,
            "winding_consistent": False,
            "non_manifold_edges": 0,
            "degenerate_faces": n_faces,
            "component_count": 0,
            "vertices": n_verts,
            "edges": n_edges,
            "faces": n_faces,
            "euler_characteristic": None,
            "euler_genus": None,
        }

    edge_counts = np.bincount(clean.edges_unique_inverse, minlength=n_edges)
    non_manifold_edges = int(np.sum(edge_counts != 2))
    degenerate_faces = int(np.sum(np.asarray(clean.area_faces, dtype=np.float64) <= 1e-10))

    adj = clean.face_adjacency
    if len(adj) > 0:
        rows = np.concatenate([adj[:, 0], adj[:, 1]])
        cols = np.concatenate([adj[:, 1], adj[:, 0]])
        graph = csr_matrix((np.ones(len(rows), dtype=np.int8), (rows, cols)), shape=(n_faces, n_faces))
        component_count = int(connected_components(graph, directed=False, return_labels=False))
    else:
        component_count = n_faces

    watertight = bool(clean.is_watertight) and non_manifold_edges == 0
    winding_consistent = bool(clean.is_winding_consistent)
    chi = n_verts - n_edges + n_faces

    euler_genus: Optional[int] = None
    if watertight and component_count == 1 and (2 - chi) % 2 == 0:
        euler_genus = int((2 - chi) // 2)

    return {
        "watertight": watertight,
        "winding_consistent": winding_consistent,
        "non_manifold_edges": non_manifold_edges,
        "degenerate_faces": degenerate_faces,
        "component_count": component_count,
        "vertices": n_verts,
        "edges": n_edges,
        "faces": n_faces,
        "euler_characteristic": int(chi),
        "euler_genus": euler_genus,
    }


def _align_rigid_and_sim3(
    cand_pts: np.ndarray,
    ref_pts: np.ndarray,
    ref_fidx: np.ndarray,
    ref_tris: np.ndarray,
    ref_tree: cKDTree,
    *,
    allow_icp: bool = True,
) -> Tuple[np.ndarray, np.ndarray, float]:
    """Return `(R_rigid, t_rigid, sim3_scale_factor)` mapping candidate into reference frame."""
    eye_r = np.eye(3, dtype=np.float64)
    zero_t = np.zeros(3, dtype=np.float64)

    sub_step = max(1, len(cand_pts) // 2000)
    cand_sub = cand_pts[::sub_step]

    # Fast check: if already exact-aligned (< 1e-4 mm median point-to-triangle), skip rigid drift
    d_ident = _surface_to_mesh_distances(cand_sub, ref_pts, ref_fidx, ref_tris, k_candidates=6, tree=ref_tree)
    med_ident = float(np.median(d_ident))

    if not allow_icp or med_ident < 1e-4:
        r_rig, t_rig = eye_r, zero_t
    else:
        c_mean = cand_sub.mean(axis=0)
        r_mean = ref_pts.mean(axis=0)
        b_c = _principal_frame(cand_sub)
        b_r = _principal_frame(ref_pts[:: max(1, len(ref_pts) // 2000)])

        candidates: List[Tuple[np.ndarray, np.ndarray]] = [(eye_r, zero_t), (eye_r, r_mean - c_mean)]
        for rot in _octahedral_rotations():
            r_cand = b_r @ rot @ b_c.T
            if float(np.linalg.det(r_cand)) > 0.5:
                candidates.append((r_cand, r_mean - r_cand @ c_mean))

        best_score = float("inf")
        best_init = (eye_r, zero_t)
        coarse_sub = cand_sub[:: max(1, len(cand_sub) // 600)]
        for r_cand, t_cand in candidates:
            moved = (coarse_sub @ r_cand.T) + t_cand
            dists, _ = ref_tree.query(moved, workers=1)
            score = float(np.median(dists))
            if score < best_score:
                best_score = score
                best_init = (r_cand, t_cand)

        tf_icp = _trimmed_rigid_icp_from_init(
            cand_sub,
            ref_pts,
            ref_tree,
            best_init[0],
            best_init[1],
            max_iters=30,
            trim_fraction=0.90,
        )
        r_rig = np.asarray(tf_icp[:3, :3], dtype=np.float64)
        t_rig = np.asarray(tf_icp[:3, 3], dtype=np.float64)
        # Keep identity if rigid ICP did not improve exact point-to-triangle median
        moved_rig = (cand_sub @ r_rig.T) + t_rig
        d_rig = _surface_to_mesh_distances(moved_rig, ref_pts, ref_fidx, ref_tris, k_candidates=6, tree=ref_tree)
        if float(np.median(d_rig)) > med_ident + 1e-4:
            r_rig, t_rig = eye_r, zero_t

    # Estimate metric scale drift via Sim(3) ICP starting from the rigid solution
    if med_ident < 1e-4:
        scale_factor = 1.0
    else:
        _, scale_factor, _ = _trimmed_umeyama_sim3_icp(
            cand_sub,
            ref_pts,
            ref_tree,
            r_rig,
            1.0,
            t_rig,
            max_iters=30,
            trim_fraction=0.90,
        )
    return r_rig, t_rig, float(scale_factor)


_EXACT_PROXIMITY_MAX_FACES = 50_000
_EXACT_PROXIMITY_BATCH_SIZE = 5_000


def _closest_point_batch(
    target_mesh: trimesh.Trimesh,
    pts: np.ndarray,
    batch_size: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Run `trimesh.proximity.closest_point` in bounded chunks, halving batch size on MemoryError."""
    n_pts = len(pts)
    if n_pts == 0:
        return (
            np.empty((0, 3), dtype=np.float64),
            np.empty((0,), dtype=np.float64),
            np.empty((0,), dtype=np.int64),
        )
    step = max(1, int(batch_size))
    cp_chunks: List[np.ndarray] = []
    d_chunks: List[np.ndarray] = []
    fi_chunks: List[np.ndarray] = []
    start = 0
    while start < n_pts:
        end = min(n_pts, start + step)
        chunk = pts[start:end]
        try:
            cp_b, d_b, fi_b = trimesh.proximity.closest_point(target_mesh, chunk)
        except MemoryError:
            if len(chunk) <= 128:
                raise
            step = max(128, len(chunk) // 2)
            continue
        cp_chunks.append(np.asarray(cp_b, dtype=np.float64))
        d_chunks.append(np.asarray(d_b, dtype=np.float64))
        fi_chunks.append(np.asarray(fi_b, dtype=np.int64))
        start = end
    if len(cp_chunks) == 1:
        return cp_chunks[0], d_chunks[0], fi_chunks[0]
    return (
        np.concatenate(cp_chunks, axis=0),
        np.concatenate(d_chunks, axis=0),
        np.concatenate(fi_chunks, axis=0),
    )


def _exact_closest_to_mesh(
    query_pts: np.ndarray,
    target_mesh: trimesh.Trimesh,
    sample_pts: np.ndarray,
    sample_fidx: np.ndarray,
    sample_tree: cKDTree,
    *,
    batch_size: int = _EXACT_PROXIMITY_BATCH_SIZE,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return exact `(closest_points, distances_mm, face_indices)` with zero sampling-noise floor.

    Uses chunked exact triangle-BVH/R-tree proximity (`trimesh.proximity.closest_point`, default 5,000
    points/batch) on CAD/moderate meshes (<= 50k faces) where mixed tiny/large triangles defeat kNN
    heuristics, and fast k=12 surface-KDTree point-to-triangle projection on dense >50k-face meshes.
    """
    if len(target_mesh.faces) <= _EXACT_PROXIMITY_MAX_FACES:
        pts = np.asarray(query_pts, dtype=np.float64)
        return _closest_point_batch(target_mesh, pts, batch_size=batch_size)
    tris = np.asarray(target_mesh.triangles, dtype=np.float64)
    return _closest_surface_points_and_faces(
        query_pts, sample_pts, sample_fidx, tris, k_candidates=12, tree=sample_tree
    )


def _compute_signed_c2r(
    cand_pts: np.ndarray,
    ref_mesh: trimesh.Trimesh,
    ref_pts: np.ndarray,
    ref_fidx: np.ndarray,
    ref_tree: cKDTree,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute exact unsigned/signed point-to-triangle distances (`+` proud / `-` recessed) and ref face indices."""
    cp, d_c2r, fi = _exact_closest_to_mesh(cand_pts, ref_mesh, ref_pts, ref_fidx, ref_tree)
    outward_n = _outward_sampled_normals(ref_mesh, fi)
    diff = cand_pts - cp
    dot = np.sum(diff * outward_n, axis=1)
    signs = np.where(dot >= 0.0, 1.0, -1.0)
    signs = np.where(d_c2r <= 1e-9, 0.0, signs)
    signed = signs * d_c2r
    return d_c2r, signed, fi


def _unit_normals(normals: np.ndarray) -> np.ndarray:
    arr = np.asarray(normals, dtype=np.float64)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.maximum(norms, 1e-12)


def _local_tangent_plane_rms(pts: np.ndarray, query_indices: np.ndarray, tree: cKDTree, k: int) -> float:
    """Vectorized RMS orthogonal deviation from local k-NN best-fit tangent plane."""
    if len(query_indices) == 0 or len(pts) < 4:
        return 0.0
    k_eff = max(4, min(int(k), len(pts)))
    _, nb_idx = tree.query(pts[query_indices], k=k_eff)
    nb_pts = pts[nb_idx]
    centered = nb_pts - nb_pts.mean(axis=1, keepdims=True)
    cov = np.einsum("ijk,ijl->ikl", centered, centered) / float(k_eff)
    eigvals = np.linalg.eigvalsh(cov)
    local_rms = np.sqrt(np.maximum(0.0, eigvals[:, 0]))
    return float(np.sqrt(np.mean(local_rms**2)))


def compute_surface_fidelity_metrics(
    cand_aligned: trimesh.Trimesh,
    ref_mesh: trimesh.Trimesh,
    cand_pts: np.ndarray,
    cand_fidx: np.ndarray,
    ref_pts: np.ndarray,
    ref_fidx: np.ndarray,
    cand_tree: cKDTree,
    *,
    c2r_ref_fidx: Optional[np.ndarray] = None,
    ref_tree: Optional[cKDTree] = None,
    strict_scale_err_pct: float = 0.0,
    manifest: Optional[Dict[str, Any]] = None,
    feature_tol_mm: float = 0.35,
    seed: int = 42,
) -> Dict[str, Any]:
    """Compute Wave 3 anti-dimple & CAD-fidelity metrics with bounded chunked proximity & RAM.

    Returns:
      - `normal_angle_p95_deg`: 95th percentile normal angle (deg) between candidate and reference
      - `local_dimple_rms_mm`: high-pass local tangent-plane roughness excess on smooth faces
      - `micro_feature_retention_pct`: % of high-curvature / small-hole / crease ref samples matched
      - `strict_scale_err_pct`: absolute metric scale error %
    """
    r_tree = ref_tree if ref_tree is not None else cKDTree(ref_pts)
    if c2r_ref_fidx is None:
        _, _, c2r_ref_fidx = _exact_closest_to_mesh(cand_pts, ref_mesh, ref_pts, ref_fidx, r_tree)

    # 1. Surface normal angle P95 (degrees)
    cand_face_n = _unit_normals(np.asarray(cand_aligned.face_normals, dtype=np.float64))
    ref_face_n = _unit_normals(np.asarray(ref_mesh.face_normals, dtype=np.float64))
    c_n = cand_face_n[np.clip(cand_fidx, 0, len(cand_face_n) - 1)]
    r_n = ref_face_n[np.clip(c2r_ref_fidx, 0, len(ref_face_n) - 1)]
    dots = np.sum(c_n * r_n, axis=1)
    # Handle consistent inverted global winding on uncalibrated meshes without hiding local waves
    if len(dots) > 0 and float(np.median(dots)) < 0.0:
        dots = -dots
    angles_deg = np.degrees(np.arccos(np.clip(dots, -1.0, 1.0)))
    normal_angle_p95_deg = round(float(np.percentile(angles_deg, 95)), 3) if len(angles_deg) > 0 else 0.0
    normal_angle_median_deg = round(float(np.percentile(angles_deg, 50)), 3) if len(angles_deg) > 0 else 0.0

    # 2. High-pass local dimple roughness RMS on smooth reference faces (bounded <= 4,000 samples)
    max_rough = 4_000
    c_step = max(1, len(cand_pts) // max_rough)
    r_step = max(1, len(ref_pts) // max_rough)
    c_sub_pts = cand_pts[::c_step][:max_rough]
    r_sub_pts = ref_pts[::r_step][:max_rough]
    r_sub_n = ref_face_n[np.clip(ref_fidx[::r_step][:max_rough], 0, len(ref_face_n) - 1)]

    r_sub_tree = cKDTree(r_sub_pts)
    c_sub_tree = cKDTree(c_sub_pts)

    k_fit = 16
    k_smooth = max(k_fit, min(40, len(r_sub_pts)))
    _, nb_ref = r_sub_tree.query(r_sub_pts, k=k_smooth)
    cos_ref = np.abs(np.einsum("ik,ijk->ij", r_sub_n, r_sub_n[nb_ref]))
    # Strictly interior smooth points: all k_smooth (40) ref neighbors lie within ~16 deg,
    # guaranteeing a k_fit (16) local tangent-plane ball never spills across a 90-deg CAD corner.
    ref_is_smooth = np.min(cos_ref, axis=1) >= 0.96

    # Exclude points very close to sharp reference creases from smooth-face dimple estimate
    ref_smooth_idx = np.flatnonzero(ref_is_smooth)
    if len(ref_smooth_idx) < 20:
        ref_smooth_idx = np.arange(len(r_sub_pts), dtype=np.int64)
        ref_is_smooth = np.ones(len(r_sub_pts), dtype=bool)

    _, nearest_r = r_sub_tree.query(c_sub_pts, k=1)
    c_mapped_ref_n = r_sub_n[nearest_r]
    k_c_eff = max(4, min(k_fit, len(c_sub_pts)))
    _, nb_cand = c_sub_tree.query(c_sub_pts, k=k_c_eff)
    cos_cand_ref = np.abs(np.einsum("ik,ijk->ij", c_mapped_ref_n, c_mapped_ref_n[nb_cand]))
    cand_smooth_idx = np.flatnonzero(ref_is_smooth[nearest_r] & (np.min(cos_cand_ref, axis=1) >= 0.95))
    if len(cand_smooth_idx) < 20:
        cand_smooth_idx = np.arange(len(c_sub_pts), dtype=np.int64)

    ref_smooth_rms = _local_tangent_plane_rms(r_sub_pts, ref_smooth_idx, r_sub_tree, k=k_fit)
    cand_smooth_rms = _local_tangent_plane_rms(c_sub_pts, cand_smooth_idx, c_sub_tree, k=k_fit)
    local_dimple_rms_mm = round(max(0.0, cand_smooth_rms - ref_smooth_rms), 4)

    # 3. Micro-feature retention % (high-curvature, small-hole, crease, and manifest hole samples)
    rng = np.random.default_rng(seed + 19)
    feature_chunks: List[np.ndarray] = []

    # 3a. Reference crease/tab/step edges (>= 35 deg)
    try:
        adj_angles = np.asarray(ref_mesh.face_adjacency_angles, dtype=np.float64)
        adj_edges = np.asarray(ref_mesh.face_adjacency_edges, dtype=np.int64)
        crease_edges = adj_edges[adj_angles >= math.radians(35.0)]
        if len(crease_edges) > 0:
            p0 = ref_mesh.vertices[crease_edges[:, 0]]
            p1 = ref_mesh.vertices[crease_edges[:, 1]]
            lens = np.linalg.norm(p1 - p0, axis=1)
            valid = lens > 1e-6
            if np.any(valid):
                p0, p1, lens = p0[valid], p1[valid], lens[valid]
                cdf = np.cumsum(lens)
                cdf /= cdf[-1]
                n_edge_pts = 1_200
                e_i = np.clip(np.searchsorted(cdf, rng.random(n_edge_pts), side="right"), 0, len(lens) - 1)
                t_e = rng.random(n_edge_pts)[:, None]
                feature_chunks.append(p0[e_i] * (1.0 - t_e) + p1[e_i] * t_e)
    except Exception:
        pass

    # 3b. High-curvature / small-hole reference samples (local normal spread > 12 deg)
    high_curv_mask = np.min(cos_ref, axis=1) < math.cos(math.radians(12.0))
    if np.any(high_curv_mask):
        hc_pts = r_sub_pts[high_curv_mask]
        if len(hc_pts) > 1_200:
            hc_idx = rng.choice(len(hc_pts), size=1_200, replace=False)
            hc_pts = hc_pts[hc_idx]
        feature_chunks.append(hc_pts)

    # 3c. Manifest through-hole cylinder wall samples (strongly captures plugged screw/mounting bores)
    holes_spec = list((manifest or {}).get("through_holes") or [])
    if holes_spec:
        for h in holes_spec:
            cx, cy = float(h["center_xy_mm"][0]), float(h["center_xy_mm"][1])
            exp_r = float(h["diameter_mm"]) * 0.5
            z_lo = float(h.get("z_min_mm", -1e9))
            z_hi = float(h.get("z_max_mm", 1e9))
            rad = np.hypot(ref_pts[:, 0] - cx, ref_pts[:, 1] - cy)
            in_bore = (rad <= exp_r + 0.6) & (ref_pts[:, 2] >= z_lo) & (ref_pts[:, 2] <= z_hi)
            bore_pts = ref_pts[in_bore]
            if len(bore_pts) > 0:
                if len(bore_pts) > 600:
                    bore_pts = bore_pts[rng.choice(len(bore_pts), size=600, replace=False)]
                feature_chunks.append(bore_pts)

    if feature_chunks:
        feat_pts = np.vstack(feature_chunks)
    else:
        feat_pts = r_sub_pts[: min(1_500, len(r_sub_pts))]

    _, d_feat, _ = _exact_closest_to_mesh(feat_pts, cand_aligned, cand_pts, cand_fidx, cand_tree)
    tol = max(1e-6, float(feature_tol_mm))
    micro_feature_retention_pct = round(float(np.mean(d_feat <= tol) * 100.0), 2) if len(d_feat) > 0 else 100.0

    return {
        "normal_angle_p95_deg": normal_angle_p95_deg,
        "normal_angle_median_deg": normal_angle_median_deg,
        "local_dimple_rms_mm": local_dimple_rms_mm,
        "micro_feature_retention_pct": micro_feature_retention_pct,
        "strict_scale_err_pct": round(abs(float(strict_scale_err_pct)), 4),
        "feature_sample_count": int(len(feat_pts)),
        "feature_tol_mm": round(tol, 4),
    }


def _evaluate_through_holes(
    cand_aligned: trimesh.Trimesh,
    manifest: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Slice aligned candidate mesh at manifest Z planes and measure through-hole Ø via Kasa circle fit."""
    holes_spec = list((manifest or {}).get("through_holes") or [])
    if not holes_spec:
        return {
            "holes_expected": 0,
            "holes_detected": 0,
            "max_hole_diameter_err_mm": None,
            "max_hole_center_err_mm": None,
            "holes": [],
        }

    results: List[Dict[str, Any]] = []
    max_diam_err: Optional[float] = None
    max_center_err: Optional[float] = None
    detected_count = 0

    for h in holes_spec:
        hid = str(h.get("id") or "hole")
        exp_cx, exp_cy = float(h["center_xy_mm"][0]), float(h["center_xy_mm"][1])
        exp_d = float(h["diameter_mm"])
        slice_z = float(h["slice_z_mm"])

        best_match: Optional[Tuple[float, float, float, float, float]] = None
        try:
            section = cand_aligned.section(plane_origin=[0.0, 0.0, slice_z], plane_normal=[0.0, 0.0, 1.0])
        except Exception:
            section = None

        if section is not None:
            for poly3d in section.discrete:
                pts = np.asarray(poly3d, dtype=np.float64)
                if len(pts) < 6:
                    continue
                pts_2d = pts[:, :2]
                # Require closed loop (first/last vertex within 1.5 mm)
                if float(np.linalg.norm(pts_2d[0] - pts_2d[-1])) > 1.5:
                    continue
                fit = _fit_circle_2d(pts_2d[:-1] if len(pts_2d) > 6 else pts_2d)
                if fit is None:
                    continue
                cx, cy, r, rms = fit
                center_err = float(math.hypot(cx - exp_cx, cy - exp_cy))
                meas_d = 2.0 * r
                diam_err = abs(meas_d - exp_d)
                # Must lie near expected hole center and be reasonably circular
                if center_err <= max(3.5, exp_d * 0.65) and rms <= max(0.6, r * 0.20):
                    score = center_err + diam_err
                    if best_match is None or score < best_match[0]:
                        best_match = (score, meas_d, diam_err, center_err, rms)

        if best_match is not None:
            _, meas_d, diam_err, center_err, rms = best_match
            detected_count += 1
            max_diam_err = diam_err if max_diam_err is None else max(max_diam_err, diam_err)
            max_center_err = center_err if max_center_err is None else max(max_center_err, center_err)
            results.append(
                {
                    "id": hid,
                    "expected_diameter_mm": round(exp_d, 4),
                    "measured_diameter_mm": round(meas_d, 4),
                    "diameter_err_mm": round(diam_err, 4),
                    "center_err_mm": round(center_err, 4),
                    "radial_rms_mm": round(rms, 4),
                    "detected": True,
                }
            )
        else:
            results.append(
                {
                    "id": hid,
                    "expected_diameter_mm": round(exp_d, 4),
                    "measured_diameter_mm": None,
                    "diameter_err_mm": None,
                    "center_err_mm": None,
                    "radial_rms_mm": None,
                    "detected": False,
                }
            )

    return {
        "holes_expected": len(holes_spec),
        "holes_detected": detected_count,
        "max_hole_diameter_err_mm": round(max_diam_err, 4) if max_diam_err is not None else None,
        "max_hole_center_err_mm": round(max_center_err, 4) if max_center_err is not None else None,
        "holes": results,
    }


def _evaluate_sharp_edges(
    ref_mesh: trimesh.Trimesh,
    cand_aligned: trimesh.Trimesh,
    cand_pts_rig: np.ndarray,
    cand_fidx: np.ndarray,
    cand_tree: cKDTree,
    *,
    angle_threshold_deg: float = 60.0,
    edge_samples: int = 4000,
    seed: int = 42,
) -> Dict[str, Any]:
    """Measure retention of sharp (>= 60 deg) ground-truth CAD crease edges on the candidate mesh."""
    angles = np.asarray(ref_mesh.face_adjacency_angles, dtype=np.float64)
    edges = np.asarray(ref_mesh.face_adjacency_edges, dtype=np.int64)
    thresh_rad = math.radians(float(angle_threshold_deg))
    mask = angles >= thresh_rad
    sharp_edges = edges[mask]
    if len(sharp_edges) == 0:
        return {
            "angle_threshold_deg": float(angle_threshold_deg),
            "sharp_edge_count": 0,
            "sharp_edge_median_mm": None,
            "sharp_edge_p95_mm": None,
            "sharp_edge_max_mm": None,
        }

    p0 = ref_mesh.vertices[sharp_edges[:, 0]]
    p1 = ref_mesh.vertices[sharp_edges[:, 1]]
    seg_lens = np.linalg.norm(p1 - p0, axis=1)
    valid = seg_lens > 1e-6
    p0, p1, seg_lens = p0[valid], p1[valid], seg_lens[valid]
    if len(seg_lens) == 0:
        return {
            "angle_threshold_deg": float(angle_threshold_deg),
            "sharp_edge_count": 0,
            "sharp_edge_median_mm": None,
            "sharp_edge_p95_mm": None,
            "sharp_edge_max_mm": None,
        }

    rng = np.random.default_rng(seed + 7)
    cdf = np.cumsum(seg_lens)
    cdf /= cdf[-1]
    e_idx = np.clip(np.searchsorted(cdf, rng.random(edge_samples), side="right"), 0, len(seg_lens) - 1)
    t_vals = rng.random(edge_samples)[:, None]
    edge_pts = p0[e_idx] * (1.0 - t_vals) + p1[e_idx] * t_vals

    _, dists, _ = _exact_closest_to_mesh(edge_pts, cand_aligned, cand_pts_rig, cand_fidx, cand_tree)
    return {
        "angle_threshold_deg": float(angle_threshold_deg),
        "sharp_edge_count": int(len(seg_lens)),
        "sharp_edge_median_mm": round(float(np.percentile(dists, 50)), 4),
        "sharp_edge_p95_mm": round(float(np.percentile(dists, 95)), 4),
        "sharp_edge_max_mm": round(float(np.max(dists)), 4),
    }


def evaluate_candidate_mesh(
    candidate_mesh: trimesh.Trimesh,
    reference_mesh: trimesh.Trimesh,
    *,
    manifest: Optional[Dict[str, Any]] = None,
    samples: int = 50_000,
    seed: int = 42,
    allow_icp: bool = True,
) -> Dict[str, Any]:
    """Run exact zero-sampling-floor deterministic evaluation of `candidate_mesh` vs `reference_mesh`."""
    cand = candidate_mesh.copy()
    ref = reference_mesh.copy()
    if ref.is_watertight and float(ref.volume) < 0.0:
        ref.invert()

    rng_c = np.random.default_rng(seed)
    rng_r = np.random.default_rng(seed + 1)

    cand_pts, cand_fidx = _fast_sample_surface(cand, samples, rng_c)
    ref_pts, ref_fidx = _fast_sample_surface(ref, samples, rng_r)
    ref_tris = np.asarray(ref.triangles, dtype=np.float64)
    ref_tree = cKDTree(ref_pts)

    # 1. Rigid metric alignment + Sim(3) scale drift estimate
    r_rig, t_rig, sim3_scale = _align_rigid_and_sim3(
        cand_pts, ref_pts, ref_fidx, ref_tris, ref_tree, allow_icp=allow_icp
    )
    tf_rig = np.eye(4, dtype=np.float64)
    tf_rig[:3, :3] = r_rig
    tf_rig[:3, 3] = t_rig
    cand_aligned = cand.copy()
    cand_aligned.apply_transform(tf_rig)

    cand_pts_rig = (cand_pts @ r_rig.T) + t_rig
    cand_tree = cKDTree(cand_pts_rig)

    # 2. Exact point-to-triangle unsigned & signed distances
    d_c2r, signed_c2r, c2r_ref_fidx = _compute_signed_c2r(cand_pts_rig, ref, ref_pts, ref_fidx, ref_tree)
    _, d_r2c, _ = _exact_closest_to_mesh(ref_pts, cand_aligned, cand_pts_rig, cand_fidx, cand_tree)
    d_both = np.concatenate([d_c2r, d_r2c])

    chamfer_l1 = 0.5 * (float(np.mean(d_c2r)) + float(np.mean(d_r2c)))
    rms_mm = float(math.sqrt(0.5 * (float(np.mean(d_c2r**2)) + float(np.mean(d_r2c**2)))))

    def _fscore(thresh_mm: float) -> float:
        prec = float(np.mean(d_c2r <= thresh_mm) * 100.0)
        rec = float(np.mean(d_r2c <= thresh_mm) * 100.0)
        return round((2.0 * prec * rec / (prec + rec)) if (prec + rec) > 1e-9 else 0.0, 2)

    # Note: sim3_scale maps candidate -> reference (s * cand ~= ref), so candidate scale vs true is 1/s
    cand_to_true_scale = (1.0 / sim3_scale) if sim3_scale > 1e-9 else 1.0
    scale_drift_pct = abs(cand_to_true_scale - 1.0) * 100.0

    # 2b. Wave 3 anti-dimple & CAD-fidelity metrics
    fidelity_metrics = compute_surface_fidelity_metrics(
        cand_aligned,
        ref,
        cand_pts_rig,
        cand_fidx,
        ref_pts,
        ref_fidx,
        cand_tree,
        c2r_ref_fidx=c2r_ref_fidx,
        ref_tree=ref_tree,
        strict_scale_err_pct=scale_drift_pct,
        manifest=manifest,
        feature_tol_mm=0.35,
        seed=seed,
    )

    surface_metrics = {
        "median_mm": round(float(np.percentile(d_both, 50)), 4),
        "p95_mm": round(float(np.percentile(d_both, 95)), 4),
        "p99_mm": round(float(np.percentile(d_both, 99)), 4),
        "hausdorff_max_mm": round(float(np.max(d_both)), 4),
        "rms_mm": round(rms_mm, 4),
        "chamfer_l1_mm": round(chamfer_l1, 4),
        "c2r_median_mm": round(float(np.percentile(d_c2r, 50)), 4),
        "r2c_median_mm": round(float(np.percentile(d_r2c, 50)), 4),
        "signed_mean_bias_mm": round(float(np.mean(signed_c2r)), 4),
        "signed_p05_mm": round(float(np.percentile(signed_c2r, 5)), 4),
        "signed_p95_mm": round(float(np.percentile(signed_c2r, 95)), 4),
        "fscore_015mm_pct": _fscore(0.15),
        "fscore_025mm_pct": _fscore(0.25),
        "fscore_050mm_pct": _fscore(0.50),
        "fscore_100mm_pct": _fscore(1.00),
        "completeness_025mm_pct": round(float(np.mean(d_r2c <= 0.25) * 100.0), 2),
        "completeness_050mm_pct": round(float(np.mean(d_r2c <= 0.50) * 100.0), 2),
        "estimated_scale_factor": round(float(cand_to_true_scale), 5),
        "scale_drift_pct": round(float(scale_drift_pct), 4),
        "normal_angle_p95_deg": fidelity_metrics["normal_angle_p95_deg"],
        "local_dimple_rms_mm": fidelity_metrics["local_dimple_rms_mm"],
        "micro_feature_retention_pct": fidelity_metrics["micro_feature_retention_pct"],
        "strict_scale_err_pct": fidelity_metrics["strict_scale_err_pct"],
    }

    # 3. Feature metrology: aligned BBox X/Y/Z error, through-holes, sharp edges
    ref_ext = np.asarray(ref.extents, dtype=np.float64)
    cand_ext = np.asarray(cand_aligned.extents, dtype=np.float64)
    bbox_err = np.abs(cand_ext - ref_ext)
    bbox_metrics = {
        "reference_extents_mm": [round(float(v), 4) for v in ref_ext],
        "candidate_extents_mm": [round(float(v), 4) for v in cand_ext],
        "bbox_err_xyz_mm": [round(float(v), 4) for v in bbox_err],
        "bbox_max_axis_err_mm": round(float(np.max(bbox_err)), 4),
    }

    hole_metrics = _evaluate_through_holes(cand_aligned, manifest)
    sharp_deg = float((manifest or {}).get("sharp_edge_angle_deg", 60.0))
    edge_samples = max(800, min(4000, samples // 4))
    edge_metrics = _evaluate_sharp_edges(
        ref,
        cand_aligned,
        cand_pts_rig,
        cand_fidx,
        cand_tree,
        angle_threshold_deg=sharp_deg,
        edge_samples=edge_samples,
        seed=seed,
    )

    # 4. Strict topology & Euler genus
    topology = compute_euler_genus(cand_aligned)

    return {
        "samples_per_mesh": int(samples),
        "seed": int(seed),
        "fixture_name": str((manifest or {}).get("name") or "custom"),
        "expected_genus": (manifest or {}).get("expected_genus"),
        "surface": surface_metrics,
        "fidelity": fidelity_metrics,
        "bbox": bbox_metrics,
        "holes": hole_metrics,
        "sharp_edges": edge_metrics,
        "topology": topology,
    }


def evaluate_mesh_files(
    candidate_path: Path,
    reference_path: Path,
    *,
    manifest: Optional[Dict[str, Any]] = None,
    samples: int = 50_000,
    seed: int = 42,
    allow_icp: bool = True,
) -> Dict[str, Any]:
    """Load candidate and reference meshes from disk and run full deterministic evaluation."""
    cand_mesh = _load_trimesh(candidate_path)
    ref_mesh = _load_trimesh(reference_path)
    report = evaluate_candidate_mesh(
        cand_mesh,
        ref_mesh,
        manifest=manifest,
        samples=samples,
        seed=seed,
        allow_icp=allow_icp,
    )
    report["candidate_path"] = str(Path(candidate_path).resolve())
    report["reference_path"] = str(Path(reference_path).resolve())
    return report
