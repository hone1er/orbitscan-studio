#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Objective Photogrammetry Mesh Benchmark Tool for OrbitScan Studio.

Compares a reconstructed candidate mesh against a ground-truth reference mesh
using both rigid metric ICP (true millimeter accuracy) and similarity
(scale-normalized) ICP (pure shape fidelity independent of scale).

Computes watertightness, face/vertex counts, OBB extents & aspect-ratio error,
Chamfer distance, P50/P90/P95/Hausdorff error (mm), F-score @ 2mm & 5mm,
completeness % @ 3mm & 5mm, and estimated scale factor.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from scipy.spatial import cKDTree
import trimesh


def load_mesh_clean(path: Path) -> trimesh.Trimesh:
    """Load any supported mesh format as a single Trimesh."""
    loaded = trimesh.load(str(path), force="mesh")
    if isinstance(loaded, trimesh.Scene):
        geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0]
        if not geoms:
            raise ValueError(f"No triangle geometry found in {path}")
        mesh = trimesh.util.concatenate(geoms) if len(geoms) > 1 else geoms[0]
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise ValueError(f"Unsupported mesh object loaded from {path}: {type(loaded)}")
    if len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        raise ValueError(f"Mesh is empty: {path}")
    return mesh


def sample_surface_deterministic(mesh: trimesh.Trimesh, count: int, seed: int = 42) -> np.ndarray:
    """Deterministically sample points uniformly by triangle area."""
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total_area = float(np.sum(areas))
    rng = np.random.default_rng(seed)
    if total_area <= 1e-12:
        idx = rng.integers(0, len(mesh.vertices), size=count)
        return np.asarray(mesh.vertices[idx], dtype=np.float64)

    probs = areas / total_area
    face_idx = rng.choice(len(mesh.faces), size=count, replace=True, p=probs)
    tris = mesh.vertices[mesh.faces[face_idx]]  # (N, 3, 3)

    # Uniform barycentric sampling on triangles
    r1 = np.sqrt(rng.random(count))
    r2 = rng.random(count)
    w0 = 1.0 - r1
    w1 = r1 * (1.0 - r2)
    w2 = r1 * r2
    pts = (
        tris[:, 0] * w0[:, None]
        + tris[:, 1] * w1[:, None]
        + tris[:, 2] * w2[:, None]
    )
    return np.asarray(pts, dtype=np.float64)


def compute_mesh_stats(mesh: trimesh.Trimesh) -> Dict[str, Any]:
    """Compute intrinsic topology, extent, and OBB stats for a mesh."""
    aabb = np.sort(np.asarray(mesh.extents, dtype=np.float64))[::-1]
    try:
        obb_box = mesh.bounding_box_oriented
        prim = getattr(obb_box, "primitive", None)
        obb_raw = np.asarray(prim.extents if prim is not None else obb_box.extents, dtype=np.float64)
        obb = np.sort(obb_raw)[::-1]
    except Exception:
        obb = aabb.copy()

    is_wt = bool(mesh.is_watertight)
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 3) if is_wt else None
    area_cm2 = round(float(mesh.area) / 100.0, 3)

    return {
        "watertight": is_wt,
        "faces": int(len(mesh.faces)),
        "vertices": int(len(mesh.vertices)),
        "volume_cm3": vol_cm3,
        "surface_area_cm2": area_cm2,
        "aabb_extents_mm": [round(float(x), 3) for x in mesh.extents],
        "obb_extents_sorted_mm": [round(float(x), 3) for x in obb],
    }


def compute_aspect_ratio_error(cand_obb_sorted: List[float], ref_obb_sorted: List[float]) -> Dict[str, float]:
    """Compare rotation- and scale-invariant OBB aspect ratios against reference."""
    c = np.asarray(cand_obb_sorted, dtype=np.float64)
    r = np.asarray(ref_obb_sorted, dtype=np.float64)
    c_max = max(float(c[0]), 1e-9)
    r_max = max(float(r[0]), 1e-9)
    c_ratios = c[1:] / c_max
    r_ratios = r[1:] / r_max
    rel_errs = np.abs(c_ratios - r_ratios) / np.maximum(r_ratios, 1e-9)
    mean_err_pct = float(np.mean(rel_errs) * 100.0)
    max_err_pct = float(np.max(rel_errs) * 100.0)

    # Scale-normalized 3-axis OBB relative error
    c_norm = c / max(float(np.linalg.norm(c)), 1e-9)
    r_norm = r / max(float(np.linalg.norm(r)), 1e-9)
    obb_norm_err_pct = float(np.linalg.norm(c_norm - r_norm) * 100.0)

    return {
        "candidate_ratios": [round(float(c_ratios[0]), 4), round(float(c_ratios[1]), 4)],
        "reference_ratios": [round(float(r_ratios[0]), 4), round(float(r_ratios[1]), 4)],
        "aspect_ratio_mean_err_pct": round(mean_err_pct, 3),
        "aspect_ratio_max_err_pct": round(max_err_pct, 3),
        "obb_shape_err_pct": round(obb_norm_err_pct, 3),
    }


def _pca_basis(pts: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (centroid, eigenvalues_desc, right_handed_basis_cols)."""
    center = pts.mean(axis=0)
    centered = pts - center
    cov = (centered.T @ centered) / max(len(pts), 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    eigvals = np.maximum(eigvals[order], 1e-12)
    basis = eigvecs[:, order]
    if np.linalg.det(basis) < 0:
        basis[:, 2] *= -1.0
    return center, eigvals, basis


def _candidate_rotations_from_pca(src_basis: np.ndarray, dst_basis: np.ndarray) -> List[np.ndarray]:
    """Generate all 24 proper signed-axis permutation rotations mapping src PCA -> dst PCA."""
    rots: List[np.ndarray] = []
    for perm in itertools.permutations([0, 1, 2]):
        P = np.zeros((3, 3), dtype=np.float64)
        for col, row in enumerate(perm):
            P[row, col] = 1.0
        for signs in itertools.product((-1.0, 1.0), repeat=3):
            S = np.diag(signs)
            M = P @ S
            if np.linalg.det(M) > 0.5:
                R = dst_basis @ M @ src_basis.T
                rots.append(R)
    return rots


def _umeyama_3d(
    src: np.ndarray,
    dst: np.ndarray,
    allow_scale: bool = False,
) -> Tuple[float, np.ndarray, np.ndarray]:
    """Closed-form 3D rigid/similarity alignment: dst ~= scale * (src @ R.T) + t."""
    src_mean = src.mean(axis=0)
    dst_mean = dst.mean(axis=0)
    src_c = src - src_mean
    dst_c = dst - dst_mean

    var_src = float(np.mean(np.sum(src_c * src_c, axis=1)))
    if var_src < 1e-12:
        return 1.0, np.eye(3, dtype=np.float64), dst_mean - src_mean

    cov = (dst_c.T @ src_c) / max(len(src), 1)
    U, D, Vt = np.linalg.svd(cov)
    S = np.eye(3, dtype=np.float64)
    if np.linalg.det(U) * np.linalg.det(Vt) < 0:
        S[2, 2] = -1.0
    R = U @ S @ Vt
    if allow_scale:
        scale = float(np.trace(np.diag(D) @ S) / var_src)
        scale = max(1e-4, min(1e4, scale))
    else:
        scale = 1.0
    t = dst_mean - scale * (R @ src_mean)
    return scale, R, t


def _run_icp(
    src_pts: np.ndarray,
    dst_pts: np.ndarray,
    dst_tree: cKDTree,
    init_scale: float,
    init_R: np.ndarray,
    init_t: np.ndarray,
    *,
    allow_scale: bool,
    max_iters: int = 35,
    trim_fraction: float = 0.90,
) -> Tuple[float, np.ndarray, np.ndarray, float]:
    """Run trimmed iterative closest point (rigid or similarity)."""
    scale = float(init_scale)
    R = init_R.copy()
    t = init_t.copy()

    prev_err = float("inf")
    for _ in range(max_iters):
        transformed = scale * (src_pts @ R.T) + t
        dists, idx = dst_tree.query(transformed, workers=-1)
        if trim_fraction < 0.999 and len(dists) > 50:
            cutoff = float(np.quantile(dists, trim_fraction))
            inliers = dists <= max(cutoff, 1e-6)
            if int(np.sum(inliers)) < 20:
                inliers = np.ones(len(dists), dtype=bool)
        else:
            inliers = np.ones(len(dists), dtype=bool)

        mean_err = float(np.mean(dists[inliers]))
        ds, dR, dt = _umeyama_3d(transformed[inliers], dst_pts[idx[inliers]], allow_scale=allow_scale)
        # Compose: new_x = ds * dR @ (scale * R @ x + t) + dt
        scale = scale * ds
        R = dR @ R
        t = ds * (dR @ t) + dt

        if abs(prev_err - mean_err) < 1e-4:
            break
        prev_err = mean_err

    transformed = scale * (src_pts @ R.T) + t
    d_c2r, _ = dst_tree.query(transformed, workers=-1)
    src_tree = cKDTree(transformed)
    d_r2c, _ = src_tree.query(dst_pts, workers=-1)
    sym_chamfer = 0.5 * (float(np.mean(d_c2r)) + float(np.mean(d_r2c)))
    return scale, R, t, sym_chamfer


def align_point_clouds(
    cand_pts: np.ndarray,
    ref_pts: np.ndarray,
    *,
    allow_scale: bool,
    icp_iters: int = 40,
    seed: int = 42,
) -> Tuple[float, np.ndarray, np.ndarray]:
    """Global PCA multi-start + fine ICP alignment (rigid metric or similarity)."""
    rng = np.random.default_rng(seed)
    c_coarse_idx = rng.choice(len(cand_pts), size=min(2500, len(cand_pts)), replace=False)
    r_coarse_idx = rng.choice(len(ref_pts), size=min(2500, len(ref_pts)), replace=False)
    c_coarse = cand_pts[c_coarse_idx]
    r_coarse = ref_pts[r_coarse_idx]

    c_center, _, c_basis = _pca_basis(c_coarse)
    r_center, _, r_basis = _pca_basis(r_coarse)

    init_scales = [1.0]
    if allow_scale:
        c_rms = float(np.sqrt(np.mean(np.sum((c_coarse - c_center) ** 2, axis=1))))
        r_rms = float(np.sqrt(np.mean(np.sum((r_coarse - r_center) ** 2, axis=1))))
        s_rms = r_rms / max(c_rms, 1e-9)
        c_diag = float(np.linalg.norm(c_coarse.max(axis=0) - c_coarse.min(axis=0)))
        r_diag = float(np.linalg.norm(r_coarse.max(axis=0) - r_coarse.min(axis=0)))
        s_diag = r_diag / max(c_diag, 1e-9)
        init_scales = [s_rms]
        if abs(s_diag - s_rms) / max(s_rms, 1e-9) > 0.12:
            init_scales.append(s_diag)

    rotations = _candidate_rotations_from_pca(c_basis, r_basis)
    r_coarse_tree = cKDTree(r_coarse)

    scored: List[Tuple[float, float, np.ndarray, np.ndarray]] = []
    for s0 in init_scales:
        for R0 in rotations:
            t0 = r_center - s0 * (R0 @ c_center)
            x0 = s0 * (c_coarse @ R0.T) + t0
            d_c2r, _ = r_coarse_tree.query(x0, workers=-1)
            c_tree0 = cKDTree(x0)
            d_r2c, _ = c_tree0.query(r_coarse, workers=-1)
            score0 = 0.5 * (float(np.mean(d_c2r)) + float(np.mean(d_r2c)))
            scored.append((score0, s0, R0, t0))

    scored.sort(key=lambda item: item[0])
    top_k = scored[:6]

    # Medium ICP on top 6 initializations
    best_coarse = (float("inf"), 1.0, np.eye(3), np.zeros(3))
    for _, s0, R0, t0 in top_k:
        s1, R1, t1, err1 = _run_icp(
            c_coarse,
            r_coarse,
            r_coarse_tree,
            s0,
            R0,
            t0,
            allow_scale=allow_scale,
            max_iters=18,
            trim_fraction=0.92,
        )
        if err1 < best_coarse[0]:
            best_coarse = (err1, s1, R1, t1)

    # Fine ICP on up to 12,000 points
    c_fine_idx = rng.choice(len(cand_pts), size=min(12000, len(cand_pts)), replace=False)
    r_fine_idx = rng.choice(len(ref_pts), size=min(12000, len(ref_pts)), replace=False)
    c_fine = cand_pts[c_fine_idx]
    r_fine = ref_pts[r_fine_idx]
    r_fine_tree = cKDTree(r_fine)

    s_final, R_final, t_final, _ = _run_icp(
        c_fine,
        r_fine,
        r_fine_tree,
        best_coarse[1],
        best_coarse[2],
        best_coarse[3],
        allow_scale=allow_scale,
        max_iters=icp_iters,
        trim_fraction=0.95,
    )
    return s_final, R_final, t_final


def evaluate_alignment_metrics(
    cand_pts_aligned: np.ndarray,
    ref_pts: np.ndarray,
    scale_factor: float,
) -> Tuple[Dict[str, Any], np.ndarray, np.ndarray]:
    """Compute bidirectional surface error metrics (mm) between aligned candidate and reference."""
    ref_tree = cKDTree(ref_pts)
    cand_tree = cKDTree(cand_pts_aligned)

    d_c2r, _ = ref_tree.query(cand_pts_aligned, workers=-1)
    d_r2c, _ = cand_tree.query(ref_pts, workers=-1)
    d_both = np.concatenate([d_c2r, d_r2c])

    chamfer_l1 = 0.5 * (float(np.mean(d_c2r)) + float(np.mean(d_r2c)))
    chamfer_rms = float(math.sqrt(0.5 * (float(np.mean(d_c2r ** 2)) + float(np.mean(d_r2c ** 2)))))

    def _fscore(thresh_mm: float) -> Tuple[float, float, float]:
        prec = float(np.mean(d_c2r <= thresh_mm) * 100.0)
        rec = float(np.mean(d_r2c <= thresh_mm) * 100.0)
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 1e-9 else 0.0
        return round(prec, 2), round(rec, 2), round(f1, 2)

    p2, r2, f2 = _fscore(2.0)
    p5, r5, f5 = _fscore(5.0)
    comp_3mm = round(float(np.mean(d_r2c <= 3.0) * 100.0), 2)
    comp_5mm = round(float(np.mean(d_r2c <= 5.0) * 100.0), 2)

    metrics = {
        "scale_factor": round(float(scale_factor), 5),
        "chamfer_mm": round(chamfer_l1, 3),
        "chamfer_rms_mm": round(chamfer_rms, 3),
        "c2r_mean_mm": round(float(np.mean(d_c2r)), 3),
        "r2c_mean_mm": round(float(np.mean(d_r2c)), 3),
        "p50_mm": round(float(np.percentile(d_both, 50)), 3),
        "p90_mm": round(float(np.percentile(d_both, 90)), 3),
        "p95_mm": round(float(np.percentile(d_both, 95)), 3),
        "c2r_p50_mm": round(float(np.percentile(d_c2r, 50)), 3),
        "c2r_p95_mm": round(float(np.percentile(d_c2r, 95)), 3),
        "r2c_p50_mm": round(float(np.percentile(d_r2c, 50)), 3),
        "r2c_p95_mm": round(float(np.percentile(d_r2c, 95)), 3),
        "hausdorff_mm": round(float(max(np.max(d_c2r), np.max(d_r2c))), 3),
        "precision_2mm_pct": p2,
        "recall_2mm_pct": r2,
        "fscore_2mm_pct": f2,
        "precision_5mm_pct": p5,
        "recall_5mm_pct": r5,
        "fscore_5mm_pct": f5,
        "completeness_3mm_pct": comp_3mm,
        "completeness_5mm_pct": comp_5mm,
    }
    return metrics, d_c2r, d_r2c


def _render_benchmark_fallback_cv2(
    render_path: Path,
    rp: np.ndarray,
    cp: np.ndarray,
    err_c: np.ndarray,
    report: Dict[str, Any],
    vmax: float,
) -> None:
    """Pure OpenCV/Pillow multi-view orthographic error-map fallback when matplotlib is unavailable."""
    import cv2
    from PIL import Image

    w, h = 1440, 880
    canvas = np.full((h, w, 3), (11, 17, 32), dtype=np.uint8)
    views = [
        ("Top (X-Y)", 0, 1, 0),
        ("Side (X-Z)", 0, 2, 1),
        ("End (Y-Z)", 1, 2, 2),
    ]
    panel_w, panel_h = 440, 320
    margin_x, gap_x = 30, 30
    row_ys = [70, 420]

    def _draw_panel(pts: np.ndarray, ax0: int, ax1: int, x0: int, y0: int, title: str, colors: np.ndarray) -> None:
        cv2.rectangle(canvas, (x0, y0), (x0 + panel_w, y0 + panel_h), (17, 24, 39), -1)
        cv2.rectangle(canvas, (x0, y0), (x0 + panel_w, y0 + panel_h), (51, 65, 85), 1)
        cv2.putText(canvas, title, (x0 + 10, y0 + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (226, 232, 240), 1, cv2.LINE_AA)
        if len(pts) == 0:
            return
        px = pts[:, ax0]
        py = pts[:, ax1]
        xmin, xmax = float(px.min()), float(px.max())
        ymin, ymax = float(py.min()), float(py.max())
        span = max(xmax - xmin, ymax - ymin, 1e-3)
        cx = 0.5 * (xmin + xmax)
        cy = 0.5 * (ymin + ymax)
        pad = 28
        scale = min(panel_w - 2 * pad, panel_h - 46 - pad) / span
        u = np.round(x0 + panel_w * 0.5 + (px - cx) * scale).astype(np.int32)
        v = np.round(y0 + 34 + (panel_h - 34) * 0.5 - (py - cy) * scale).astype(np.int32)
        valid = (u >= x0 + 2) & (u < x0 + panel_w - 2) & (v >= y0 + 28) & (v < y0 + panel_h - 2)
        u_v, v_v, c_v = u[valid], v[valid], colors[valid]
        canvas[v_v, u_v] = c_v

    ref_colors = np.tile(np.array([[56, 189, 248]], dtype=np.uint8), (len(rp), 1))
    norm_err = np.clip((err_c / max(vmax, 1e-3)) * 255.0, 0, 255).astype(np.uint8)
    cmap_bgr = cv2.applyColorMap(norm_err.reshape(-1, 1), cv2.COLORMAP_TURBO).reshape(-1, 3)
    cand_colors = cmap_bgr[:, ::-1]  # BGR -> RGB

    cv2.putText(
        canvas,
        "OrbitScan Photogrammetry Benchmark (Similarity-Aligned Error Map)",
        (margin_x, 42),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.85,
        (248, 250, 252),
        2,
        cv2.LINE_AA,
    )

    for label, ax0, ax1, col in views:
        x0 = margin_x + col * (panel_w + gap_x)
        _draw_panel(rp, ax0, ax1, x0, row_ys[0], f"Reference - {label}", ref_colors)
        _draw_panel(cp, ax0, ax1, x0, row_ys[1], f"Candidate (0-{vmax:.0f} mm) - {label}", cand_colors)

    sim = report["similarity_icp"]
    rig = report["rigid_metric_icp"]
    cstats = report["candidate"]
    ar = report["aspect_ratio"]
    lines = [
        f"Watertight: {cstats['watertight']} | Faces: {cstats['faces']:,} | OBB Aspect Err: {ar['aspect_ratio_mean_err_pct']:.1f}% | Est Scale: {sim['scale_factor']:.4f}x",
        f"Similarity ICP: Chamfer {sim['chamfer_mm']:.2f} mm | P50 {sim['p50_mm']:.2f} mm | P95 {sim['p95_mm']:.2f} mm | F@2mm {sim['fscore_2mm_pct']:.1f}% | F@5mm {sim['fscore_5mm_pct']:.1f}% | Comp@5mm {sim['completeness_5mm_pct']:.1f}%",
        f"Rigid Metric ICP: Chamfer {rig['chamfer_mm']:.2f} mm | P50 {rig['p50_mm']:.2f} mm | P95 {rig['p95_mm']:.2f} mm | F@5mm {rig['fscore_5mm_pct']:.1f}% | Comp@5mm {rig['completeness_5mm_pct']:.1f}%",
    ]
    for idx, line in enumerate(lines):
        cv2.putText(canvas, line, (margin_x, 780 + idx * 30), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (203, 213, 225), 1, cv2.LINE_AA)

    render_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(canvas).save(str(render_path), format="PNG")


def render_benchmark_comparison(
    render_path: Path,
    ref_pts: np.ndarray,
    cand_sim_pts: np.ndarray,
    d_c2r_sim: np.ndarray,
    report: Dict[str, Any],
) -> None:
    """Save a crisp multi-view diagnostic PNG comparing reference vs similarity-aligned candidate."""
    # PCA-orient reference so longest axis is X, second is Y, third is Z for readable plots
    center, _, basis = _pca_basis(ref_pts)
    ref_p = (ref_pts - center) @ basis
    cand_p = (cand_sim_pts - center) @ basis

    # Subsample for snappy clean plotting
    step_r = max(1, len(ref_p) // 8000)
    step_c = max(1, len(cand_p) // 8000)
    rp = ref_p[::step_r]
    cp = cand_p[::step_c]
    err_c = d_c2r_sim[::step_c]
    vmax = max(10.0, min(50.0, float(np.percentile(err_c, 95))))

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        _render_benchmark_fallback_cv2(render_path, rp, cp, err_c, report, vmax)
        return

    fig = plt.figure(figsize=(16, 10), dpi=140, facecolor="#0b1120")
    fig.suptitle("OrbitScan Photogrammetry Benchmark (Similarity-Aligned Error Map)", color="#f8fafc", fontsize=15, fontweight="bold", y=0.97)

    views = [
        ("Top View (X-Y)", 0, 1, 1),
        ("Side View (X-Z)", 0, 2, 2),
        ("End View (Y-Z)", 1, 2, 3),
    ]

    for title, ax0, ax1, col_idx in views:
        # Row 1: Reference (cyan)
        ax_ref = fig.add_subplot(2, 3, col_idx, facecolor="#111827")
        ax_ref.scatter(rp[:, ax0], rp[:, ax1], s=1.2, c="#38bdf8", alpha=0.65, linewidths=0)
        ax_ref.set_title(f"Reference · {title}", color="#e2e8f0", fontsize=11)
        ax_ref.set_aspect("equal", adjustable="datalim")
        ax_ref.tick_params(colors="#94a3b8", labelsize=8)
        for sp in ax_ref.spines.values():
            sp.set_color("#334155")

        # Row 2: Candidate colored by error to reference (mm)
        ax_cand = fig.add_subplot(2, 3, 3 + col_idx, facecolor="#111827")
        sc = ax_cand.scatter(
            cp[:, ax0],
            cp[:, ax1],
            s=1.4,
            c=np.clip(err_c, 0.0, vmax),
            cmap="turbo",
            vmin=0.0,
            vmax=vmax,
            alpha=0.8,
            linewidths=0,
        )
        ax_cand.set_title(f"Candidate Error (0–{vmax:.0f} mm) · {title}", color="#e2e8f0", fontsize=11)
        ax_cand.set_aspect("equal", adjustable="datalim")
        ax_cand.tick_params(colors="#94a3b8", labelsize=8)
        for sp in ax_cand.spines.values():
            sp.set_color("#334155")

    cbar_ax = fig.add_axes([0.92, 0.14, 0.015, 0.32])
    cb = fig.colorbar(sc, cax=cbar_ax)
    cb.set_label("Candidate → Ref Error (mm)", color="#e2e8f0", fontsize=9)
    cb.ax.yaxis.set_tick_params(color="#94a3b8", labelcolor="#cbd5e1", labelsize=8)

    sim = report["similarity_icp"]
    rig = report["rigid_metric_icp"]
    cstats = report["candidate"]
    ar = report["aspect_ratio"]
    summary = (
        f"Watertight: {cstats['watertight']}  |  Faces: {cstats['faces']:,}  |  OBB Aspect Err: {ar['aspect_ratio_mean_err_pct']:.1f}%  |  "
        f"Est Scale: {sim['scale_factor']:.4f}x\n"
        f"Similarity ICP → Chamfer: {sim['chamfer_mm']:.2f} mm | P50: {sim['p50_mm']:.2f} mm | P95: {sim['p95_mm']:.2f} mm | "
        f"F@2mm: {sim['fscore_2mm_pct']:.1f}% | F@5mm: {sim['fscore_5mm_pct']:.1f}% | Comp@5mm: {sim['completeness_5mm_pct']:.1f}%\n"
        f"Rigid Metric ICP → Chamfer: {rig['chamfer_mm']:.2f} mm | P50: {rig['p50_mm']:.2f} mm | P95: {rig['p95_mm']:.2f} mm | "
        f"F@5mm: {rig['fscore_5mm_pct']:.1f}% | Comp@5mm: {rig['completeness_5mm_pct']:.1f}%"
    )
    fig.text(0.5, 0.02, summary, ha="center", va="bottom", color="#cbd5e1", fontsize=9.5, family="monospace")

    fig.subplots_adjust(left=0.05, right=0.90, top=0.90, bottom=0.14, wspace=0.22, hspace=0.28)
    render_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(render_path), facecolor=fig.get_facecolor())
    plt.close(fig)


def benchmark_meshes(
    candidate_path: Path,
    reference_path: Path,
    *,
    samples: int = 25000,
    icp_iters: int = 40,
    seed: int = 42,
    render_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run full objective photogrammetry benchmark comparing candidate vs reference mesh."""
    cand_mesh = load_mesh_clean(candidate_path)
    ref_mesh = load_mesh_clean(reference_path)

    cand_stats = compute_mesh_stats(cand_mesh)
    ref_stats = compute_mesh_stats(ref_mesh)
    aspect_stats = compute_aspect_ratio_error(
        cand_stats["obb_extents_sorted_mm"],
        ref_stats["obb_extents_sorted_mm"],
    )

    cand_pts = sample_surface_deterministic(cand_mesh, samples, seed=seed)
    ref_pts = sample_surface_deterministic(ref_mesh, samples, seed=seed + 1)

    # 1. Rigid metric ICP (exact mm accuracy without rescaling)
    _, R_rig, t_rig = align_point_clouds(cand_pts, ref_pts, allow_scale=False, icp_iters=icp_iters, seed=seed)
    cand_rig = cand_pts @ R_rig.T + t_rig
    rigid_metrics, _, _ = evaluate_alignment_metrics(cand_rig, ref_pts, scale_factor=1.0)

    # 2. Similarity (scale-normalized) ICP (pure shape accuracy + optimal scale factor)
    s_sim, R_sim, t_sim = align_point_clouds(cand_pts, ref_pts, allow_scale=True, icp_iters=icp_iters, seed=seed)
    cand_sim = s_sim * (cand_pts @ R_sim.T) + t_sim
    sim_metrics, d_c2r_sim, _ = evaluate_alignment_metrics(cand_sim, ref_pts, scale_factor=s_sim)

    report: Dict[str, Any] = {
        "samples_per_mesh": int(samples),
        "candidate": cand_stats,
        "reference": ref_stats,
        "aspect_ratio": aspect_stats,
        "estimated_scale_factor": sim_metrics["scale_factor"],
        "rigid_metric_icp": rigid_metrics,
        "similarity_icp": sim_metrics,
    }

    if render_path is not None:
        render_benchmark_comparison(render_path, ref_pts, cand_sim, d_c2r_sim, report)

    return report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Objective 3D photogrammetry mesh benchmark (Rigid Metric ICP + Similarity ICP)."
    )
    parser.add_argument("--candidate", required=True, type=Path, help="Path to candidate reconstructed mesh (STL/OBJ/PLY).")
    parser.add_argument("--reference", required=True, type=Path, help="Path to ground-truth reference mesh (STL/OBJ/PLY).")
    parser.add_argument("--out-json", type=Path, default=None, help="Optional path to write full JSON metrics report.")
    parser.add_argument("--render", type=Path, default=None, help="Optional path to save visual error-map comparison PNG.")
    parser.add_argument("--samples", type=int, default=25000, help="Uniform surface sample count per mesh (default: 25000).")
    parser.add_argument("--icp-iters", type=int, default=40, help="Fine ICP iterations (default: 40).")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed (default: 42).")
    args = parser.parse_args()

    report = benchmark_meshes(
        args.candidate,
        args.reference,
        samples=args.samples,
        icp_iters=args.icp_iters,
        seed=args.seed,
        render_path=args.render,
    )

    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, indent=2))

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
