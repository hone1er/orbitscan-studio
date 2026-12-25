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
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute exact unsigned and signed point-to-triangle distances (`+` proud / `-` recessed)."""
    cp, d_c2r, fi = _exact_closest_to_mesh(cand_pts, ref_mesh, ref_pts, ref_fidx, ref_tree)
    outward_n = _outward_sampled_normals(ref_mesh, fi)
    diff = cand_pts - cp
    dot = np.sum(diff * outward_n, axis=1)
    signs = np.where(dot >= 0.0, 1.0, -1.0)
    signs = np.where(d_c2r <= 1e-9, 0.0, signs)
    signed = signs * d_c2r
    return d_c2r, signed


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
    d_c2r, signed_c2r = _compute_signed_c2r(cand_pts_rig, ref, ref_pts, ref_fidx, ref_tree)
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
