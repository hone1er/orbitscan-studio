# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dual-Pass Flip & Automatic Top+Bottom ICP Stitching for OrbitScan Studio.

When scanning a plastic part on a turntable, the bottom face resting on the
platter is occluded during Pass A (often producing a noisy or bulged base cap
in photogrammetry). Flipping the part for Pass B (180° upside-down or 90° onto
a side) exposes the occluded base while leaving a large overlapping sidewall
region. This module:
  1. Excludes each pass's occluded turntable resting base during ICP sampling
     so opposing resting-bottom blobs do not bias registration.
  2. Performs an expanded SO(3) + 24-frame PCA global candidate search anchored
     on full-mesh centroids (and median-radius scale initialization when
     `allow_scale=True`), scored by bidirectional trimmed surface distance with
     normal agreement.
  3. Refines the top 6 angularly diverse candidates with coarse-to-fine
     normal-compatible Trimmed Point-to-Point ICP (Kabsch or bounded Umeyama
     Sim(3) uniform scale in [0.85, 1.18] when `allow_scale=True`) followed by
     Trimmed Point-to-Plane Gauss-Newton ICP with tightening trim ratio.
  4. Adaptively merges the aligned passes:
     - Exact `manifold3d` CSG boolean union when requested (`merge_mode="union"`)
       or when `merge_mode="auto"` and both watertight meshes agree tightly
       (`p90_error_mm < 0.6` and `icp_rms_mm < 0.30`).
     - Visibility-trimmed Screened Poisson blending otherwise, executed strictly
       in an isolated child subprocess (`threads=1`, sub-micron deterministic
       jitter) so `pymeshlab` C++ bindings can never terminate the host server,
       with a crash-proof Visibility-Weighted SDF + `skimage.measure.marching_cubes`
       (and manifold/concat) fallback.
  5. Removes stray disconnected micro-shells across all merge modes and
     re-seats the final watertight 360° solid cleanly at Z = 0.
"""

from __future__ import annotations

import itertools
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from backend import process_launcher

import manifold3d as m3d
import numpy as np
import trimesh
from scipy.interpolate import RBFInterpolator
from scipy.spatial import cKDTree

VALID_MERGE_MODES = ("auto", "poisson", "union")
SCALE_BOUNDS = (0.85, 1.18)
NORMAL_COMPAT_COS = 0.25
SEAM_CONFIDENCE_FILENAME = "stitch_seam_confidence.bin"

_POISSON_SUBPROCESS_SCRIPT = r"""
import sys
from pathlib import Path
import numpy as np
import pymeshlab

in_npz = Path(sys.argv[1])
out_npz = Path(sys.argv[2])
done_flag = Path(sys.argv[3])
depth = int(sys.argv[4])
pointweight = float(sys.argv[5])
samplespernode = float(sys.argv[6])

data = np.load(str(in_npz))
pts = np.ascontiguousarray(data["pts"], dtype=np.float64)
nrms = np.ascontiguousarray(data["nrms"], dtype=np.float64)

ms = pymeshlab.MeshSet()
pm = pymeshlab.Mesh(vertex_matrix=pts, v_normals_matrix=nrms)
ms.add_mesh(pm, "dual_pass_oriented_cloud")
ms.generate_surface_reconstruction_screened_poisson(
    depth=depth,
    pointweight=pointweight,
    samplespernode=samplespernode,
    preclean=False,
    threads=1,
)
out_pm = ms.current_mesh()
verts = np.asarray(out_pm.vertex_matrix(), dtype=np.float64)
faces = np.asarray(out_pm.face_matrix(), dtype=np.int64)
if len(verts) == 0 or len(faces) == 0:
    sys.exit(2)

np.savez(str(out_npz), verts=verts, faces=faces)
done_flag.write_text("ok", encoding="utf-8")
"""


def _ensure_outward_normals(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Return a copy of `mesh` oriented with predominantly outward-pointing normals."""
    out = mesh.copy()
    if len(out.faces) == 0:
        return out
    if out.is_watertight:
        if float(out.volume) < 0.0:
            out.invert()
        return out
    try:
        areas = np.asarray(out.area_faces, dtype=np.float64)
        total_area = float(np.sum(areas))
        if total_area > 1e-12:
            centers = np.asarray(out.triangles_center, dtype=np.float64)
            normals = np.asarray(out.face_normals, dtype=np.float64)
            centroid = np.sum(centers * areas[:, None], axis=0) / total_area
            radial_score = float(np.sum(np.sum((centers - centroid) * normals, axis=1) * areas))
            if radial_score < 0.0:
                out.invert()
    except Exception:
        pass
    return out


def _deterministic_sample_surface_with_normals(
    mesh: trimesh.Trimesh, count: int, seed: int = 42
) -> tuple[np.ndarray, np.ndarray]:
    """Area-weighted deterministic surface point + unit normal sampler."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(faces) == 0:
        pts = verts[:count].copy()
        nrm = np.tile(np.array([0.0, 0.0, 1.0]), (len(pts), 1))
        return pts, nrm

    tri_verts = verts[faces]
    cross = np.cross(tri_verts[:, 1] - tri_verts[:, 0], tri_verts[:, 2] - tri_verts[:, 0])
    norms = np.linalg.norm(cross, axis=1)
    areas = 0.5 * norms
    face_normals = cross / np.maximum(norms[:, None], 1e-12)
    total_area = float(np.sum(areas))
    if total_area <= 1e-12:
        pts = verts[:count].copy()
        nrm = np.tile(np.array([0.0, 0.0, 1.0]), (len(pts), 1))
        return pts, nrm

    probs = areas / total_area
    rng = np.random.default_rng(seed)
    face_idx = rng.choice(len(faces), size=count, replace=True, p=probs)
    r1 = np.sqrt(rng.random(count))
    r2 = rng.random(count)
    a = 1.0 - r1
    b = r1 * (1.0 - r2)
    c = r1 * r2

    chosen = tri_verts[face_idx]
    pts = (
        a[:, None] * chosen[:, 0]
        + b[:, None] * chosen[:, 1]
        + c[:, None] * chosen[:, 2]
    )
    return pts, face_normals[face_idx]


def _sample_visibility_aware_icp_points(
    mesh: trimesh.Trimesh,
    count: int,
    *,
    seed: int = 42,
    min_sidewall_samples: int = 200,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Sample surface points & outward unit normals while excluding the mesh's
    occluded turntable resting base (lowest ~8% Z height or downward-facing
    normals `nz < -0.70` in the lowest ~18% Z height). Falls back to full-mesh
    sampling if fewer than `min_sidewall_samples` sidewall samples remain.

    Returns `(pts_vis, nrm_vis, full_pts_pool)` so full-mesh centroids and
    median radii remain unbiased by asymmetric Z-band visibility cuts.
    """
    pool_count = max(int(count * 2.2), min_sidewall_samples * 3, 2500)
    pts_pool, nrm_pool = _deterministic_sample_surface_with_normals(mesh, pool_count, seed=seed)
    if len(pts_pool) == 0:
        return pts_pool, nrm_pool, pts_pool

    z_min = float(mesh.bounds[0][2])
    z_max = float(mesh.bounds[1][2])
    height = max(z_max - z_min, 1e-6)
    z_rel = (pts_pool[:, 2] - z_min) / height

    visible_mask = (z_rel >= 0.08) & ~((z_rel < 0.18) & (nrm_pool[:, 2] < -0.70))
    n_visible = int(np.sum(visible_mask))
    if n_visible < min_sidewall_samples:
        return pts_pool[:count], nrm_pool[:count], pts_pool[:count]

    pts_vis = pts_pool[visible_mask]
    nrm_vis = nrm_pool[visible_mask]
    if len(pts_vis) >= count:
        return pts_vis[:count], nrm_vis[:count], pts_pool[:count]
    return pts_vis, nrm_vis, pts_pool[:count]


def _skew(v: np.ndarray) -> np.ndarray:
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    return np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]], dtype=np.float64)


def _rodrigues_step(omega: np.ndarray) -> np.ndarray:
    theta = float(np.linalg.norm(omega))
    if theta < 1e-10:
        return np.eye(3, dtype=np.float64)
    K = _skew(omega / theta)
    return np.eye(3, dtype=np.float64) + np.sin(theta) * K + (1.0 - np.cos(theta)) * (K @ K)


def _rot_x(deg: float) -> np.ndarray:
    rad = np.deg2rad(deg)
    c, s = np.cos(rad), np.sin(rad)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=np.float64)


def _rot_y(deg: float) -> np.ndarray:
    rad = np.deg2rad(deg)
    c, s = np.cos(rad), np.sin(rad)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=np.float64)


def _rot_z(deg: float) -> np.ndarray:
    rad = np.deg2rad(deg)
    c, s = np.cos(rad), np.sin(rad)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _rotation_geodesic_deg(R1: np.ndarray, R2: np.ndarray) -> float:
    cos_val = float(np.clip((np.trace(R1.T @ R2) - 1.0) * 0.5, -1.0, 1.0))
    return float(np.rad2deg(np.arccos(cos_val)))


def _pca_right_handed_basis(pts: np.ndarray) -> np.ndarray:
    """Compute a 3x3 right-handed orthonormal PCA basis (columns ordered by descending variance)."""
    centered = pts - pts.mean(axis=0, keepdims=True)
    cov = (centered.T @ centered) / max(len(pts), 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    V = eigvecs[:, order].astype(np.float64)
    if float(np.linalg.det(V)) < 0.0:
        V[:, 2] *= -1.0
    return V


def _octahedral_rotations() -> list[np.ndarray]:
    """Return all 24 right-handed signed permutation matrices in SO(3)."""
    mats: list[np.ndarray] = []
    for perm in itertools.permutations((0, 1, 2)):
        for signs in itertools.product((-1.0, 1.0), repeat=3):
            P = np.zeros((3, 3), dtype=np.float64)
            for col, (row, sgn) in enumerate(zip(perm, signs, strict=True)):
                P[row, col] = sgn
            if float(np.linalg.det(P)) > 0.5:
                mats.append(P)
    return mats


def _build_global_candidates(
    pts_a: np.ndarray,
    pts_b: np.ndarray,
    *,
    flip_pass_b: bool,
) -> list[tuple[str, float, np.ndarray]]:
    """
    Build the expanded SO(3) + 24-frame PCA candidate rotation list:
      - flip_pass_b=True:
          Rx(180) x 24 yaws, Rx(±90) / Ry(±90) x 12 yaws each,
          no_flip x 12 yaws, and 24 right-handed PCA principal-axis alignments.
      - flip_pass_b=False:
          no_flip x 24 yaws and 24 right-handed PCA principal-axis alignments.
    """
    raw: list[tuple[str, float, np.ndarray]] = []
    yaws_24 = np.linspace(0.0, 345.0, 24)
    yaws_12 = np.linspace(0.0, 330.0, 12)

    if flip_pass_b:
        for yaw in yaws_24:
            raw.append(("flip_x180", float(yaw), _rot_z(float(yaw)) @ _rot_x(180.0)))
        for mode_name, R_base in (
            ("flip_x90", _rot_x(90.0)),
            ("flip_x270", _rot_x(-90.0)),
            ("flip_y90", _rot_y(90.0)),
            ("flip_y270", _rot_y(-90.0)),
            ("no_flip", np.eye(3, dtype=np.float64)),
        ):
            for yaw in yaws_12:
                raw.append((mode_name, float(yaw), _rot_z(float(yaw)) @ R_base))
    else:
        for yaw in yaws_24:
            raw.append(("no_flip", float(yaw), _rot_z(float(yaw))))

    V_a = _pca_right_handed_basis(pts_a)
    V_b = _pca_right_handed_basis(pts_b)
    for idx_p, P in enumerate(_octahedral_rotations()):
        R_pca = V_a @ P @ V_b.T
        yaw_approx = float(np.rad2deg(np.arctan2(R_pca[1, 0], R_pca[0, 0])) % 360.0)
        raw.append((f"pca_{idx_p:02d}", yaw_approx, R_pca))

    return raw


def _select_diverse_candidates(
    scored: list[tuple[float, float, str, np.ndarray, np.ndarray, float]],
    *,
    limit: int = 6,
    min_angle_deg: float = 18.0,
    ensure_mode: str | None = None,
) -> list[tuple[float, float, str, np.ndarray, np.ndarray, float]]:
    """Select top `limit` candidates separated by at least `min_angle_deg` on SO(3)."""
    selected: list[tuple[float, float, str, np.ndarray, np.ndarray, float]] = []
    leftovers: list[tuple[float, float, str, np.ndarray, np.ndarray, float]] = []
    for cand in scored:
        R_cand = cand[3]
        if all(_rotation_geodesic_deg(R_cand, s[3]) >= min_angle_deg for s in selected):
            selected.append(cand)
            if len(selected) >= limit:
                break
        else:
            leftovers.append(cand)
    if len(selected) < limit:
        for cand in leftovers:
            selected.append(cand)
            if len(selected) >= limit:
                break

    if ensure_mode and selected and not any(c[2] == ensure_mode for c in selected):
        best_mode_cand = next((c for c in scored if c[2] == ensure_mode), None)
        if best_mode_cand is not None:
            if all(_rotation_geodesic_deg(best_mode_cand[3], s[3]) >= min_angle_deg for s in selected):
                selected[-1] = best_mode_cand
    return selected


def _trimmed_icp(
    source_pts: np.ndarray,
    source_normals: np.ndarray,
    target_tree: cKDTree,
    target_pts: np.ndarray,
    target_normals: np.ndarray,
    init_R: np.ndarray,
    init_t: np.ndarray,
    *,
    init_scale: float = 1.0,
    allow_scale: bool = False,
    scale_bounds: tuple[float, float] = SCALE_BOUNDS,
    max_iterations: int = 45,
    trim_ratio: float = 0.72,
    normal_cos_thresh: float = NORMAL_COMPAT_COS,
    tol: float = 1e-4,
) -> tuple[np.ndarray, np.ndarray, float, float, float]:
    """
    Normal-compatible Trimmed Point-to-Point ICP using Kabsch SVD (rigid SE(3))
    or bounded Umeyama Sim(3) uniform scale when `allow_scale=True`.
    Returns `(R, t, scale, trimmed_rms_mm, inlier_fraction)`.
    """
    R = init_R.copy()
    t = init_t.copy()
    s = float(np.clip(init_scale, scale_bounds[0], scale_bounds[1])) if allow_scale else 1.0
    prev_rms = float("inf")
    last_rms = float("inf")
    inlier_frac = 0.0

    q_workers = -1 if len(source_pts) >= 4000 else 1
    n_pts = len(source_pts)
    k_target = max(24, int(n_pts * trim_ratio))

    for _ in range(max_iterations):
        transformed = s * (source_pts @ R.T) + t
        n_src_rot = source_normals @ R.T
        dists, indices = target_tree.query(transformed, workers=q_workers)
        dots = np.sum(n_src_rot * target_normals[indices], axis=1)
        normal_ok = dots > normal_cos_thresh

        if int(np.sum(normal_ok)) >= 24:
            ok_idx = np.flatnonzero(normal_ok)
            ok_dists = dists[ok_idx]
            k_eff = min(k_target, len(ok_dists))
            k_part = min(k_eff, len(ok_dists) - 1)
            med_idx = len(ok_dists) // 2
            part = np.partition(ok_dists, [k_part, med_idx])
            cutoff_pct = float(part[k_part])
            med = float(part[med_idx])
            thresh = max(min(cutoff_pct, max(2.5 * med, 0.15)), 1e-6)
            sub_mask = ok_dists <= thresh
            if int(np.sum(sub_mask)) < 24:
                order = np.argsort(ok_dists)[:24]
                chosen = ok_idx[order]
            else:
                chosen = ok_idx[sub_mask]
            mask = np.zeros(n_pts, dtype=bool)
            mask[chosen] = True
        else:
            k_part = min(k_target, n_pts - 1)
            med_idx = n_pts // 2
            part = np.partition(dists, [k_part, med_idx])
            cutoff_pct = float(part[k_part])
            med = float(part[med_idx])
            thresh = max(min(cutoff_pct, max(2.5 * med, 0.15)), 1e-6)
            mask = dists <= thresh
            if int(np.sum(mask)) < 16:
                order = np.argsort(dists)[:16]
                mask = np.zeros(n_pts, dtype=bool)
                mask[order] = True

        src_in = transformed[mask]
        dst_in = target_pts[indices[mask]]
        inlier_frac = float(np.mean(mask))
        last_rms = float(np.sqrt(np.mean(dists[mask] ** 2)))

        src_mean = src_in.mean(axis=0)
        dst_mean = dst_in.mean(axis=0)
        X = src_in - src_mean
        Y = dst_in - dst_mean
        H = X.T @ Y
        U, singular_vals, Vt = np.linalg.svd(H)
        dR = Vt.T @ U.T
        s_sign = np.ones(3, dtype=np.float64)
        if float(np.linalg.det(dR)) < 0.0:
            Vt[-1, :] *= -1.0
            s_sign[-1] = -1.0
            dR = Vt.T @ U.T

        eff_ds = 1.0
        if allow_scale:
            var_x = float(np.sum(X * X))
            if var_x > 1e-12:
                ds = float(np.sum(singular_vals * s_sign) / var_x)
                new_s = float(np.clip(s * ds, scale_bounds[0], scale_bounds[1]))
                eff_ds = new_s / max(s, 1e-12)
                s = new_s

        dt = dst_mean - eff_ds * (dR @ src_mean)
        R = dR @ R
        t = eff_ds * (dR @ t) + dt

        if abs(prev_rms - last_rms) < tol and abs(eff_ds - 1.0) < 1e-4:
            break
        prev_rms = last_rms

    return R, t, s, last_rms, inlier_frac


def _trimmed_point_to_plane_icp(
    source_pts: np.ndarray,
    source_normals: np.ndarray,
    target_tree: cKDTree,
    target_pts: np.ndarray,
    target_normals: np.ndarray,
    init_R: np.ndarray,
    init_t: np.ndarray,
    *,
    init_scale: float = 1.0,
    allow_scale: bool = False,
    scale_bounds: tuple[float, float] = SCALE_BOUNDS,
    max_iterations: int = 25,
    trim_ratio_start: float = 0.72,
    trim_ratio_end: float = 0.65,
    normal_cos_thresh: float = NORMAL_COMPAT_COS,
    tol: float = 1e-4,
) -> tuple[np.ndarray, np.ndarray, float, float, float]:
    """
    Scale-normalized 6-DoF (or 7-DoF Sim(3) when `allow_scale=True`) Trimmed
    Point-to-Plane Gauss-Newton ICP with normal compatibility and progressive
    trim tightening from `trim_ratio_start` down to `trim_ratio_end`.
    """
    R = init_R.copy()
    t = init_t.copy()
    s = float(np.clip(init_scale, scale_bounds[0], scale_bounds[1])) if allow_scale else 1.0

    best_R = R.copy()
    best_t = t.copy()
    best_s = s
    best_rms = float("inf")
    best_inlier = 0.0
    prev_rms = float("inf")

    q_workers = -1 if len(source_pts) >= 4000 else 1
    n_pts = len(source_pts)
    trim_end = min(trim_ratio_start, trim_ratio_end)

    for it in range(max_iterations):
        alpha = float(it) / max(max_iterations - 1, 1)
        cur_trim = trim_ratio_start + alpha * (trim_end - trim_ratio_start)

        transformed = s * (source_pts @ R.T) + t
        n_src_rot = source_normals @ R.T
        dists, indices = target_tree.query(transformed, workers=q_workers)
        q = target_pts[indices]
        n = target_normals[indices]
        dots = np.sum(n_src_rot * n, axis=1)
        normal_ok = dots > normal_cos_thresh

        k_keep = max(24, int(n_pts * cur_trim))
        if int(np.sum(normal_ok)) >= 24:
            ok_idx = np.flatnonzero(normal_ok)
            ok_dists = dists[ok_idx]
            k_eff = min(k_keep, len(ok_dists))
            k_part = min(k_eff, len(ok_dists) - 1)
            cutoff = float(np.partition(ok_dists, k_part)[k_part])
            chosen = ok_idx[ok_dists <= max(cutoff, 1e-6)]
            if len(chosen) < 24:
                chosen = ok_idx[np.argsort(ok_dists)[:24]]
            mask = np.zeros(n_pts, dtype=bool)
            mask[chosen] = True
        else:
            k_part = min(k_keep, n_pts - 1)
            cutoff = float(np.partition(dists, k_part)[k_part])
            mask = dists <= max(cutoff, 1e-6)
            if int(np.sum(mask)) < 24:
                break

        p_in = transformed[mask]
        q_in = q[mask]
        n_in = n[mask]
        err_in = np.sum((p_in - q_in) * n_in, axis=1)
        cur_rms = float(np.sqrt(np.mean(err_in ** 2)))
        cur_inlier = float(np.mean(mask))

        if cur_rms < best_rms:
            best_rms = cur_rms
            best_inlier = cur_inlier
            best_R = R.copy()
            best_t = t.copy()
            best_s = s

        # Center & scale-normalize around inlier centroid for conditioned LM system
        c = p_in.mean(axis=0)
        p_c = p_in - c
        L_scale = max(float(np.mean(np.linalg.norm(p_c, axis=1))), 1.0)
        u_c = p_c / L_scale

        cross_un = np.cross(u_c, n_in)
        if allow_scale:
            rad_un = np.sum(u_c * n_in, axis=1, keepdims=True)
            A = np.hstack([cross_un, n_in, rad_un])
            dof = 7
        else:
            A = np.hstack([cross_un, n_in])
            dof = 6
        b = -err_in

        ATA = A.T @ A + 1e-4 * np.eye(dof, dtype=np.float64)
        ATb = A.T @ b
        try:
            xi = np.linalg.solve(ATA, ATb)
        except np.linalg.LinAlgError:
            break

        omega = xi[:3] / L_scale
        omega_norm = float(np.linalg.norm(omega))
        if omega_norm > np.deg2rad(12.0):
            omega = omega * (np.deg2rad(12.0) / omega_norm)
        dR = _rodrigues_step(omega)
        dt_c = xi[3:6]

        eff_ds = 1.0
        if allow_scale:
            ds_step = float(np.clip(1.0 + (xi[6] / L_scale), 0.95, 1.05))
            new_s = float(np.clip(s * ds_step, scale_bounds[0], scale_bounds[1]))
            eff_ds = new_s / max(s, 1e-12)
            s = new_s

        R = dR @ R
        t = eff_ds * (dR @ t) + (c + dt_c - eff_ds * (dR @ c))

        if abs(prev_rms - cur_rms) < tol and abs(eff_ds - 1.0) < 1e-4:
            break
        prev_rms = cur_rms

    return best_R, best_t, best_s, best_rms, best_inlier


def _evaluate_bidirectional_visible_fit(
    pts_a: np.ndarray,
    nrm_a: np.ndarray,
    tree_a: cKDTree,
    pts_b: np.ndarray,
    nrm_b: np.ndarray,
    tree_b: cKDTree,
    R: np.ndarray,
    t: np.ndarray,
    s: float,
    *,
    trim_ratio: float,
    bbox_diag_a: float,
    normal_cos_thresh: float = NORMAL_COMPAT_COS,
) -> dict[str, float]:
    """
    Evaluate bidirectional normal-consistent alignment error on visibility-filtered
    samples for final candidate selection and alignment quality telemetry.
    """
    penalty = max(5.0, 0.20 * bbox_diag_a)
    q_workers = -1 if max(len(pts_a), len(pts_b)) >= 4000 else 1

    # Forward: B -> A
    pts_b_al = s * (pts_b @ R.T) + t
    nrm_b_al = nrm_b @ R.T
    d_ba, idx_ba = tree_a.query(pts_b_al, workers=q_workers)
    q_a = pts_a[idx_ba]
    n_a = nrm_a[idx_ba]
    dot_ba = np.sum(nrm_b_al * n_a, axis=1)
    ok_ba = dot_ba > normal_cos_thresh
    p2pl_ba = np.abs(np.sum((pts_b_al - q_a) * n_a, axis=1))

    # Backward: A -> B
    pts_a_in_b = ((pts_a - t) / max(s, 1e-12)) @ R
    nrm_a_in_b = nrm_a @ R
    d_ab_raw, idx_ab = tree_b.query(pts_a_in_b, workers=q_workers)
    d_ab = d_ab_raw * s
    q_b_al = s * (pts_b[idx_ab] @ R.T) + t
    n_b_al = nrm_b[idx_ab] @ R.T
    dot_ab = np.sum(nrm_a_in_b * nrm_b[idx_ab], axis=1)
    ok_ab = dot_ab > normal_cos_thresh
    p2pl_ab = np.abs(np.sum((pts_a - q_b_al) * n_b_al, axis=1))

    def _trimmed_rms(vals: np.ndarray, ok: np.ndarray, pen: float) -> tuple[float, float]:
        eff = np.where(ok, vals, vals + pen)
        k = max(16, int(len(eff) * trim_ratio))
        k_idx = min(k, len(eff) - 1)
        kept = np.partition(eff, k_idx)[:k]
        rms_pen = float(np.sqrt(np.mean(kept * kept)))
        if int(np.sum(ok)) >= 16:
            ok_v = vals[ok]
            k_ok = min(k, len(ok_v))
            k_ok_idx = min(k_ok, len(ok_v) - 1)
            kept_ok = np.partition(ok_v, k_ok_idx)[:k_ok]
            rms_clean = float(np.sqrt(np.mean(kept_ok * kept_ok)))
        else:
            rms_clean = rms_pen
        return rms_pen, rms_clean

    p2pl_pen_ba, p2pl_clean_ba = _trimmed_rms(p2pl_ba, ok_ba, penalty)
    p2pl_pen_ab, p2pl_clean_ab = _trimmed_rms(p2pl_ab, ok_ab, penalty)
    p2p_pen_ba, _ = _trimmed_rms(d_ba, ok_ba, penalty)
    p2p_pen_ab, _ = _trimmed_rms(d_ab, ok_ab, penalty)

    agree_frac = 0.5 * (float(np.mean(ok_ba)) + float(np.mean(ok_ab)))
    inlier_dist_thresh = max(2.0, 0.02 * bbox_diag_a)
    inlier_ba = float(np.mean(ok_ba & (d_ba <= inlier_dist_thresh)))
    inlier_ab = float(np.mean(ok_ab & (d_ab <= inlier_dist_thresh)))
    inlier_frac = 0.5 * (inlier_ba + inlier_ab)

    vis_all_dists = np.concatenate([d_ba, d_ab])
    vis_median = float(np.median(vis_all_dists))

    selection_score = (
        0.5 * (p2pl_pen_ba + p2pl_pen_ab)
        + 0.35 * 0.5 * (p2p_pen_ba + p2p_pen_ab)
    ) * (1.0 + 0.35 * (1.0 - agree_frac))

    rms_mm = 0.5 * (p2pl_clean_ba + p2pl_clean_ab)
    if agree_frac < 0.45:
        rms_mm = max(rms_mm, 0.5 * (p2pl_pen_ba + p2pl_pen_ab))

    return {
        "selection_score": float(selection_score),
        "rms_mm": float(rms_mm),
        "inlier_frac": float(inlier_frac),
        "agree_frac": float(agree_frac),
        "vis_median_mm": float(vis_median),
    }


def _compute_full_mesh_bidirectional_errors(
    mesh_a: trimesh.Trimesh,
    mesh_b_aligned: trimesh.Trimesh,
) -> tuple[float, float]:
    """
    Compute exact full-mesh bidirectional surface distance median & P90 (mm)
    via `trimesh.proximity.closest_point` (zero point-spacing floor on CAD meshes,
    while accurately detecting opposite occluded resting-bottom blobs).
    """
    max_faces = max(len(mesh_a.faces), len(mesh_b_aligned.faces))
    n_eval = 1000 if max_faces > 100_000 else 1500
    eval_a, _ = _deterministic_sample_surface_with_normals(mesh_a, n_eval, seed=501)
    eval_b, _ = _deterministic_sample_surface_with_normals(mesh_b_aligned, n_eval, seed=602)

    try:
        _, d_b2a, _ = trimesh.proximity.closest_point(mesh_a, eval_b)
        _, d_a2b, _ = trimesh.proximity.closest_point(mesh_b_aligned, eval_a)
        dists = np.concatenate([np.asarray(d_b2a, dtype=np.float64), np.asarray(d_a2b, dtype=np.float64)])
    except Exception:
        dense_a, _ = _deterministic_sample_surface_with_normals(mesh_a, 15000, seed=503)
        dense_b, _ = _deterministic_sample_surface_with_normals(mesh_b_aligned, 15000, seed=604)
        d_b2a, _ = cKDTree(dense_a).query(eval_b, workers=-1)
        d_a2b, _ = cKDTree(dense_b).query(eval_a, workers=-1)
        dists = np.concatenate([d_b2a, d_a2b])

    return float(np.median(dists)), float(np.percentile(dists, 90))


def _trimesh_to_manifold(mesh: trimesh.Trimesh) -> m3d.Manifold | None:
    """Convert a watertight trimesh to a valid positive-volume manifold3d.Manifold."""
    try:
        m = mesh.copy()
        if m.volume < 0:
            m.invert()
        verts = np.ascontiguousarray(m.vertices, dtype=np.float32)
        faces = np.ascontiguousarray(m.faces, dtype=np.uint32)
        mm = m3d.Mesh(vert_properties=verts, tri_verts=faces)
        mf = m3d.Manifold(mm)
        if mf.status() == m3d.Error.NoError and mf.volume() > 1e-3:
            return mf
    except Exception:
        pass
    return None


def _manifold_to_trimesh(mf: m3d.Manifold) -> trimesh.Trimesh:
    mm = mf.to_mesh()
    verts = np.asarray(mm.vert_properties[:, :3], dtype=np.float64)
    faces = np.asarray(mm.tri_verts, dtype=np.int64)
    return trimesh.Trimesh(vertices=verts, faces=faces, process=False)


def _apply_bounded_tps_refinement(
    mesh_a: trimesh.Trimesh,
    mesh_b_aligned: trimesh.Trimesh,
    pts_a_vis: np.ndarray,
    nrm_a_vis: np.ndarray,
    pts_b_vis_aligned: np.ndarray,
    nrm_b_vis_aligned: np.ndarray,
    *,
    bbox_diag_a: float,
    max_disp_mm: float | None = None,
    max_knots: int = 80,
) -> tuple[trimesh.Trimesh, Callable[[np.ndarray], np.ndarray] | None, dict[str, Any]]:
    """
    Fit a strictly bounded low-frequency Thin-Plate-Spline (RBF) residual warp
    mapping `mesh_b_aligned` onto `mesh_a` across normal-consistent visible overlap
    correspondences to remove slow photogrammetric bend/drift before blending.

    Strictly bounds per-vertex displacement by `cap_mm` and enforces an anti-fold
    face-normal preservation check so the warp can never invert or fold triangles.
    """
    cap_mm = float(max_disp_mm) if max_disp_mm is not None else min(6.0, max(1.5, 0.025 * bbox_diag_a))
    cap_mm = max(0.25, cap_mm)
    info: dict[str, Any] = {
        "applied": False,
        "cap_mm": round(cap_mm, 3),
        "before_rms_mm": None,
        "after_rms_mm": None,
        "max_disp_mm": 0.0,
        "knots_used": 0,
    }
    if len(pts_a_vis) < 40 or len(pts_b_vis_aligned) < 40:
        return mesh_b_aligned, None, info

    tree_a = cKDTree(pts_a_vis)
    dists, idxs = tree_a.query(pts_b_vis_aligned, workers=1)
    q_a = pts_a_vis[idxs]
    n_a = nrm_a_vis[idxs]
    dots = np.sum(nrm_b_vis_aligned * n_a, axis=1)

    max_corr = max(cap_mm * 1.5, 0.06 * bbox_diag_a)
    valid = (dots > 0.40) & (dists <= max_corr)
    n_valid = int(np.sum(valid))
    if n_valid < 24:
        return mesh_b_aligned, None, info

    src_ok = pts_b_vis_aligned[valid]
    dst_ok = q_a[valid]
    d_ok = dists[valid]
    before_rms = float(np.sqrt(np.mean(d_ok * d_ok)))
    info["before_rms_mm"] = round(before_rms, 4)

    # Select spatially diverse knot centers (farthest-point sampling) for low-frequency smoothness
    n_k = min(max_knots, n_valid)
    chosen = [0]
    min_d2 = np.sum((src_ok - src_ok[0]) ** 2, axis=1)
    for _ in range(1, n_k):
        nxt = int(np.argmax(min_d2))
        if min_d2[nxt] <= 1e-6:
            break
        chosen.append(nxt)
        d2_new = np.sum((src_ok - src_ok[nxt]) ** 2, axis=1)
        min_d2 = np.minimum(min_d2, d2_new)

    if len(chosen) < 12:
        return mesh_b_aligned, None, info

    knots = src_ok[chosen]
    deltas = dst_ok[chosen] - knots
    # Clamp knot target displacements before fitting so extreme outliers never destabilize RBF
    knot_mag = np.linalg.norm(deltas, axis=1, keepdims=True)
    deltas = deltas * np.minimum(1.0, cap_mm / np.maximum(knot_mag, 1e-12))

    # Mildly regularized 3D thin-plate-spline RBF (low-frequency smooth bend only)
    smoothing = max(2.0, float(len(knots)) * 0.08)
    try:
        rbf = RBFInterpolator(knots, deltas, kernel="thin_plate_spline", smoothing=smoothing)
    except Exception:
        return mesh_b_aligned, None, info

    def _eval_clamped(points: np.ndarray, damp: float = 1.0) -> np.ndarray:
        raw_disp = np.asarray(rbf(points), dtype=np.float64) * damp
        mags = np.linalg.norm(raw_disp, axis=1, keepdims=True)
        scale = np.minimum(1.0, cap_mm / np.maximum(mags, 1e-12))
        return raw_disp * scale

    orig_verts = np.asarray(mesh_b_aligned.vertices, dtype=np.float64)
    orig_normals = np.asarray(mesh_b_aligned.face_normals, dtype=np.float64)
    faces = np.asarray(mesh_b_aligned.faces, dtype=np.int64)

    accepted_damp: float | None = None
    accepted_verts: np.ndarray | None = None
    accepted_disp: np.ndarray | None = None

    for damp in (1.0, 0.5, 0.25):
        disp_v = _eval_clamped(orig_verts, damp=damp)
        cand_verts = orig_verts + disp_v
        cand_mesh = trimesh.Trimesh(vertices=cand_verts, faces=faces, process=False)
        cand_normals = np.asarray(cand_mesh.face_normals, dtype=np.float64)
        flip_frac = float(np.mean(np.sum(cand_normals * orig_normals, axis=1) < 0.15))
        if flip_frac <= 0.005:
            accepted_damp = damp
            accepted_verts = cand_verts
            accepted_disp = disp_v
            break

    if accepted_damp is None or accepted_verts is None or accepted_disp is None:
        return mesh_b_aligned, None, info

    # Verify measurable improvement on visible overlap correspondences
    warped_src_ok = src_ok + _eval_clamped(src_ok, damp=accepted_damp)
    d_after, _ = tree_a.query(warped_src_ok, workers=1)
    after_rms = float(np.sqrt(np.mean(d_after * d_after)))
    info["after_rms_mm"] = round(after_rms, 4)

    if after_rms >= before_rms * 0.96:
        return mesh_b_aligned, None, info

    warped_mesh = trimesh.Trimesh(vertices=accepted_verts, faces=faces.copy(), process=False)
    damp_final = float(accepted_damp)

    def _warp_fn(points: np.ndarray) -> np.ndarray:
        return points + _eval_clamped(points, damp=damp_final)

    info.update({
        "applied": True,
        "max_disp_mm": round(float(np.max(np.linalg.norm(accepted_disp, axis=1))), 4),
        "knots_used": int(len(knots)),
    })
    return warped_mesh, _warp_fn, info


def _compute_and_write_seam_confidence(
    reloaded_mesh: trimesh.Trimesh,
    mesh_a_shifted: trimesh.Trimesh,
    mesh_b_aligned_shifted: trimesh.Trimesh,
    *,
    output_dir: Path,
    bbox_diag_a: float,
    merge_method: str,
    T_align: np.ndarray,
    z_shift: float,
    z_min_b_native: float,
    h_b_native: float,
) -> dict[str, Any]:
    """
    Compute a per-vertex float32 `seam_confidence` mask in [0.0, 1.0] for the exported
    stitched mesh, flagging high-disagreement overlap bands and culled resting-base
    fill zones, and write atomically to `output_dir / stitch_seam_confidence.bin`.
    """
    verts = np.asarray(reloaded_mesh.vertices, dtype=np.float64)
    n_verts = len(verts)
    if n_verts == 0:
        return {
            "file": SEAM_CONFIDENCE_FILENAME,
            "dtype": "float32_le",
            "vertex_count": 0,
            "mean_confidence": 1.0,
            "min_confidence": 1.0,
            "low_confidence_fraction": 0.0,
        }

    pts_a, _ = _deterministic_sample_surface_with_normals(mesh_a_shifted, min(20_000, max(4000, len(mesh_a_shifted.faces))), seed=911)
    pts_b, _ = _deterministic_sample_surface_with_normals(mesh_b_aligned_shifted, min(20_000, max(4000, len(mesh_b_aligned_shifted.faces))), seed=922)
    d_a, _ = cKDTree(pts_a).query(verts, workers=-1)
    d_b, _ = cKDTree(pts_b).query(verts, workers=-1)

    scale_ref = max(1.5, 0.015 * bbox_diag_a)
    min_d = np.minimum(d_a, d_b)
    max_d = np.maximum(d_a, d_b)

    # Vertices far from BOTH passes (e.g. Poisson-bridged voids) drop sharply in confidence
    conf_gap = np.exp(-((min_d / scale_ref) ** 2))
    # Vertices where Pass A and Pass B strongly disagree (overlap seam / occluded base blob) drop moderately
    conf_disagree = np.where(
        max_d > scale_ref,
        np.clip(1.0 - 0.65 * np.tanh((max_d - scale_ref) / (2.0 * scale_ref)), 0.20, 1.0),
        1.0,
    )
    conf = conf_gap * conf_disagree

    if merge_method == "screened_poisson_blend":
        # Flag culled resting-base zones near Pass A's floor or Pass B's native floor
        z_min_a = float(mesh_a_shifted.bounds[0][2])
        h_a = max(float(mesh_a_shifted.bounds[1][2]) - z_min_a, 1e-6)
        z_rel_a = (verts[:, 2] - z_min_a) / h_a
        near_base_a = z_rel_a < 0.10

        # Map vertices back to Pass B's native frame to identify Pass B's resting floor
        verts_unshifted = verts.copy()
        verts_unshifted[:, 2] += z_shift
        try:
            T_inv = np.linalg.inv(T_align)
            verts_in_b = (verts_unshifted @ T_inv[:3, :3].T) + T_inv[:3, 3]
            z_rel_b = (verts_in_b[:, 2] - z_min_b_native) / max(h_b_native, 1e-6)
            near_base_b = z_rel_b < 0.10
        except np.linalg.LinAlgError:
            near_base_b = np.zeros(n_verts, dtype=bool)

        conf = np.where(near_base_a | near_base_b, conf * 0.65, conf)

    seam_conf = np.clip(conf, 0.0, 1.0).astype("<f4")

    conf_path = output_dir / SEAM_CONFIDENCE_FILENAME
    if conf_path.is_symlink() or output_dir.is_symlink():
        raise ValueError("Refusing to write stitch_seam_confidence.bin through a symlink.")
    tmp_path = output_dir / f".{SEAM_CONFIDENCE_FILENAME}.{os.getpid()}.tmp"
    if tmp_path.is_symlink():
        tmp_path.unlink()
    tmp_path.write_bytes(seam_conf.tobytes())
    os.replace(tmp_path, conf_path)

    return {
        "file": SEAM_CONFIDENCE_FILENAME,
        "dtype": "float32_le",
        "vertex_count": int(n_verts),
        "mean_confidence": round(float(np.mean(seam_conf)), 4),
        "min_confidence": round(float(np.min(seam_conf)), 4),
        "low_confidence_fraction": round(float(np.mean(seam_conf < 0.5)), 4),
    }


def _query_normal_compatible_reference(
    query_pts: np.ndarray,
    query_nrms: np.ndarray,
    ref_tree: cKDTree,
    ref_pts: np.ndarray,
    ref_nrms: np.ndarray,
    ref_vis: np.ndarray,
    *,
    max_same_face_dist_mm: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Match each query point to the closest normal-compatible reference point.

    Prevents thin-walled hollow shells from culling an outer wall against a
    closer opposite-facing inner wall (`dot(n_q, n_ref) <= -0.35`), while still
    allowing perpendicular resting-bulge sidewalls (`dot ≈ 0.0`) to be culled.
    """
    n_q = len(query_pts)
    if n_q == 0 or len(ref_pts) == 0:
        empty_f = np.empty(0, dtype=np.float64)
        empty_b = np.empty(0, dtype=bool)
        return empty_f, empty_b, empty_f, empty_b

    k = min(6, len(ref_pts))
    dists, idxs = ref_tree.query(query_pts, k=k, workers=-1)
    if k == 1:
        dists = dists.reshape(n_q, 1)
        idxs = idxs.reshape(n_q, 1)
    dots = np.sum(query_nrms[:, None, :] * ref_nrms[idxs], axis=2)

    same_face = (dots > 0.35) & (dists <= float(max_same_face_dist_mm))
    has_same = np.any(same_face, axis=1)
    best_same_col = np.argmax(same_face, axis=1)
    chosen_col = np.where(has_same, best_same_col, 0)
    rows = np.arange(n_q)

    chosen_idx = idxs[rows, chosen_col]
    d_sel = dists[rows, chosen_col]
    vis_sel = ref_vis[chosen_idx]
    protrusion_sel = np.sum((query_pts - ref_pts[chosen_idx]) * ref_nrms[chosen_idx], axis=1)
    allow_protrusion_cull = has_same | (dots[:, 0] > -0.35)
    return d_sel, vis_sel, protrusion_sel, allow_protrusion_cull


def _sample_visibility_trimmed_oriented_cloud(
    mesh_a: trimesh.Trimesh,
    mesh_b: trimesh.Trimesh,
    R: np.ndarray,
    t: np.ndarray,
    s: float,
    *,
    vis_median_mm: float,
    samples_per_pass: int = 85_000,
    max_total_points: int = 160_000,
    b_warp_fn: Callable[[np.ndarray], np.ndarray] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Sample a dense oriented point cloud (~120k–160k points) from Pass A and
    aligned Pass B while culling each pass's occluded turntable resting base
    (and any resting-zone bulge protruding past the opposite pass's clean surface)
    whenever the opposite pass cleanly observes that region.
    """
    pts_a, nrm_a = _deterministic_sample_surface_with_normals(mesh_a, samples_per_pass, seed=701)
    pts_b_raw, nrm_b_raw = _deterministic_sample_surface_with_normals(mesh_b, samples_per_pass, seed=802)

    z_min_a, z_max_a = float(mesh_a.bounds[0][2]), float(mesh_a.bounds[1][2])
    h_a = max(z_max_a - z_min_a, 1e-6)
    z_rel_a = (pts_a[:, 2] - z_min_a) / h_a
    nz_a = nrm_a[:, 2]

    z_min_b, z_max_b = float(mesh_b.bounds[0][2]), float(mesh_b.bounds[1][2])
    h_b = max(z_max_b - z_min_b, 1e-6)
    z_rel_b = (pts_b_raw[:, 2] - z_min_b) / h_b
    nz_b = nrm_b_raw[:, 2]

    # Transform Pass B points & outward unit normals into Pass A's frame
    pts_b = s * (pts_b_raw @ R.T) + t
    if b_warp_fn is not None:
        pts_b = b_warp_fn(pts_b)
    nrm_b = nrm_b_raw @ R.T

    up_b_in_a = R @ np.array([0.0, 0.0, 1.0], dtype=np.float64)
    different_resting_base = bool(up_b_in_a[2] < 0.70)

    keep_a = np.ones(len(pts_a), dtype=bool)
    keep_b = np.ones(len(pts_b), dtype=bool)

    if different_resting_base:
        vis_a_ref = (z_rel_a >= 0.10) & ~((z_rel_a < 0.20) & (nz_a < -0.55))
        vis_b_ref = (z_rel_b >= 0.10) & ~((z_rel_b < 0.20) & (nz_b < -0.55))

        stride_a = max(1, len(pts_a) // 16_000)
        stride_b = max(1, len(pts_b) // 16_000)
        sub_pts_a, sub_nrm_a, sub_vis_a = pts_a[::stride_a], nrm_a[::stride_a], vis_a_ref[::stride_a]
        sub_pts_b, sub_nrm_b, sub_vis_b = pts_b[::stride_b], nrm_b[::stride_b], vis_b_ref[::stride_b]
        tree_a_ref = cKDTree(sub_pts_a)
        tree_b_ref = cKDTree(sub_pts_b)

        sidewall_scale = max(0.15, float(vis_median_mm))
        bulge_dist_thresh = max(0.50, 1.8 * sidewall_scale)
        protrusion_thresh = max(0.25, 1.1 * sidewall_scale)
        max_same_face_dist_mm = max(6.0, 4.0 * bulge_dist_thresh)

        base_a = (z_rel_a < 0.08) | ((z_rel_a < 0.18) & (nz_a < -0.60))
        zone_a_idx = np.flatnonzero(z_rel_a < 0.30)
        if len(zone_a_idx) > 0:
            d_ab, b_clean, protrusion_a, allow_cull_a = _query_normal_compatible_reference(
                pts_a[zone_a_idx],
                nrm_a[zone_a_idx],
                tree_b_ref,
                sub_pts_b,
                sub_nrm_b,
                sub_vis_b,
                max_same_face_dist_mm=max_same_face_dist_mm,
            )
            cull_zone_a = b_clean & (
                base_a[zone_a_idx]
                | (
                    allow_cull_a
                    & ((d_ab > bulge_dist_thresh) | (protrusion_a > protrusion_thresh))
                )
            )
            keep_a[zone_a_idx[cull_zone_a]] = False

        base_b = (z_rel_b < 0.08) | ((z_rel_b < 0.18) & (nz_b < -0.60))
        zone_b_idx = np.flatnonzero(z_rel_b < 0.30)
        if len(zone_b_idx) > 0:
            d_ba, a_clean, protrusion_b, allow_cull_b = _query_normal_compatible_reference(
                pts_b[zone_b_idx],
                nrm_b[zone_b_idx],
                tree_a_ref,
                sub_pts_a,
                sub_nrm_a,
                sub_vis_a,
                max_same_face_dist_mm=max_same_face_dist_mm,
            )
            cull_zone_b = a_clean & (
                base_b[zone_b_idx]
                | (
                    allow_cull_b
                    & ((d_ba > bulge_dist_thresh) | (protrusion_b > protrusion_thresh))
                )
            )
            keep_b[zone_b_idx[cull_zone_b]] = False

        if float(np.mean(keep_a)) < 0.25:
            keep_a = ~base_a if float(np.mean(~base_a)) >= 0.25 else np.ones(len(pts_a), dtype=bool)
        if float(np.mean(keep_b)) < 0.25:
            keep_b = ~base_b if float(np.mean(~base_b)) >= 0.25 else np.ones(len(pts_b), dtype=bool)

    pts = np.vstack([pts_a[keep_a], pts_b[keep_b]])
    nrms = np.vstack([nrm_a[keep_a], nrm_b[keep_b]])
    n_len = np.linalg.norm(nrms, axis=1, keepdims=True)
    valid_n = n_len[:, 0] > 1e-8
    pts = pts[valid_n]
    nrms = nrms[valid_n] / n_len[valid_n]

    if len(pts) > max_total_points:
        rng = np.random.default_rng(909)
        sel = rng.choice(len(pts), size=max_total_points, replace=False)
        pts = pts[sel]
        nrms = nrms[sel]

    return np.ascontiguousarray(pts, dtype=np.float64), np.ascontiguousarray(nrms, dtype=np.float64)


def _screened_poisson_merge_isolated(
    pts: np.ndarray,
    nrms: np.ndarray,
    *,
    depth: int = 9,
    pointweight: float = 4.0,
    samplespernode: float = 1.5,
    timeout_s: float = 60.0,
) -> trimesh.Trimesh:
    """
    Reconstruct a watertight seamless surface via `pymeshlab` Screened Poisson
    strictly inside an isolated child subprocess (`threads=1` to avoid Apple
    Silicon OpenMP octree races, plus tiny deterministic coordinate jitter
    `~1e-5 * bbox_diag` to eliminate axis-aligned octree root degeneracies).

    If `pymeshlab`'s C++ `PoissonRecon` exits prematurely or fails, raises
    `RuntimeError` cleanly without ever risking the host FastAPI/pytest process.
    """
    extents = np.ptp(pts, axis=0)
    bbox_diag = max(float(np.linalg.norm(extents)), 1.0)
    rng = np.random.default_rng(1337)
    jitter_sigma = max(1e-5 * bbox_diag, 1e-4)
    pts_jittered = pts + rng.normal(0.0, jitter_sigma, size=pts.shape)

    with tempfile.TemporaryDirectory(prefix="orbitscan_poisson_") as td:
        td_path = Path(td)
        in_npz = td_path / "cloud.npz"
        out_npz = td_path / "poisson_out.npz"
        done_flag = td_path / "done.ok"
        np.savez(str(in_npz), pts=pts_jittered, nrms=nrms)

        proc = process_launcher.run_cmd(
            [
                sys.executable,
                "-c",
                _POISSON_SUBPROCESS_SCRIPT,
                str(in_npz),
                str(out_npz),
                str(done_flag),
                str(int(depth)),
                str(float(pointweight)),
                str(float(samplespernode)),
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            start_new_session=True,
        )
        if proc.returncode != 0 or not done_flag.is_file() or not out_npz.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()[-240:]
            raise RuntimeError(
                f"Isolated Screened Poisson subprocess did not complete cleanly "
                f"(rc={proc.returncode}, done={done_flag.is_file()}): {detail}"
            )

        out_data = np.load(str(out_npz))
        verts = np.asarray(out_data["verts"], dtype=np.float64)
        faces = np.asarray(out_data["faces"], dtype=np.int64)

    if len(verts) == 0 or len(faces) == 0:
        raise RuntimeError("Screened Poisson returned an empty mesh.")

    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    if mesh.is_watertight:
        if float(mesh.volume) < 0.0:
            mesh.invert()
    else:
        try:
            trimesh.repair.fill_holes(mesh)
            trimesh.repair.fix_normals(mesh)
        except Exception:
            pass
    return mesh


def _visibility_sdf_marching_cubes_fallback(
    pts: np.ndarray,
    nrms: np.ndarray,
    *,
    max_axis_voxels: int = 96,
) -> trimesh.Trimesh:
    """
    Crash-proof pure-Python/SciPy/skimage Implicit Moving Least Squares (IMLS)
    Signed Distance Field + Marching Cubes reconstruction on the visibility-
    trimmed oriented cloud, used only if the isolated Poisson subprocess fails.
    """
    from skimage.measure import marching_cubes

    stride = max(1, len(pts) // 45_000)
    sub_pts = pts[::stride]
    sub_nrms = nrms[::stride]
    tree = cKDTree(sub_pts)

    p_min = sub_pts.min(axis=0)
    p_max = sub_pts.max(axis=0)
    span = np.maximum(p_max - p_min, 1e-3)
    voxel = float(np.max(span)) / float(max(max_axis_voxels - 8, 32))
    pad = 4.0 * voxel
    origin = p_min - pad
    dims = np.ceil((span + 2.0 * pad) / voxel).astype(int) + 1
    dims = np.clip(dims, 16, max_axis_voxels + 12)

    xs = origin[0] + np.arange(dims[0], dtype=np.float64) * voxel
    ys = origin[1] + np.arange(dims[1], dtype=np.float64) * voxel
    zs = origin[2] + np.arange(dims[2], dtype=np.float64) * voxel
    gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
    grid_pts = np.stack([gx.ravel(), gy.ravel(), gz.ravel()], axis=1)

    dists, idxs = tree.query(grid_pts, k=6, workers=-1)
    nbr_pts = sub_pts[idxs]
    nbr_nrms = sub_nrms[idxs]
    h = max(1.5 * voxel, 1e-3)
    weights = np.exp(-((dists / h) ** 2)) + 1e-8
    signed_proj = np.sum((grid_pts[:, None, :] - nbr_pts) * nbr_nrms, axis=2)
    sdf = (np.sum(weights * signed_proj, axis=1) / np.sum(weights, axis=1)).reshape(dims)

    verts, faces, _, _ = marching_cubes(sdf, level=0.0, spacing=(voxel, voxel, voxel))
    verts = verts + origin[None, :]
    mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=True)
    if mesh.is_watertight and float(mesh.volume) < 0.0:
        mesh.invert()
    return mesh


def _remove_stray_components(mesh: trimesh.Trimesh) -> tuple[trimesh.Trimesh, int, int]:
    """
    Split connected components and drop stray micro-shells (< 1% of largest
    component volume or < 50 faces), always retaining the primary component.
    Returns `(cleaned_mesh, stray_components_removed, connected_components)`.
    """
    comps = mesh.split(only_watertight=False)
    if len(comps) <= 1:
        out = mesh.copy()
        if out.is_watertight and float(out.volume) < 0.0:
            out.invert()
        return out, 0, len(comps)

    any_watertight = any(c.is_watertight and abs(float(c.volume)) > 1e-6 for c in comps)
    if any_watertight:
        metrics = [
            abs(float(c.volume)) if (c.is_watertight and abs(float(c.volume)) > 1e-6) else 0.0
            for c in comps
        ]
    else:
        metrics = [float(c.area) for c in comps]

    largest_idx = int(np.argmax(metrics))
    max_metric = float(metrics[largest_idx])

    kept: list[trimesh.Trimesh] = []
    for idx, comp in enumerate(comps):
        if idx == largest_idx:
            kept.append(comp)
            continue
        if len(comp.faces) < 50 or metrics[idx] < 0.01 * max_metric:
            continue
        kept.append(comp)

    removed = len(comps) - len(kept)
    cleaned = kept[0].copy() if len(kept) == 1 else trimesh.util.concatenate(kept)
    if cleaned.is_watertight and float(cleaned.volume) < 0.0:
        cleaned.invert()
    return cleaned, int(removed), int(len(kept))


def _estimate_point_cloud_normals(pts: np.ndarray, *, k: int = 16, workers: int = 2) -> np.ndarray:
    """Estimate outward-oriented unit normals for an unoriented 3D point cloud via k-NN PCA."""
    pts = np.asarray(pts, dtype=np.float64).reshape(-1, 3)
    n_pts = len(pts)
    if n_pts < 4:
        return np.tile(np.array([0.0, 0.0, 1.0], dtype=np.float64), (n_pts, 1))

    kk = min(max(4, int(k)), n_pts)
    tree = cKDTree(pts)
    _, nn_idx = tree.query(pts, k=kk, workers=workers)
    neighbors = pts[nn_idx]  # (N, K, 3)
    centered = neighbors - neighbors.mean(axis=1, keepdims=True)
    cov = np.einsum("nki,nkj->nij", centered, centered) / float(kk)
    _, eigvecs = np.linalg.eigh(cov)
    normals = eigvecs[:, :, 0]  # smallest-eigenvalue eigenvector = local tangent plane normal

    centroid = pts.mean(axis=0)
    radial = pts - centroid
    flip = np.sum(normals * radial, axis=1) < 0.0
    normals[flip] *= -1.0
    norms = np.linalg.norm(normals, axis=1, keepdims=True)
    normals /= np.maximum(norms, 1e-12)
    return normals


def _extract_flip_icp_cloud(
    mesh_or_pts: Any,
    sample_points: int,
    *,
    seed: int,
    workers: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Normalize a Trimesh, mesh path, `(N, 3)` ndarray, or `(pts, normals)` pair for flip SE(3) ICP."""
    if isinstance(mesh_or_pts, (str, Path)):
        p = Path(mesh_or_pts)
        if p.is_symlink():
            raise ValueError(f"Refusing symlink for dual-pass mesh input: {p.name}")
        loaded = trimesh.load(str(p), force="mesh")
        if not isinstance(loaded, trimesh.Trimesh) or len(loaded.faces) == 0:
            raise ValueError(f"Invalid empty mesh at {p}")
        mesh_or_pts = loaded

    if isinstance(mesh_or_pts, trimesh.Trimesh):
        if len(mesh_or_pts.faces) == 0:
            raise ValueError("Input mesh has zero faces")
        m = _ensure_outward_normals(mesh_or_pts)
        pts, nrms, full_pts = _sample_visibility_aware_icp_points(m, sample_points, seed=seed)
        bbox_diag = max(float(np.linalg.norm(m.extents)), 1.0)
        return pts, nrms, full_pts, bbox_diag

    if isinstance(mesh_or_pts, tuple) and len(mesh_or_pts) == 2:
        raw_pts = np.asarray(mesh_or_pts[0], dtype=np.float64).reshape(-1, 3)
        raw_nrm = np.asarray(mesh_or_pts[1], dtype=np.float64).reshape(-1, 3)
        if len(raw_pts) < 16 or len(raw_pts) != len(raw_nrm):
            raise ValueError("Point/normal tuple must contain >= 16 matching 3D entries")
        if len(raw_pts) > sample_points:
            rng = np.random.default_rng(seed)
            sel = rng.choice(len(raw_pts), size=sample_points, replace=False)
            pts, nrms = raw_pts[sel], raw_nrm[sel]
        else:
            pts, nrms = raw_pts.copy(), raw_nrm.copy()
        nrms /= np.maximum(np.linalg.norm(nrms, axis=1, keepdims=True), 1e-12)
        ext = raw_pts.max(axis=0) - raw_pts.min(axis=0)
        return pts, nrms, raw_pts, max(float(np.linalg.norm(ext)), 1.0)

    raw_pts = np.asarray(mesh_or_pts, dtype=np.float64).reshape(-1, 3)
    if len(raw_pts) < 16 or not np.all(np.isfinite(raw_pts)):
        raise ValueError("Point cloud input must contain >= 16 finite 3D points")
    if len(raw_pts) > sample_points:
        rng = np.random.default_rng(seed)
        sel = rng.choice(len(raw_pts), size=sample_points, replace=False)
        pts = raw_pts[sel]
    else:
        pts = raw_pts.copy()
    nrms = _estimate_point_cloud_normals(pts, k=16, workers=workers)
    ext = raw_pts.max(axis=0) - raw_pts.min(axis=0)
    return pts, nrms, raw_pts, max(float(np.linalg.norm(ext)), 1.0)


def solve_dual_pass_flip_transform(
    pass_a_mesh_or_pts: Any,
    pass_b_mesh_or_pts: Any,
    *,
    init_flip: bool = True,
    sample_points: int = 2500,
    max_icp_iterations: int = 45,
    trim_ratio: float = 0.72,
) -> dict[str, Any]:
    """Solve a proper rigid `SE(3)` 4x4 transform `T_b_to_a` mapping Pass B into Pass A's mm world frame.

    Designed for single-volume HyperMesh dual-pass fusion (transforming Pass B camera poses
    directly into Pass A's millimeter TSDF volume without post-hoc mesh stitching seams).
    Strictly preserves `scale == 1.0` and `det(R) == +1`, capping worker threads <= 4.
    """
    kdtree_workers = min(4, max(1, (os.cpu_count() or 2) // 2))

    pts_a, nrm_a, full_pts_a, bbox_diag_a = _extract_flip_icp_cloud(
        pass_a_mesh_or_pts, sample_points, seed=101, workers=kdtree_workers
    )
    pts_b, nrm_b, full_pts_b, _ = _extract_flip_icp_cloud(
        pass_b_mesh_or_pts, sample_points, seed=202, workers=kdtree_workers
    )

    n_coarse_a = min(1000, len(pts_a))
    n_coarse_b = min(1000, len(pts_b))
    pts_a_coarse, nrm_a_coarse = pts_a[:n_coarse_a], nrm_a[:n_coarse_a]
    pts_b_coarse, nrm_b_coarse = pts_b[:n_coarse_b], nrm_b[:n_coarse_b]

    tree_a_coarse = cKDTree(pts_a_coarse)
    tree_b_coarse = cKDTree(pts_b_coarse)
    tree_a_full = cKDTree(pts_a)
    tree_b_full = cKDTree(pts_b)

    full_center_a = full_pts_a.mean(axis=0)
    full_center_b = full_pts_b.mean(axis=0)

    raw_candidates = _build_global_candidates(full_pts_a, full_pts_b, flip_pass_b=init_flip)
    rot_list = [R0 for _, _, R0 in raw_candidates]
    t_list = [full_center_a - (R0 @ full_center_b) for R0 in rot_list]

    stacked_b = np.vstack([(pts_b_coarse @ R0.T) + t0 for R0, t0 in zip(rot_list, t_list, strict=True)])
    all_d_ba, all_i_ba = tree_a_coarse.query(stacked_b, workers=kdtree_workers)
    d_ba_grid = all_d_ba.reshape(len(rot_list), n_coarse_b)
    i_ba_grid = all_i_ba.reshape(len(rot_list), n_coarse_b)

    stacked_a_in_b = np.vstack([(pts_a_coarse - t0) @ R0 for R0, t0 in zip(rot_list, t_list, strict=True)])
    all_d_ab, all_i_ab = tree_b_coarse.query(stacked_a_in_b, workers=kdtree_workers)
    d_ab_grid = all_d_ab.reshape(len(rot_list), n_coarse_a)
    i_ab_grid = all_i_ab.reshape(len(rot_list), n_coarse_a)

    penalty = max(5.0, 0.20 * bbox_diag_a)
    coarse_trim = min(trim_ratio, 0.58)
    k_b = max(16, int(n_coarse_b * coarse_trim))
    k_b_idx = min(k_b, n_coarse_b - 1)
    k_a = max(16, int(n_coarse_a * coarse_trim))
    k_a_idx = min(k_a, n_coarse_a - 1)

    scored_candidates: list[tuple[float, float, str, np.ndarray, np.ndarray, float]] = []
    for idx_c, (mode_name, yaw_deg, R0) in enumerate(raw_candidates):
        t0 = t_list[idx_c]
        n_b_rot = nrm_b_coarse @ R0.T
        dot_ba = np.sum(n_b_rot * nrm_a_coarse[i_ba_grid[idx_c]], axis=1)
        ok_ba = dot_ba > NORMAL_COMPAT_COS
        eff_ba = np.where(ok_ba, d_ba_grid[idx_c], d_ba_grid[idx_c] + penalty)
        part_ba = np.partition(eff_ba, k_b_idx)[:k_b]
        rms_ba = float(np.sqrt(np.mean(part_ba * part_ba)))

        n_a_in_b = nrm_a_coarse @ R0
        dot_ab = np.sum(n_a_in_b * nrm_b_coarse[i_ab_grid[idx_c]], axis=1)
        ok_ab = dot_ab > NORMAL_COMPAT_COS
        eff_ab = np.where(ok_ab, d_ab_grid[idx_c], d_ab_grid[idx_c] + penalty)
        part_ab = np.partition(eff_ab, k_a_idx)[:k_a]
        rms_ab = float(np.sqrt(np.mean(part_ab * part_ab)))

        agree_frac = 0.5 * (float(np.mean(ok_ba)) + float(np.mean(ok_ab)))
        score = 0.5 * (rms_ba + rms_ab) * (1.0 + 0.35 * (1.0 - agree_frac))
        scored_candidates.append((score, yaw_deg, mode_name, R0, t0, 1.0))

    scored_candidates.sort(key=lambda item: item[0])
    top_candidates = _select_diverse_candidates(
        scored_candidates,
        limit=6,
        min_angle_deg=18.0,
        ensure_mode="flip_x180" if init_flip else None,
    )

    trim_fine = min(trim_ratio, 0.65)
    best_res: dict[str, Any] | None = None
    for _, yaw_deg, mode_name, R0, t0, _ in top_candidates:
        R_p2p, t_p2p, _, _, _ = _trimmed_icp(
            pts_b,
            nrm_b,
            tree_a_full,
            pts_a,
            nrm_a,
            R0,
            t0,
            init_scale=1.0,
            allow_scale=False,
            max_iterations=max_icp_iterations,
            trim_ratio=trim_ratio,
        )
        R_ref, t_ref, _, _, _ = _trimmed_point_to_plane_icp(
            pts_b,
            nrm_b,
            tree_a_full,
            pts_a,
            nrm_a,
            R_p2p,
            t_p2p,
            init_scale=1.0,
            allow_scale=False,
            max_iterations=25,
            trim_ratio_start=trim_ratio,
            trim_ratio_end=trim_fine,
        )
        # Re-project R_ref onto exact SO(3) (det == +1)
        U, _, Vt = np.linalg.svd(R_ref)
        R_clean = U @ Vt
        if float(np.linalg.det(R_clean)) < 0.0:
            U[:, -1] *= -1.0
            R_clean = U @ Vt

        metrics = _evaluate_bidirectional_visible_fit(
            pts_a,
            nrm_a,
            tree_a_full,
            pts_b,
            nrm_b,
            tree_b_full,
            R_clean,
            t_ref,
            1.0,
            bbox_diag_a=bbox_diag_a,
            trim_ratio=trim_fine,
        )
        cand = {
            "R": R_clean,
            "t": t_ref,
            "mode": mode_name,
            "yaw_deg": float(yaw_deg),
            **metrics,
        }
        if best_res is None or float(cand["selection_score"]) < float(best_res["selection_score"]):
            best_res = cand

    assert best_res is not None
    R_best = best_res["R"]
    t_best = best_res["t"]
    T_b_to_a = np.eye(4, dtype=np.float64)
    T_b_to_a[:3, :3] = R_best
    T_b_to_a[:3, 3] = t_best

    # Compute bidirectional inlier ratio & P90 distance of each pass's visible surface
    # against the partner's full surface (using point-to-plane error within a Euclidean gate
    # so random point-sampling spacing does not artificially depress inlier_ratio).
    pts_b_aligned = (pts_b @ R_best.T) + t_best
    pts_a_in_b = (pts_a - t_best) @ R_best
    tree_full_a = cKDTree(full_pts_a)
    tree_full_b = cKDTree(full_pts_b)
    d_ba, i_ba = tree_full_a.query(pts_b_aligned, workers=kdtree_workers)
    d_ab, i_ab = tree_full_b.query(pts_a_in_b, workers=kdtree_workers)

    # Point-to-plane residual along the source surface normal (eliminates sampling-grid floor)
    nrm_b_aligned = nrm_b @ R_best.T
    p2pl_ba = np.abs(np.sum((pts_b_aligned - full_pts_a[i_ba]) * nrm_b_aligned, axis=1))
    nrm_a_in_b = nrm_a @ R_best
    p2pl_ab = np.abs(np.sum((pts_a_in_b - full_pts_b[i_ab]) * nrm_a_in_b, axis=1))

    euclid_gate_mm = max(3.5, 0.05 * bbox_diag_a)
    plane_thresh_mm = max(1.0, 0.015 * bbox_diag_a)
    inl_ba = (d_ba <= euclid_gate_mm) & (p2pl_ba <= plane_thresh_mm)
    inl_ab = (d_ab <= euclid_gate_mm) & (p2pl_ab <= plane_thresh_mm)
    inlier_ratio = 0.5 * (float(np.mean(inl_ba)) + float(np.mean(inl_ab)))
    p90_mm = float(np.percentile(np.concatenate([p2pl_ba, p2pl_ab]), 90))

    return {
        "T_b_to_a": [[round(float(x), 8) for x in row] for row in T_b_to_a.tolist()],
        "R_b_to_a": [[round(float(x), 8) for x in row] for row in R_best.tolist()],
        "t_b_to_a_mm": [round(float(x), 5) for x in t_best.tolist()],
        "det_R": round(float(np.linalg.det(R_best)), 8),
        "rms_mm": round(float(best_res["rms_mm"]), 5),
        "p90_mm": round(p90_mm, 5),
        "inlier_ratio": round(inlier_ratio, 4),
        "normal_agreement": round(float(best_res.get("agree_frac", 0.0)), 4),
        "mode": str(best_res["mode"]),
    }


def stitch_dual_pass_meshes(
    pass_a_path: str | Path,
    pass_b_path: str | Path,
    output_stl_path: str | Path,
    *,
    flip_pass_b: bool = True,
    sample_points: int = 2500,
    max_icp_iterations: int = 45,
    trim_ratio: float = 0.72,
    prefer_manifold_union: bool = True,
    allow_scale: bool = False,
    merge_mode: str = "auto",  # "auto" | "poisson" | "union"
    enable_nonrigid_refinement: bool = False,
    max_nonrigid_disp_mm: float | None = None,
) -> dict[str, Any]:
    """
    Align Pass B (typically scanned upside-down or side-flipped) onto Pass A
    and export a unified full-360° millimeter STL ready for 3D printing.
    """
    if merge_mode not in VALID_MERGE_MODES:
        raise ValueError(
            f"Unsupported merge_mode '{merge_mode}'. Must be one of {VALID_MERGE_MODES}."
        )

    pass_a_path = Path(pass_a_path)
    pass_b_path = Path(pass_b_path)
    output_stl_path = Path(output_stl_path)
    output_stl_path.parent.mkdir(parents=True, exist_ok=True)

    mesh_a_raw = trimesh.load(str(pass_a_path), force="mesh")
    mesh_b_raw = trimesh.load(str(pass_b_path), force="mesh")
    if (
        not isinstance(mesh_a_raw, trimesh.Trimesh)
        or not isinstance(mesh_b_raw, trimesh.Trimesh)
        or len(mesh_a_raw.faces) == 0
        or len(mesh_b_raw.faces) == 0
    ):
        raise ValueError("Both Pass A and Pass B must be valid non-empty triangle meshes.")

    mesh_a = _ensure_outward_normals(mesh_a_raw)
    mesh_b = _ensure_outward_normals(mesh_b_raw)

    # 1. Visibility-aware ICP sampling (exclude occluded turntable resting base)
    pts_a, nrm_a, full_pts_a = _sample_visibility_aware_icp_points(mesh_a, sample_points, seed=101)
    pts_b, nrm_b, full_pts_b = _sample_visibility_aware_icp_points(mesh_b, sample_points, seed=202)

    n_coarse_a = min(1000, len(pts_a))
    n_coarse_b = min(1000, len(pts_b))
    pts_a_coarse, nrm_a_coarse = pts_a[:n_coarse_a], nrm_a[:n_coarse_a]
    pts_b_coarse, nrm_b_coarse = pts_b[:n_coarse_b], nrm_b[:n_coarse_b]

    tree_a_coarse = cKDTree(pts_a_coarse)
    tree_b_coarse = cKDTree(pts_b_coarse)
    tree_a_full = cKDTree(pts_a)
    tree_b_full = cKDTree(pts_b)

    # Anchor coarse translations with full-mesh centroids (unbiased by Z-band visibility cuts)
    full_center_a = full_pts_a.mean(axis=0)
    full_center_b = full_pts_b.mean(axis=0)
    bbox_diag_a = max(float(np.linalg.norm(mesh_a.extents)), 1.0)

    if allow_scale:
        med_rad_a = float(np.median(np.linalg.norm(full_pts_a - full_center_a, axis=1)))
        med_rad_b = float(np.median(np.linalg.norm(full_pts_b - full_center_b, axis=1)))
        init_scale = float(np.clip(med_rad_a / max(med_rad_b, 1e-6), SCALE_BOUNDS[0], SCALE_BOUNDS[1]))
    else:
        init_scale = 1.0

    # 2. Expanded SO(3) + 24-frame PCA global candidate search
    raw_candidates = _build_global_candidates(full_pts_a, full_pts_b, flip_pass_b=flip_pass_b)
    rot_list = [R0 for _, _, R0 in raw_candidates]
    t_list = [full_center_a - init_scale * (R0 @ full_center_b) for R0 in rot_list]

    stacked_b = np.vstack(
        [(init_scale * (pts_b_coarse @ R0.T)) + t0 for R0, t0 in zip(rot_list, t_list, strict=True)]
    )
    all_d_ba, all_i_ba = tree_a_coarse.query(stacked_b, workers=-1)
    d_ba_grid = all_d_ba.reshape(len(rot_list), n_coarse_b)
    i_ba_grid = all_i_ba.reshape(len(rot_list), n_coarse_b)

    stacked_a_in_b = np.vstack(
        [((pts_a_coarse - t0) / init_scale) @ R0 for R0, t0 in zip(rot_list, t_list, strict=True)]
    )
    all_d_ab, all_i_ab = tree_b_coarse.query(stacked_a_in_b, workers=-1)
    d_ab_grid = (all_d_ab * init_scale).reshape(len(rot_list), n_coarse_a)
    i_ab_grid = all_i_ab.reshape(len(rot_list), n_coarse_a)

    penalty = max(5.0, 0.20 * bbox_diag_a)
    coarse_trim = min(trim_ratio, 0.58)
    k_b = max(16, int(n_coarse_b * coarse_trim))
    k_b_idx = min(k_b, n_coarse_b - 1)
    k_a = max(16, int(n_coarse_a * coarse_trim))
    k_a_idx = min(k_a, n_coarse_a - 1)

    scored_candidates: list[tuple[float, float, str, np.ndarray, np.ndarray, float]] = []
    for idx_c, (mode_name, yaw_deg, R0) in enumerate(raw_candidates):
        t0 = t_list[idx_c]

        n_b_rot = nrm_b_coarse @ R0.T
        dot_ba = np.sum(n_b_rot * nrm_a_coarse[i_ba_grid[idx_c]], axis=1)
        ok_ba = dot_ba > NORMAL_COMPAT_COS
        eff_ba = np.where(ok_ba, d_ba_grid[idx_c], d_ba_grid[idx_c] + penalty)
        part_ba = np.partition(eff_ba, k_b_idx)[:k_b]
        rms_ba = float(np.sqrt(np.mean(part_ba * part_ba)))

        n_a_in_b = nrm_a_coarse @ R0
        dot_ab = np.sum(n_a_in_b * nrm_b_coarse[i_ab_grid[idx_c]], axis=1)
        ok_ab = dot_ab > NORMAL_COMPAT_COS
        eff_ab = np.where(ok_ab, d_ab_grid[idx_c], d_ab_grid[idx_c] + penalty)
        part_ab = np.partition(eff_ab, k_a_idx)[:k_a]
        rms_ab = float(np.sqrt(np.mean(part_ab * part_ab)))

        agree_frac = 0.5 * (float(np.mean(ok_ba)) + float(np.mean(ok_ab)))
        score = 0.5 * (rms_ba + rms_ab) * (1.0 + 0.35 * (1.0 - agree_frac))
        scored_candidates.append((score, yaw_deg, mode_name, R0, t0, init_scale))

    scored_candidates.sort(key=lambda item: item[0])
    top_candidates = _select_diverse_candidates(
        scored_candidates,
        limit=6,
        min_angle_deg=18.0,
        ensure_mode="flip_x180" if flip_pass_b else None,
    )

    # 3. Coarse-to-fine normal-compatible Trimmed P2P -> Trimmed P2Plane ICP
    trim_fine = min(trim_ratio, 0.65)
    refined_results: list[dict[str, Any]] = []
    for _, yaw_deg, mode_name, R0, t0, s0 in top_candidates:
        R_p2p, t_p2p, s_p2p, _, _ = _trimmed_icp(
            pts_b,
            nrm_b,
            tree_a_full,
            pts_a,
            nrm_a,
            R0,
            t0,
            init_scale=s0,
            allow_scale=allow_scale,
            max_iterations=max_icp_iterations,
            trim_ratio=trim_ratio,
        )
        R_ref, t_ref, s_ref, _, _ = _trimmed_point_to_plane_icp(
            pts_b,
            nrm_b,
            tree_a_full,
            pts_a,
            nrm_a,
            R_p2p,
            t_p2p,
            init_scale=s_p2p,
            allow_scale=allow_scale,
            max_iterations=25,
            trim_ratio_start=trim_ratio,
            trim_ratio_end=trim_fine,
        )
        eval_metrics = _evaluate_bidirectional_visible_fit(
            pts_a,
            nrm_a,
            tree_a_full,
            pts_b,
            nrm_b,
            tree_b_full,
            R_ref,
            t_ref,
            s_ref,
            trim_ratio=trim_fine,
            bbox_diag_a=bbox_diag_a,
        )
        refined_results.append(
            {
                "R": R_ref,
                "t": t_ref,
                "s": s_ref,
                "yaw_deg": yaw_deg,
                "mode": mode_name,
                "up_z": float(R_ref[2, 2]),
                **eval_metrics,
            }
        )

    assert refined_results
    if flip_pass_b:
        flipped_res = [r for r in refined_results if r["up_z"] < 0.70]
        unflipped_res = [r for r in refined_results if r["up_z"] >= 0.70]
        if flipped_res:
            best_flipped = min(flipped_res, key=lambda r: r["selection_score"])
            best_result = best_flipped
            if unflipped_res:
                best_unflipped = min(unflipped_res, key=lambda r: r["selection_score"])
                # Only override an explicit flip request with unflipped if the flipped fit clearly failed
                if (
                    (best_flipped["rms_mm"] > 1.5 or best_flipped["inlier_frac"] < 0.45)
                    and best_unflipped["selection_score"] < 0.45 * best_flipped["selection_score"]
                ):
                    best_result = best_unflipped
        else:
            best_result = min(refined_results, key=lambda r: r["selection_score"])
    else:
        best_result = min(refined_results, key=lambda r: r["selection_score"])
    R_best: np.ndarray = best_result["R"]
    t_best: np.ndarray = best_result["t"]
    s_best: float = float(best_result["s"])

    T_align = np.eye(4, dtype=np.float64)
    T_align[:3, :3] = s_best * R_best
    T_align[:3, 3] = t_best

    mesh_b_aligned = mesh_b.copy()
    mesh_b_aligned.apply_transform(T_align)

    # Optional bounded TPS/RBF residual refinement for low-frequency photogrammetric bend/drift
    b_warp_fn: Callable[[np.ndarray], np.ndarray] | None = None
    nonrigid_info: dict[str, Any] = {
        "applied": False,
        "cap_mm": None,
        "before_rms_mm": None,
        "after_rms_mm": None,
        "max_disp_mm": 0.0,
        "knots_used": 0,
    }
    if enable_nonrigid_refinement:
        pts_b_vis_al = s_best * (pts_b @ R_best.T) + t_best
        nrm_b_vis_al = nrm_b @ R_best.T
        mesh_b_aligned, b_warp_fn, nonrigid_info = _apply_bounded_tps_refinement(
            mesh_a,
            mesh_b_aligned,
            pts_a,
            nrm_a,
            pts_b_vis_al,
            nrm_b_vis_al,
            bbox_diag_a=bbox_diag_a,
            max_disp_mm=max_nonrigid_disp_mm,
        )

    # Full-mesh bidirectional surface deviation (sees opposite resting-bottom blobs)
    median_error_mm, p90_error_mm = _compute_full_mesh_bidirectional_errors(mesh_a, mesh_b_aligned)

    rms_val = round(float(best_result["rms_mm"]), 4)
    inlier_val = round(float(best_result["inlier_frac"]), 3)
    median_err_val = round(float(median_error_mm), 4)
    p90_err_val = round(float(p90_error_mm), 4)

    # 4. Adaptive visibility-trimmed seamless merge
    both_watertight = bool(mesh_a.is_watertight and mesh_b_aligned.is_watertight)
    use_union_first = (
        merge_mode == "union"
        or (
            merge_mode == "auto"
            and prefer_manifold_union
            and both_watertight
            and p90_error_mm < 0.6
            and float(best_result["rms_mm"]) < 0.30
        )
    )

    merge_method = "concat_repaired"
    merged_mesh: trimesh.Trimesh | None = None
    extra_warnings: list[str] = []

    if use_union_first:
        mf_a = _trimesh_to_manifold(mesh_a)
        mf_b = _trimesh_to_manifold(mesh_b_aligned)
        if mf_a is not None and mf_b is not None:
            try:
                mf_union = mf_a + mf_b
                if mf_union.status() == m3d.Error.NoError and mf_union.volume() > 1e-3:
                    merged_mesh = _manifold_to_trimesh(mf_union)
                    merge_method = "manifold3d_boolean_union"
            except Exception:
                merged_mesh = None
    else:
        sidewall_err_mm = min(
            float(best_result["vis_median_mm"]),
            max(float(best_result["rms_mm"]), float(median_error_mm)),
        )
        pts_cloud, nrms_cloud = _sample_visibility_trimmed_oriented_cloud(
            mesh_a,
            mesh_b,
            R_best,
            t_best,
            s_best,
            vis_median_mm=sidewall_err_mm,
            b_warp_fn=b_warp_fn,
        )
        try:
            merged_mesh = _screened_poisson_merge_isolated(
                pts_cloud,
                nrms_cloud,
                depth=9,
                pointweight=4.0,
                samplespernode=1.5,
            )
            merge_method = "screened_poisson_blend"
        except Exception as exc:
            extra_warnings.append(
                f"Screened Poisson subprocess fell back due to reconstruction error: {exc}"
            )
            try:
                merged_mesh = _visibility_sdf_marching_cubes_fallback(pts_cloud, nrms_cloud)
                merge_method = "screened_poisson_blend"
            except Exception:
                merged_mesh = None
                if prefer_manifold_union:
                    mf_a = _trimesh_to_manifold(mesh_a)
                    mf_b = _trimesh_to_manifold(mesh_b_aligned)
                    if mf_a is not None and mf_b is not None:
                        try:
                            mf_union = mf_a + mf_b
                            if mf_union.status() == m3d.Error.NoError and mf_union.volume() > 1e-3:
                                merged_mesh = _manifold_to_trimesh(mf_union)
                                merge_method = "manifold3d_boolean_union"
                        except Exception:
                            merged_mesh = None

    if merged_mesh is None:
        merged_mesh = trimesh.util.concatenate([mesh_a, mesh_b_aligned])
        try:
            merged_mesh.merge_vertices()
            trimesh.repair.fix_normals(merged_mesh)
            if not merged_mesh.is_watertight:
                trimesh.repair.fill_holes(merged_mesh)
        except Exception:
            pass
        merge_method = "concat_repaired"

    # 5. Stray-shell cleanup across ALL merge modes & re-seat cleanly at Z = 0
    merged_mesh, stray_removed, conn_components = _remove_stray_components(merged_mesh)
    z_min = float(merged_mesh.bounds[0][2])
    merged_mesh.apply_translation([0.0, 0.0, -z_min])

    merged_mesh.export(str(output_stl_path))
    reloaded = trimesh.load(str(output_stl_path), force="mesh")
    extents = reloaded.extents.tolist()

    # 6. Emit lightweight per-vertex seam_confidence mask (`stitch_seam_confidence.bin`)
    mesh_a_shifted = mesh_a.copy()
    mesh_a_shifted.apply_translation([0.0, 0.0, -z_min])
    mesh_b_shifted = mesh_b_aligned.copy()
    mesh_b_shifted.apply_translation([0.0, 0.0, -z_min])
    z_min_b_nat = float(mesh_b.bounds[0][2])
    h_b_nat = max(float(mesh_b.bounds[1][2]) - z_min_b_nat, 1e-6)
    seam_confidence_meta = _compute_and_write_seam_confidence(
        reloaded,
        mesh_a_shifted,
        mesh_b_shifted,
        output_dir=output_stl_path.parent,
        bbox_diag_a=bbox_diag_a,
        merge_method=merge_method,
        T_align=T_align,
        z_shift=z_min,
        z_min_b_native=z_min_b_nat,
        h_b_native=h_b_nat,
    )

    warnings: list[str] = list(extra_warnings)
    if rms_val > 2.0 or inlier_val < 0.40 or median_err_val > 3.5:
        fit_quality = "poor"
        warnings.append(
            f"Poor dual-pass alignment (ICP RMS {rms_val:.2f} mm, median {median_err_val:.2f} mm, "
            f"overlap inliers {inlier_val * 100:.0f}%) — meshes may be unrelated, wrongly scaled, "
            "or misaligned. Inspect before printing."
        )
    elif rms_val > 0.75 or inlier_val < 0.60 or median_err_val > 1.5:
        fit_quality = "warn"
        warnings.append(
            f"Moderate alignment residual (ICP RMS {rms_val:.2f} mm, median {median_err_val:.2f} mm, "
            f"overlap inliers {inlier_val * 100:.0f}%)."
        )
    else:
        fit_quality = "good"

    return {
        "output_stl": str(output_stl_path),
        "merge_method": merge_method,
        "merge_mode": merge_mode,
        "flip_pass_b": bool(flip_pass_b),
        "best_init_yaw_deg": round(float(best_result["yaw_deg"]), 1),
        "best_init_mode": str(best_result["mode"]),
        "scale_factor": round(s_best, 5),
        "icp_rms_mm": rms_val,
        "median_error_mm": median_err_val,
        "p90_error_mm": p90_err_val,
        "inlier_fraction": inlier_val,
        "fit_quality": fit_quality,
        "fit_warning": bool(warnings),
        "warnings": warnings,
        "transform_4x4": [[round(float(v), 6) for v in row] for row in T_align],
        "is_watertight": bool(reloaded.is_watertight),
        "triangle_count": int(len(reloaded.faces)),
        "vertex_count": int(len(reloaded.vertices)),
        "stray_components_removed": int(stray_removed),
        "connected_components": int(conn_components),
        "nonrigid_refinement": nonrigid_info,
        "seam_confidence_meta": seam_confidence_meta,
        "dimensions_mm": {
            "x": round(float(extents[0]), 2),
            "y": round(float(extents[1]), 2),
            "z": round(float(extents[2]), 2),
        },
        "volume_mm3": round(float(abs(reloaded.volume)), 2) if reloaded.is_watertight else None,
    }
