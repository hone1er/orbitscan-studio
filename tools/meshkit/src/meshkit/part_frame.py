# SPDX-License-Identifier: AGPL-3.0-or-later
"""Arbitrary-orientation extremal plane artifact detection/removal and canonical part-frame discovery."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping, Sequence

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.spatial import cKDTree
import trimesh

try:
    import igl
except ImportError:  # pragma: no cover - igl is installed in the project venv
    igl = None

from meshkit.align_compare import _rotation_matrix_between_vectors, component_summary
from meshkit.io_utils import load_trimesh, to_json_safe, weld_by_position

__all__ = [
    "detect_arbitrary_plane_artifact",
    "remove_arbitrary_plane_artifact",
    "find_part_frame",
]

_MAX_JSON_BYTES = 16 * 1024 * 1024
_MAX_SAFE_DROP_AREA_FRACTION = 0.10
_STRONG_OVERHANG_RATIO = 1.40
_ABSOLUTE_MAX_AUTO_DROP_FRACTION = 0.85
_ALLOWED_MESH_EXPORT_EXTS = frozenset({".stl", ".3mf", ".obj", ".ply"})


# ---------------------------------------------------------------------------
# Security & atomic I/O helpers
# ---------------------------------------------------------------------------


_MAX_SAMPLES_LIMIT = 200_000


def _reject_symlink(path: Path, label: str = "path") -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path.name}")


def _reject_symlink_ancestors(path: Path, label: str = "path") -> None:
    """Reject symlinked parent and non-root ancestor directories prior to mkdir/resolve."""
    for anc in path.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        # Allow macOS top-level OS symlinks (/var -> private/var, /tmp -> private/tmp)
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        _reject_symlink(anc, label=f"{label} ancestor")


def _validate_input_path(path: str | Path, label: str = "input") -> Path:
    raw = Path(path).expanduser()
    _reject_symlink(raw, label=label)
    _reject_symlink_ancestors(raw, label=label)
    resolved = raw.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"File not found for {label}: {raw.name}")
    return resolved


def _validate_output_path(out_path: str | Path, label: str = "out_path") -> Path:
    raw = Path(out_path).expanduser()
    _reject_symlink(raw, label=label)
    _reject_symlink_ancestors(raw, label=label)
    ext = raw.suffix.lower()
    if ext not in _ALLOWED_MESH_EXPORT_EXTS:
        raise ValueError(f"Unsupported mesh export extension '{ext}' for {raw.name}")
    raw.parent.mkdir(parents=True, exist_ok=True)
    parent_res = raw.parent.resolve()
    target_res = (parent_res / raw.name).resolve()
    try:
        target_res.relative_to(parent_res)
    except ValueError as exc:
        raise ValueError(f"{label} escapes parent directory: {raw.name}") from exc
    _reject_symlink(target_res, label=label)
    return target_res


def _export_mesh_atomic(mesh: trimesh.Trimesh, out_path: str | Path) -> dict[str, Any]:
    """Export mesh via same-directory temp file + reload verification + atomic `os.replace`."""
    target = _validate_output_path(out_path, label="out_path")
    ext = target.suffix.lower()
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=f".tmp{ext}",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
        _reject_symlink(tmp_path, label="temp export")
        mesh.export(str(tmp_path), **({"file_type": "stl"} if ext == ".stl" else {}))
        reloaded = load_trimesh(tmp_path, process=False, merge_vertices=True)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    size_bytes = os.path.getsize(target)
    return to_json_safe(
        {
            "path": str(target),
            "format": ext.lstrip("."),
            "size_bytes": int(size_bytes),
            "vertices": int(len(reloaded.vertices)),
            "faces": int(len(reloaded.faces)),
            "is_watertight": bool(reloaded.is_watertight),
            "is_winding_consistent": bool(reloaded.is_winding_consistent),
            "volume_cm3": float(reloaded.volume / 1000.0) if reloaded.is_watertight else None,
            "extents_mm": reloaded.extents.tolist(),
        }
    )


def _load_json_capped(path: str | Path, label: str = "json") -> dict[str, Any]:
    """Load a JSON object file after pre-resolve symlink checks and a strict 16 MiB size cap."""
    resolved = _validate_input_path(path, label=label)
    st = resolved.stat()
    if st.st_size > _MAX_JSON_BYTES:
        raise ValueError(f"{label} exceeds maximum allowed size ({_MAX_JSON_BYTES // (1024 * 1024)} MiB)")
    data = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{label} must contain a JSON object.")
    return data


def _load_mesh_safe(path_or_mesh: str | Path | trimesh.Trimesh, label: str = "mesh") -> trimesh.Trimesh:
    if isinstance(path_or_mesh, trimesh.Trimesh):
        return load_trimesh(path_or_mesh, process=False, merge_vertices=True)
    resolved = _validate_input_path(path_or_mesh, label=label)
    return load_trimesh(resolved, process=False, merge_vertices=True)


# ---------------------------------------------------------------------------
# Geometric primitives
# ---------------------------------------------------------------------------


def _canonicalize_axis(vec: np.ndarray) -> np.ndarray:
    """Flip vector so antipodal normals map to a consistent hemisphere."""
    v = np.asarray(vec, dtype=np.float64).reshape(3)
    n = float(np.linalg.norm(v))
    if not math.isfinite(n) or n < 1e-12:
        return np.array([0.0, 0.0, 1.0], dtype=np.float64)
    v = v / n
    if v[2] < -1e-6:
        return -v
    if abs(v[2]) <= 1e-6:
        if v[1] < -1e-6:
            return -v
        if abs(v[1]) <= 1e-6 and v[0] < 0.0:
            return -v
    return v


def _orthonormal_basis(axis: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    a = np.asarray(axis, dtype=np.float64).reshape(3)
    a = a / max(float(np.linalg.norm(a)), 1e-12)
    ref = np.array([1.0, 0.0, 0.0], dtype=np.float64) if abs(float(a[0])) < 0.85 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
    e1 = np.cross(a, ref)
    e1 /= max(float(np.linalg.norm(e1)), 1e-12)
    e2 = np.cross(a, e1)
    e2 /= max(float(np.linalg.norm(e2)), 1e-12)
    return e1, e2


def _fibonacci_hemisphere(n_dirs: int = 160) -> np.ndarray:
    """Generate quasi-uniform unit vectors covering the upper unit hemisphere."""
    golden = (1.0 + math.sqrt(5.0)) * 0.5
    idx = np.arange(n_dirs, dtype=np.float64)
    z = (idx + 0.5) / float(n_dirs)  # (0, 1)
    r = np.sqrt(np.maximum(0.0, 1.0 - z * z))
    theta = 2.0 * math.pi * idx / golden
    dirs = np.column_stack([r * np.cos(theta), r * np.sin(theta), z])
    norms = np.linalg.norm(dirs, axis=1, keepdims=True)
    return dirs / np.maximum(norms, 1e-12)


def _fit_plane_svd_weighted(
    mesh: trimesh.Trimesh,
    face_indices: np.ndarray,
    ref_normal: np.ndarray,
    trim_outliers: bool = True,
) -> tuple[np.ndarray, float]:
    """Area-weighted SVD plane fit over `face_indices`, returning `(unit_normal, offset_d)`."""
    idx = np.asarray(face_indices, dtype=np.int64).ravel()
    tris = mesh.triangles[idx]
    areas = np.maximum(mesh.area_faces[idx], 1e-12)
    pts = tris.reshape(-1, 3)
    w = np.repeat(areas / 3.0, 3)

    def _step(p: np.ndarray, weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        w_sum = float(weights.sum())
        c = (p * weights[:, None]).sum(axis=0) / max(w_sum, 1e-12)
        centered = (p - c) * np.sqrt(weights)[:, None]
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        n = vh[-1].astype(np.float64)
        n /= max(float(np.linalg.norm(n)), 1e-12)
        if float(np.dot(n, ref_normal)) < 0.0:
            n = -n
        return c, n

    c, n = _step(pts, w)
    if trim_outliers and idx.size >= 16:
        dists = np.abs((pts - c) @ n)
        q90 = float(np.quantile(dists, 0.90))
        if q90 > 1e-4:
            keep = dists <= q90
            if int(keep.sum()) >= 9:
                c, n = _step(pts[keep], w[keep])
    return n, float(np.dot(c, n))


def _dedup_axes(axes: Sequence[np.ndarray], cos_merge: float = 0.992) -> list[np.ndarray]:
    unique: list[np.ndarray] = []
    for raw in axes:
        ax = _canonicalize_axis(raw)
        if any(abs(float(np.dot(ax, prev))) >= cos_merge for prev in unique):
            continue
        unique.append(ax)
    return unique


def _candidate_plane_axes(
    mesh: trimesh.Trimesh,
    face_mask: np.ndarray | None = None,
    min_area_fraction: float = 0.06,
    normal_cos: float = 0.92,
) -> list[np.ndarray]:
    """Gather candidate plane normal axes via hemisphere clustering, seeded RANSAC, and PCA."""
    fn_all = np.asarray(mesh.face_normals, dtype=np.float64)
    fa_all = np.maximum(np.asarray(mesh.area_faces, dtype=np.float64), 0.0)
    fc_all = np.asarray(mesh.triangles_center, dtype=np.float64)

    if face_mask is not None:
        sel = np.flatnonzero(face_mask)
        fn = fn_all[sel]
        fa = fa_all[sel]
        fc = fc_all[sel]
    else:
        fn = fn_all
        fa = fa_all
        fc = fc_all

    total_area = float(fa.sum())
    if len(fn) == 0 or total_area <= 1e-12:
        return []

    raw_candidates: list[tuple[float, np.ndarray]] = []

    # 1) Hemisphere normal binning (chunked to bound peak memory on large meshes)
    hemi = _fibonacci_hemisphere(160)
    hemi_t = hemi.T
    bin_areas = np.zeros(len(hemi), dtype=np.float64)
    chunk_size = 50_000
    for start in range(0, len(fn), chunk_size):
        end = min(start + chunk_size, len(fn))
        dots_chunk = np.abs(fn[start:end] @ hemi_t)
        best_chunk = np.argmax(dots_chunk, axis=1)
        bin_areas += np.bincount(best_chunk, weights=fa[start:end], minlength=len(hemi))
    top_bins = np.argsort(-bin_areas)[:16]
    for b in top_bins:
        if bin_areas[b] < max(0.015, min_area_fraction * 0.25) * total_area:
            continue
        seed_dir = hemi[b]
        aligned = np.abs(fn @ seed_dir) >= normal_cos
        if not np.any(aligned):
            continue
        signs = np.where((fn[aligned] @ seed_dir) >= 0.0, 1.0, -1.0)
        mean_n = (fn[aligned] * (fa[aligned] * signs)[:, None]).sum(axis=0)
        norm = float(np.linalg.norm(mean_n))
        if norm > 1e-12:
            raw_candidates.append((float(fa[aligned].sum()), _canonicalize_axis(mean_n / norm)))

    # 2) Deterministic area-weighted RANSAC face sampling
    rng = np.random.default_rng(42)
    probs = fa / total_area
    n_trials = min(96, max(24, len(fn)))
    sample_ids = rng.choice(len(fn), size=n_trials, replace=True, p=probs)
    span_est = max(float(np.linalg.norm(mesh.extents)), 1.0)
    ransac_tol = max(1.5, 0.015 * span_est)
    for fid in sample_ids:
        n_cand = _canonicalize_axis(fn[fid])
        d_cand = float(np.dot(fc[fid], n_cand))
        inliers = (np.abs(fn @ n_cand) >= normal_cos) & (np.abs(fc @ n_cand - d_cand) <= ransac_tol)
        inlier_area = float(fa[inliers].sum())
        if inlier_area >= max(0.02, min_area_fraction * 0.4) * total_area:
            signs = np.where((fn[inliers] @ n_cand) >= 0.0, 1.0, -1.0)
            mean_n = (fn[inliers] * (fa[inliers] * signs)[:, None]).sum(axis=0)
            norm = float(np.linalg.norm(mean_n))
            if norm > 1e-12:
                raw_candidates.append((inlier_area, _canonicalize_axis(mean_n / norm)))

    # 3) PCA principal axes of vertex cloud
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(verts) >= 4:
        centered = verts - verts.mean(axis=0)
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        for row in vh:
            raw_candidates.append((0.0, _canonicalize_axis(row)))

    raw_candidates.sort(key=lambda pair: pair[0], reverse=True)
    return _dedup_axes([ax for _, ax in raw_candidates], cos_merge=0.992)


def _compute_2d_overhang(
    plane_pts_3d: np.ndarray,
    body_pts_3d: np.ndarray,
    e1: np.ndarray,
    e2: np.ndarray,
) -> tuple[float, float, list[float]]:
    """Compute directional 2D overhang ratio and overhang margin (mm) of plane vs body."""
    p2 = np.column_stack([plane_pts_3d @ e1, plane_pts_3d @ e2])
    b2 = np.column_stack([body_pts_3d @ e1, body_pts_3d @ e2])

    p_ext = p2.max(axis=0) - p2.min(axis=0)
    if len(b2) == 0:
        return 1.0, 0.0, p_ext.tolist()

    # Check 8 angular projection axes in the plane so rotated rectangular or circular tables are caught
    max_ratio = 1.0
    max_margin_mm = 0.0
    for k in range(8):
        ang = (math.pi * k) / 8.0
        ca, sa = math.cos(ang), math.sin(ang)
        pp = ca * p2[:, 0] + sa * p2[:, 1]
        bp = ca * b2[:, 0] + sa * b2[:, 1]
        p_span = float(pp.max() - pp.min())
        b_span = float(bp.max() - bp.min())
        ratio = p_span / max(b_span, 1e-6)
        margin_lo = float(bp.min() - pp.min())
        margin_hi = float(pp.max() - bp.max())
        margin = max(margin_lo, margin_hi, 0.0)
        if ratio > max_ratio:
            max_ratio = ratio
        if margin > max_margin_mm:
            max_margin_mm = margin
    return float(max_ratio), float(max_margin_mm), p_ext.tolist()


def _evaluate_extremal_plane(
    mesh: trimesh.Trimesh,
    tol_mm: float,
    min_area_fraction: float,
    normal_cos: float,
) -> tuple[dict[str, Any], np.ndarray]:
    """Core detector returning `(report_dict, drop_face_mask)` for any extremal flat plane artifact."""
    n_faces = int(len(mesh.faces))
    if n_faces == 0 or len(mesh.vertices) == 0:
        empty = to_json_safe(
            {
                "has_plane_artifact": False,
                "plane_normal": None,
                "plane_offset_mm": None,
                "plane_area_mm2": 0.0,
                "total_area_mm2": 0.0,
                "plane_area_fraction": 0.0,
                "inward_area_fraction": 0.0,
                "plane_face_count": 0,
                "overhang_ratio": 1.0,
                "overhang_margin_mm": 0.0,
                "has_overhang": False,
                "strong_overhang": False,
                "extremal_below_fraction": 0.0,
                "plane_extents_2d_mm": [0.0, 0.0],
                "tilt_from_z_deg": None,
                "is_separate_component": False,
            }
        )
        return empty, np.zeros(0, dtype=bool)

    tol = max(0.1, float(tol_mm))
    min_frac = max(0.0, float(min_area_fraction))
    cos_min = float(np.clip(normal_cos, 0.1, 0.9999))

    verts = np.asarray(mesh.vertices, dtype=np.float64)
    fc = np.asarray(mesh.triangles_center, dtype=np.float64)
    fn = np.asarray(mesh.face_normals, dtype=np.float64)
    fa = np.maximum(np.asarray(mesh.area_faces, dtype=np.float64), 0.0)
    total_area = max(float(fa.sum()), 1e-12)
    is_wt = bool(mesh.is_watertight)

    comp = component_summary(mesh)
    comp_labels = comp["labels"]

    axes = _candidate_plane_axes(mesh, face_mask=None, min_area_fraction=min_frac, normal_cos=cos_min)
    best_score = -1.0
    best_payload: dict[str, Any] | None = None
    best_drop_mask = np.zeros(n_faces, dtype=bool)

    for axis in axes:
        for sign in (1.0, -1.0):
            # u points INTO the part from the extremal plane at p_min
            u = axis * sign
            v_proj = verts @ u
            p_min = float(v_proj.min())
            p_max = float(v_proj.max())
            span = p_max - p_min
            if span <= tol * 1.5:
                continue

            band_lim = max(tol * 2.0, 2.0)
            init_mask = ((fc @ u) - p_min <= band_lim) & (np.abs(fn @ u) >= cos_min)
            if int(init_mask.sum()) < 2:
                continue
            if float(fa[init_mask].sum()) / total_area < min_frac * 0.5:
                continue

            # Refine plane via area-weighted SVD on initial band faces
            u_ref, d_plane = _fit_plane_svd_weighted(mesh, np.flatnonzero(init_mask), ref_normal=u, trim_outliers=True)
            v_ref = verts @ u_ref
            # Ensure u_ref still points into the bulk of the mesh
            if float(np.median(v_ref)) < d_plane:
                u_ref = -u_ref
                d_plane = -d_plane
                v_ref = -v_ref

            below_frac = float(np.mean(v_ref < (d_plane - tol)))
            if below_frac > 0.04:
                continue

            fc_dist = (fc @ u_ref) - d_plane
            # Extremal plane faces: within +/- tol of the fitted plane (or within [p_min_ref, d_plane + tol])
            p_min_ref = float(v_ref.min())
            slab_hi = max(d_plane + tol, p_min_ref + tol * 1.25)
            plane_mask = (fc @ u_ref <= slab_hi) & (np.abs(fc_dist) <= max(tol, 0.5 * (slab_hi - p_min_ref) + 0.5)) & (np.abs(fn @ u_ref) >= cos_min)
            plane_faces_idx = np.flatnonzero(plane_mask)
            if plane_faces_idx.size < 2:
                continue

            plane_area = float(fa[plane_mask].sum())
            plane_area_frac = plane_area / total_area
            if plane_area_frac < min_frac:
                continue

            inward_mask = plane_mask & ((fn @ u_ref) >= cos_min)
            inward_area_frac = float(fa[inward_mask].sum()) / total_area

            # Body faces sit strictly above the extremal slab
            body_cut = max(slab_hi + 0.25 * tol, d_plane + tol * 1.35)
            body_mask = (fc @ u_ref) > body_cut
            if not np.any(body_mask):
                continue

            e1, e2 = _orthonormal_basis(u_ref)
            plane_verts = verts[np.unique(mesh.faces[plane_mask])]
            body_verts = verts[np.unique(mesh.faces[body_mask])]
            overhang_ratio, overhang_margin_mm, plane_ext_2d = _compute_2d_overhang(plane_verts, body_verts, e1, e2)

            has_overhang = bool(overhang_ratio > 1.06 and overhang_margin_mm > max(tol * 0.6, 1.0))
            strong_overhang = bool(overhang_ratio >= _STRONG_OVERHANG_RATIO and overhang_margin_mm > max(tol, 2.0))

            # Check whether the plane artifact is a distinct flat component (e.g. separate slab/turntable)
            plane_comp_ids = np.unique(comp_labels[plane_mask])
            flat_comp_ids: list[int] = []
            for cid in plane_comp_ids:
                c_mask = comp_labels == cid
                c_v = verts[np.unique(mesh.faces[c_mask])]
                c_span = float((c_v @ u_ref).max() - (c_v @ u_ref).min())
                c_in_slab = float(fa[c_mask & ((fc @ u_ref) <= slab_hi)].sum()) / max(float(fa[c_mask].sum()), 1e-12)
                if c_span <= max(tol * 2.5, 5.0) and c_in_slab >= 0.75:
                    flat_comp_ids.append(int(cid))
            is_separate_component = bool(flat_comp_ids) and (len(flat_comp_ids) < len(comp["order"]))

            # Distinguish real watertight part wall from protruding/table/open artifact sheet:
            # A clean watertight part wall has no overhang and all normals point outward (-u_ref).
            is_artifact = bool(
                has_overhang
                or inward_area_frac >= 0.03
                or (not is_wt and plane_area_frac >= 0.25 and overhang_ratio > 1.02)
                or (is_separate_component and (has_overhang or plane_area_frac >= min_frac))
            )
            if not is_artifact:
                continue

            # Determine exact faces to drop if trimmed:
            # - If separate flat slab component(s): drop those entire slab component(s) so the part stays intact.
            # - Otherwise (fused photogrammetry sheet): drop plane faces plus any thin slab rim vertices outside body 2D.
            if is_separate_component:
                drop_mask = np.isin(comp_labels, flat_comp_ids)
            else:
                drop_mask = plane_mask.copy()
                # Also catch thin rim faces of a fused skirt protruding beyond the body's 2D footprint
                slab_non_plane = ((fc @ u_ref) <= slab_hi) & (~plane_mask)
                if np.any(slab_non_plane):
                    b2 = np.column_stack([body_verts @ e1, body_verts @ e2])
                    b_min2 = b2.min(axis=0)
                    b_max2 = b2.max(axis=0)
                    snp_idx = np.flatnonzero(slab_non_plane)
                    c2 = np.column_stack([fc[snp_idx] @ e1, fc[snp_idx] @ e2])
                    outside = (
                        (c2[:, 0] < b_min2[0] - tol)
                        | (c2[:, 0] > b_max2[0] + tol)
                        | (c2[:, 1] < b_min2[1] - tol)
                        | (c2[:, 1] > b_max2[1] + tol)
                    )
                    drop_mask[snp_idx[outside]] = True

            # Score candidate: strongly prefer clear overhanging sheets and larger planar artifact area
            score = (
                plane_area_frac
                + (1.5 if strong_overhang else (0.5 if has_overhang else 0.0))
                + (0.4 if inward_area_frac >= 0.03 else 0.0)
                + (0.3 if is_separate_component else 0.0)
            )
            if score > best_score:
                best_score = score
                best_drop_mask = drop_mask
                tilt_from_z_deg = float(math.degrees(math.acos(float(np.clip(abs(u_ref[2]), 0.0, 1.0)))))
                best_payload = {
                    "has_plane_artifact": True,
                    "plane_normal": [round(float(x), 6) for x in u_ref.tolist()],
                    "plane_offset_mm": round(float(d_plane), 4),
                    "plane_area_mm2": round(float(plane_area), 3),
                    "total_area_mm2": round(float(total_area), 3),
                    "plane_area_fraction": round(float(plane_area_frac), 4),
                    "inward_area_fraction": round(float(inward_area_frac), 4),
                    "plane_face_count": int(plane_faces_idx.size),
                    "trim_candidate_faces": int(drop_mask.sum()),
                    "trim_candidate_area_fraction": round(float(fa[drop_mask].sum()) / total_area, 4),
                    "overhang_ratio": round(float(overhang_ratio), 4),
                    "overhang_margin_mm": round(float(overhang_margin_mm), 3),
                    "has_overhang": has_overhang,
                    "strong_overhang": strong_overhang,
                    "extremal_below_fraction": round(float(below_frac), 4),
                    "plane_extents_2d_mm": [round(float(x), 3) for x in plane_ext_2d],
                    "tilt_from_z_deg": round(tilt_from_z_deg, 3),
                    "is_separate_component": is_separate_component,
                }

    if best_payload is None:
        return (
            to_json_safe(
                {
                    "has_plane_artifact": False,
                    "plane_normal": None,
                    "plane_offset_mm": None,
                    "plane_area_mm2": 0.0,
                    "total_area_mm2": round(float(total_area), 3),
                    "plane_area_fraction": 0.0,
                    "inward_area_fraction": 0.0,
                    "plane_face_count": 0,
                    "trim_candidate_faces": 0,
                    "trim_candidate_area_fraction": 0.0,
                    "overhang_ratio": 1.0,
                    "overhang_margin_mm": 0.0,
                    "has_overhang": False,
                    "strong_overhang": False,
                    "extremal_below_fraction": 0.0,
                    "plane_extents_2d_mm": [0.0, 0.0],
                    "tilt_from_z_deg": None,
                    "is_separate_component": False,
                }
            ),
            np.zeros(n_faces, dtype=bool),
        )

    return to_json_safe(best_payload), best_drop_mask


def detect_arbitrary_plane_artifact(
    path_or_mesh: str | Path | trimesh.Trimesh,
    tol_mm: float = 2.5,
    min_area_fraction: float = 0.06,
    normal_cos: float = 0.92,
) -> dict[str, Any]:
    """Detect a dominant extremal flat table/turntable plane artifact at ANY 3D orientation.

    Real flat part walls that do not overhang the rest of the part and point outward are
    preserved (`has_plane_artifact=False`).
    """
    mesh = _load_mesh_safe(path_or_mesh, label="path_or_mesh")
    report, _ = _evaluate_extremal_plane(
        mesh,
        tol_mm=float(tol_mm),
        min_area_fraction=float(min_area_fraction),
        normal_cos=float(normal_cos),
    )
    return report


def remove_arbitrary_plane_artifact(
    path_or_mesh: str | Path | trimesh.Trimesh,
    out_path: str | Path | None = None,
    tol_mm: float = 2.5,
    allow_large_drop: bool = False,
) -> dict[str, Any]:
    """Detect and trim an extremal plane artifact at any orientation, with >10% drop safety guard.

    Refuses to drop >10% of total mesh surface area unless `allow_large_drop=True` or strong
    2D overhang (`overhang_ratio >= 1.40`) confirms a table/floor sheet.
    """
    mesh = _load_mesh_safe(path_or_mesh, label="path_or_mesh")
    if out_path is not None:
        # Validate output path & parent symlinks up front before doing work
        _validate_output_path(out_path, label="out_path")

    orig_faces = int(len(mesh.faces))
    if orig_faces == 0:
        raise ValueError("Input mesh contains no triangle faces.")

    detection, drop_mask = _evaluate_extremal_plane(
        mesh,
        tol_mm=float(tol_mm),
        min_area_fraction=0.06,
        normal_cos=0.92,
    )

    if not detection["has_plane_artifact"] or not np.any(drop_mask):
        export_meta = _export_mesh_atomic(mesh, out_path) if out_path is not None else None
        return to_json_safe(
            {
                "ok": True,
                "trimmed": False,
                "orig_faces": orig_faces,
                "kept_faces": orig_faces,
                "removed_faces": 0,
                "dropped_area_fraction": 0.0,
                "detection": detection,
                "bounds_after": mesh.bounds.tolist(),
                "extents_after": mesh.extents.tolist(),
                "export": export_meta,
            }
        )

    fa = np.maximum(np.asarray(mesh.area_faces, dtype=np.float64), 0.0)
    total_area = max(float(fa.sum()), 1e-12)
    dropped_fraction = float(fa[drop_mask].sum()) / total_area
    strong_overhang = bool(detection.get("strong_overhang"))

    if not allow_large_drop:
        if dropped_fraction >= _ABSOLUTE_MAX_AUTO_DROP_FRACTION:
            raise ValueError(
                f"Refusing to remove plane artifact: would drop {dropped_fraction:.1%} of surface area "
                f"(exceeds automatic cap {_ABSOLUTE_MAX_AUTO_DROP_FRACTION:.0%}). Pass allow_large_drop=True to override."
            )
        if dropped_fraction > _MAX_SAFE_DROP_AREA_FRACTION and not strong_overhang:
            raise ValueError(
                f"Refusing to remove plane artifact: would drop {dropped_fraction:.1%} of surface area "
                f"(limit {_MAX_SAFE_DROP_AREA_FRACTION:.0%}) without strong overhang confirmation "
                f"(overhang_ratio={detection.get('overhang_ratio')}). Pass allow_large_drop=True if this plane is truly an artifact."
            )

    keep_mask = ~drop_mask
    if not np.any(keep_mask):
        raise ValueError("Refusing to remove plane artifact: trimming would remove every face in the mesh.")

    trimmed_mesh = mesh.submesh([np.flatnonzero(keep_mask)], append=True, repair=False)
    trimmed_mesh = weld_by_position(trimmed_mesh)
    export_meta = _export_mesh_atomic(trimmed_mesh, out_path) if out_path is not None else None

    return to_json_safe(
        {
            "ok": True,
            "trimmed": True,
            "orig_faces": orig_faces,
            "kept_faces": int(len(trimmed_mesh.faces)),
            "removed_faces": int(drop_mask.sum()),
            "dropped_area_fraction": round(dropped_fraction, 4),
            "strong_overhang_override": bool(dropped_fraction > _MAX_SAFE_DROP_AREA_FRACTION and strong_overhang and not allow_large_drop),
            "detection": detection,
            "bounds_after": trimmed_mesh.bounds.tolist(),
            "extents_after": trimmed_mesh.extents.tolist(),
            "export": export_meta,
        }
    )


# ---------------------------------------------------------------------------
# Confidence masking & canonical part-frame discovery
# ---------------------------------------------------------------------------


def _parse_ignore_box(raw_box: Any) -> tuple[np.ndarray, np.ndarray] | None:
    """Parse `[xmin, ymin, zmin, xmax, ymax, zmax]`, `[[xmin..],[xmax..]]`, or `{min, max}`."""
    if isinstance(raw_box, Mapping):
        lo = raw_box.get("min") or raw_box.get("min_mm") or raw_box.get("bounds_min")
        hi = raw_box.get("max") or raw_box.get("max_mm") or raw_box.get("bounds_max")
        if lo is not None and hi is not None:
            a = np.asarray(lo, dtype=np.float64).reshape(-1)
            b = np.asarray(hi, dtype=np.float64).reshape(-1)
            if a.size == 3 and b.size == 3 and np.all(np.isfinite(a)) and np.all(np.isfinite(b)):
                return np.minimum(a, b), np.maximum(a, b)
        return None
    try:
        arr = np.asarray(raw_box, dtype=np.float64)
        if arr.size == 6 and np.all(np.isfinite(arr)):
            flat = arr.reshape(6)
            lo = np.minimum(flat[:3], flat[3:])
            hi = np.maximum(flat[:3], flat[3:])
            return lo, hi
    except (TypeError, ValueError):
        return None
    return None


def _build_confidence_mask(
    mesh: trimesh.Trimesh,
    confidence_data: Mapping[str, Any],
) -> np.ndarray:
    """Build boolean mask of untrusted faces from `scan_confidence.json`."""
    n_faces = int(len(mesh.faces))
    masked = np.zeros(n_faces, dtype=bool)
    if n_faces == 0:
        return masked

    centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    boxes: list[tuple[np.ndarray, np.ndarray]] = []

    for key in ("recommended_ignore_boxes_mm", "ignore_boxes_mm", "ignore_boxes"):
        raw_list = confidence_data.get(key)
        if isinstance(raw_list, Sequence) and not isinstance(raw_list, (str, bytes)):
            for item in raw_list:
                parsed = _parse_ignore_box(item)
                if parsed is not None:
                    boxes.append(parsed)

    zones = confidence_data.get("untrusted_zones")
    if isinstance(zones, Sequence) and not isinstance(zones, (str, bytes)):
        for z in zones:
            if not isinstance(z, Mapping):
                continue
            if z.get("bounds_mm") is not None:
                parsed = _parse_ignore_box(z["bounds_mm"])
                if parsed is not None:
                    boxes.append(parsed)
            if isinstance(z.get("face_indices"), Sequence):
                for fi in z["face_indices"]:
                    try:
                        idx = int(fi)
                        if 0 <= idx < n_faces:
                            masked[idx] = True
                    except (TypeError, ValueError):
                        pass

    if isinstance(confidence_data.get("untrusted_face_indices"), Sequence):
        for fi in confidence_data["untrusted_face_indices"]:
            try:
                idx = int(fi)
                if 0 <= idx < n_faces:
                    masked[idx] = True
            except (TypeError, ValueError):
                pass

    eps = 1e-6
    for lo, hi in boxes:
        in_box = np.all((centers >= (lo - eps)) & (centers <= (hi + eps)), axis=1)
        masked |= in_box

    return masked


def _boundary_loop_normal(mesh: trimesh.Trimesh, valid_face_mask: np.ndarray) -> np.ndarray | None:
    """Estimate normal of the largest planar open boundary loop among trusted faces, if any."""
    sel = np.flatnonzero(valid_face_mask)
    if sel.size < 4:
        return None
    f = mesh.faces[sel]
    edges = np.sort(f[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    n_verts = max(int(len(mesh.vertices)), 1)
    keys = edges[:, 0].astype(np.int64) * n_verts + edges[:, 1].astype(np.int64)
    uniq_keys, counts = np.unique(keys, return_counts=True)
    bnd_keys = uniq_keys[counts == 1]
    if bnd_keys.size < 6:
        return None
    v0 = bnd_keys // n_verts
    v1 = bnd_keys % n_verts
    bnd_verts = np.unique(np.concatenate([v0, v1]))
    pts = np.asarray(mesh.vertices[bnd_verts], dtype=np.float64)
    if len(pts) < 4:
        return None
    centered = pts - pts.mean(axis=0)
    _, s, vh = np.linalg.svd(centered, full_matrices=False)
    # Require boundary loop to be reasonably planar (smallest singular value much smaller than second)
    if s[1] <= 1e-6 or (s[2] / s[1]) > 0.25:
        return None
    n = vh[-1].astype(np.float64)
    n /= max(float(np.linalg.norm(n)), 1e-12)
    return n


def _estimate_primary_upright_normal(
    mesh: trimesh.Trimesh,
    upper_mask: np.ndarray,
    trusted_mask: np.ndarray,
) -> tuple[np.ndarray, str]:
    """Find primary base/opening normal to align to `+Z`."""
    fn = np.asarray(mesh.face_normals, dtype=np.float64)
    fa = np.maximum(np.asarray(mesh.area_faces, dtype=np.float64), 0.0)

    def _find_best_planar_axis(mask: np.ndarray, upright_cos_min: float | None) -> tuple[np.ndarray, float] | None:
        sel = np.flatnonzero(mask)
        if sel.size < 2:
            return None
        mask_area = max(float(fa[sel].sum()), 1e-12)
        axes = _candidate_plane_axes(mesh, face_mask=mask, min_area_fraction=0.04, normal_cos=0.92)
        best: tuple[float, np.ndarray, np.ndarray] | None = None
        for ax in axes:
            if upright_cos_min is not None and abs(float(ax[2])) < upright_cos_min:
                continue
            aligned = mask & (np.abs(fn @ ax) >= 0.92)
            a_frac = float(fa[aligned].sum()) / mask_area
            if a_frac < 0.04 or int(aligned.sum()) < 2:
                continue
            # Prefer larger planar area with upright alignment tie-break
            score = a_frac * (0.4 + 0.6 * abs(float(ax[2])))
            if best is None or score > best[0]:
                best = (score, ax, aligned)
        if best is None:
            return None
        _, seed_ax, aligned_mask = best
        aligned_idx = np.flatnonzero(aligned_mask)
        # Cluster parallel faces into distinct coplanar levels along seed_ax so stepped ledges
        # never introduce a spurious tilt when fitting a single SVD plane across heights.
        depths = mesh.triangles_center[aligned_idx] @ seed_ax
        order = np.argsort(depths)
        plane_tol = max(1.0, 0.015 * float(np.max(mesh.extents)))
        breaks = np.flatnonzero(np.abs(np.diff(depths[order])) > plane_tol) + 1
        clusters = np.split(aligned_idx[order], breaks)
        aligned_area = max(float(fa[aligned_idx].sum()), 1e-12)

        accum = np.zeros(3, dtype=np.float64)
        for cl in clusters:
            cl_area = float(fa[cl].sum())
            if cl.size >= 2 and cl_area >= 0.10 * aligned_area:
                cl_n, _ = _fit_plane_svd_weighted(mesh, cl, ref_normal=seed_ax, trim_outliers=True)
                accum += cl_n * cl_area
        if float(np.linalg.norm(accum)) > 1e-12:
            refined_n = accum / float(np.linalg.norm(accum))
        else:
            refined_n, _ = _fit_plane_svd_weighted(mesh, aligned_idx, ref_normal=seed_ax, trim_outliers=True)
        return refined_n, aligned_area / mask_area

    # 1) Prefer upright-ish (<= 45 deg from Z) dominant planar faces in clean upper band.
    #    For any tilt < 45 deg, cos(tilt) > 0.7071 > sin(tilt), so vertical side walls are cleanly excluded.
    cand = _find_best_planar_axis(upper_mask, upright_cos_min=0.7071)
    if cand is not None:
        n = cand[0]
        if n[2] < 0.0:
            n = -n
        return n / max(float(np.linalg.norm(n)), 1e-12), "upper_band_plane"

    # 2) Check upright-ish planar faces across all trusted faces (e.g. dome with flat base)
    cand = _find_best_planar_axis(trusted_mask, upright_cos_min=0.7071)
    if cand is not None:
        n = cand[0]
        if n[2] < 0.0:
            n = -n
        return n / max(float(np.linalg.norm(n)), 1e-12), "trusted_base_plane"

    # 3) Open boundary loop plane normal (e.g. open curved shell)
    bnd_n = _boundary_loop_normal(mesh, trusted_mask)
    if bnd_n is not None:
        if bnd_n[2] < 0.0:
            bnd_n = -bnd_n
        return bnd_n / max(float(np.linalg.norm(bnd_n)), 1e-12), "boundary_loop_plane"

    # 4) Steeply tilted (> 45 deg) dominant planar face in upper band
    cand = _find_best_planar_axis(upper_mask, upright_cos_min=None)
    if cand is not None:
        n = _canonicalize_axis(cand[0])
        return n, "dominant_tilted_plane"

    # 5) Fallback: PCA minor axis closest to Z
    v_idx = np.unique(mesh.faces[trusted_mask])
    pts = np.asarray(mesh.vertices[v_idx], dtype=np.float64)
    if len(pts) >= 4:
        _, _, vh = np.linalg.svd(pts - pts.mean(axis=0), full_matrices=False)
        best_row = max(vh, key=lambda r: abs(float(r[2])))
        n = np.asarray(best_row, dtype=np.float64)
        if n[2] < 0.0:
            n = -n
        return n / max(float(np.linalg.norm(n)), 1e-12), "pca_fallback"

    return np.array([0.0, 0.0, 1.0], dtype=np.float64), "default_z"


def _solve_bilateral_symmetry(
    mesh: trimesh.Trimesh,
    *,
    z_min_cut: float | None = None,
    samples: int = 25000,
    seed: int = 42,
) -> tuple[float, float, float, float]:
    """Solve bilateral mirror yaw & X-center on a leveled mesh, returning `(yaw_rad, x_center, med_mm, p95_mm)`."""
    n_eval = max(500, int(samples))
    if z_min_cut is not None:
        # Oversample then filter by exact Z cut so coarse vertical triangles never introduce diagonal asymmetry
        z_span = max(float(mesh.bounds[1, 2] - mesh.bounds[0, 2]), 1e-6)
        keep_frac = float(np.clip((float(mesh.bounds[1, 2]) - float(z_min_cut)) / z_span, 0.10, 1.0))
        n_draw = min(int(math.ceil(n_eval / keep_frac * 1.25)), n_eval * 5)
        pts_raw, _ = trimesh.sample.sample_surface(mesh, n_draw, seed=int(seed))
        pts_raw = np.asarray(pts_raw, dtype=np.float64)
        pts_cut = pts_raw[pts_raw[:, 2] >= float(z_min_cut) - 1e-9]
        if len(pts_cut) >= 200:
            if len(pts_cut) > n_eval:
                rng_sub = np.random.default_rng(int(seed) + 3)
                pts_full = pts_cut[rng_sub.choice(len(pts_cut), size=n_eval, replace=False)]
            else:
                pts_full = pts_cut
        else:
            pts_full = pts_raw[:n_eval]
    else:
        pts_full, _ = trimesh.sample.sample_surface(mesh, n_eval, seed=int(seed))
        pts_full = np.asarray(pts_full, dtype=np.float64)

    # Use bounded subsample for fast coarse sweep + scalar refinement, then score on full sample set
    n_opt = min(len(pts_full), 4000)
    if n_opt < len(pts_full):
        rng = np.random.default_rng(int(seed) + 7)
        opt_idx = rng.choice(len(pts_full), size=n_opt, replace=False)
        pts_opt = pts_full[opt_idx]
    else:
        pts_opt = pts_full

    xy_center = pts_opt[:, :2].mean(axis=0)
    pts_c = pts_opt.copy()
    pts_c[:, :2] -= xy_center

    def _sym_error(theta_rad: float) -> float:
        c = math.cos(-theta_rad)
        s = math.sin(-theta_rad)
        xr = c * pts_c[:, 0] - s * pts_c[:, 1]
        yr = s * pts_c[:, 0] + c * pts_c[:, 1]
        rot = np.column_stack([xr, yr, pts_c[:, 2]])
        refl = np.column_stack([-xr, yr, pts_c[:, 2]])
        tree = cKDTree(rot)
        d, _ = tree.query(refl, workers=-1)
        return float(np.mean(d))

    # Multi-angle sweep over [-90, 90) degrees + 2D PCA axes
    grid_deg = list(np.linspace(-90.0, 90.0, 36, endpoint=False))
    if len(pts_c) >= 3:
        cov = np.cov(pts_c[:, :2].T)
        if np.all(np.isfinite(cov)):
            _, eigvecs = np.linalg.eigh(cov)
            for k in range(2):
                ang = math.degrees(math.atan2(float(eigvecs[1, k]), float(eigvecs[0, k])))
                while ang >= 90.0:
                    ang -= 180.0
                while ang < -90.0:
                    ang += 180.0
                grid_deg.append(ang)

    scored = [(_sym_error(math.radians(deg)), deg) for deg in grid_deg]
    min_err = min(err for err, _ in scored)
    ext_scale = float(max(np.linalg.norm(mesh.extents[:2]), 1.0))
    coarse_tol = max(0.015 * ext_scale, 0.25)
    near_coarse = [deg for err, deg in scored if err <= min_err + coarse_tol]

    half_win = math.radians(6.0)
    edge_tol = math.radians(0.05)

    def _refine(center_rad: float) -> tuple[float, float, bool]:
        c_ang = center_rad
        last_fun = float("inf")
        last_x = c_ang
        for _ in range(6):
            lo, hi = c_ang - half_win, c_ang + half_win
            res = minimize_scalar(_sym_error, bounds=(lo, hi), method="bounded", options={"xatol": 1e-4})
            last_fun = float(res.fun)
            last_x = float(res.x)
            if min(last_x - lo, hi - last_x) > edge_tol:
                return last_fun, last_x, True
            c_ang = last_x
        return last_fun, last_x, False

    refined_all = [_refine(math.radians(deg)) for deg in near_coarse]
    refined = [(e, x) for e, x, ok in refined_all if ok] or [(e, x) for e, x, _ in refined_all]
    min_ref = min(err for err, _ in refined)
    tie_tol = 0.10 * min_ref + 0.05
    near_ref = [rad for err, rad in refined if err <= min_ref + tie_tol]
    best_yaw_rad = float(min(near_ref, key=lambda r: abs(r)))

    # Optimize X symmetry center on opt points
    c = math.cos(-best_yaw_rad)
    s = math.sin(-best_yaw_rad)
    rot_opt = np.column_stack(
        [
            c * pts_opt[:, 0] - s * pts_opt[:, 1],
            s * pts_opt[:, 0] + c * pts_opt[:, 1],
            pts_opt[:, 2],
        ]
    )
    tree_opt = cKDTree(rot_opt)
    x_mean = float(rot_opt[:, 0].mean())
    x_span = float(rot_opt[:, 0].max() - rot_opt[:, 0].min())
    search_half = max(0.15 * x_span, 1.0)

    def _x_err(x0: float) -> float:
        refl = rot_opt.copy()
        refl[:, 0] = 2.0 * x0 - refl[:, 0]
        d, _ = tree_opt.query(refl, workers=-1)
        return float(np.mean(d))

    res_x = minimize_scalar(
        _x_err,
        bounds=(x_mean - search_half, x_mean + search_half),
        method="bounded",
        options={"xatol": 1e-4},
    )
    best_x_center = float(res_x.x)

    # Evaluate final symmetry residuals on full `samples` point cloud against the aligned surface
    T_yaw_local = trimesh.transformations.rotation_matrix(-best_yaw_rad, [0.0, 0.0, 1.0])
    T_x_local = np.eye(4, dtype=np.float64)
    T_x_local[0, 3] = -best_x_center
    aligned_eval = mesh.copy()
    aligned_eval.apply_transform(T_x_local @ T_yaw_local)

    rot_full = np.column_stack(
        [
            c * pts_full[:, 0] - s * pts_full[:, 1] - best_x_center,
            s * pts_full[:, 0] + c * pts_full[:, 1],
            pts_full[:, 2],
        ]
    )
    refl_full = rot_full.copy()
    refl_full[:, 0] = -refl_full[:, 0]
    if igl is not None and len(aligned_eval.faces) > 0:
        sq, _, _ = igl.point_mesh_squared_distance(
            np.ascontiguousarray(refl_full, dtype=np.float64),
            np.ascontiguousarray(aligned_eval.vertices, dtype=np.float64),
            np.ascontiguousarray(aligned_eval.faces, dtype=np.int64),
        )
        dists = np.sqrt(np.maximum(np.asarray(sq, dtype=np.float64), 0.0))
    else:
        tree_full = cKDTree(rot_full)
        dists, _ = tree_full.query(refl_full, workers=-1)
    med_mm = float(np.median(dists))
    p95_mm = float(np.quantile(dists, 0.95))
    return best_yaw_rad, best_x_center, med_mm, p95_mm


def find_part_frame(
    path_or_mesh: str | Path | trimesh.Trimesh,
    out_path: str | Path | None = None,
    confidence_json: str | Path | None = None,
    upper_z_fraction: float = 0.65,
    samples: int = 25000,
) -> dict[str, Any]:
    """Recover the canonical CAD part frame (`+Z` upright, `X=0` bilateral symmetry plane).

    Optionally loads `scan_confidence.json` (with pre-resolve symlink checks and a 16 MiB cap)
    to exclude untrusted/putty/fixture ignore boxes, isolates the clean upper band (`upper_z_fraction`),
    aligns the primary base/opening normal to `+Z`, and solves bilateral mirror symmetry to `X=0`.
    """
    frac = float(upper_z_fraction)
    if not math.isfinite(frac) or not (0.05 <= frac <= 1.0):
        raise ValueError(f"upper_z_fraction must be in [0.05, 1.0], got {upper_z_fraction}")
    n_samples = int(samples)
    if n_samples < 100 or n_samples > _MAX_SAMPLES_LIMIT:
        raise ValueError(f"samples must be between 100 and {_MAX_SAMPLES_LIMIT}, got {samples}")

    mesh = _load_mesh_safe(path_or_mesh, label="path_or_mesh")
    if out_path is not None:
        _validate_output_path(out_path, label="out_path")

    n_faces = int(len(mesh.faces))
    if n_faces == 0 or len(mesh.vertices) == 0:
        raise ValueError("Input mesh contains no geometry.")

    confidence_masked_faces = 0
    untrusted_mask = np.zeros(n_faces, dtype=bool)
    if confidence_json is not None:
        conf_data = _load_json_capped(confidence_json, label="confidence_json")
        untrusted_mask = _build_confidence_mask(mesh, conf_data)
        confidence_masked_faces = int(untrusted_mask.sum())

    trusted_mask = ~untrusted_mask
    if int(trusted_mask.sum()) < 12:
        # Fallback if ignore boxes covered almost the entire mesh
        trusted_mask = np.ones(n_faces, dtype=bool)

    fc = np.asarray(mesh.triangles_center, dtype=np.float64)
    z_trusted = fc[trusted_mask, 2]
    z_lo = float(z_trusted.min())
    z_hi = float(z_trusted.max())
    z_cut = z_hi - frac * (z_hi - z_lo)
    upper_mask = trusted_mask & (fc[:, 2] >= z_cut - 1e-9)
    if int(upper_mask.sum()) < 12:
        upper_mask = trusted_mask.copy()

    # Step 1: Recover primary base/opening normal -> align to +Z
    primary_normal, normal_source = _estimate_primary_upright_normal(mesh, upper_mask, trusted_mask)
    target_z = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    R_tilt = _rotation_matrix_between_vectors(primary_normal, target_z)
    tilt_deg_removed = float(math.degrees(math.acos(float(np.clip(R_tilt[2, 2], -1.0, 1.0)))))

    T_tilt = np.eye(4, dtype=np.float64)
    T_tilt[:3, :3] = R_tilt

    # Build leveled trusted submesh and compute exact leveled Z cut for clean upper-band symmetry solve
    trusted_lev = mesh.submesh([np.flatnonzero(trusted_mask)], append=True, repair=False)
    trusted_lev.apply_transform(T_tilt)
    z_lo_lev = float(trusted_lev.bounds[0, 2])
    z_hi_lev = float(trusted_lev.bounds[1, 2])
    z_cut_lev = z_hi_lev - frac * (z_hi_lev - z_lo_lev)
    leveled_fc_z = (fc @ R_tilt.T)[:, 2]
    upper_lev_mask = trusted_mask & (leveled_fc_z >= z_cut_lev - 1e-9)

    # Step 2: Solve bilateral symmetry plane on the clean upper band -> align to X = 0
    yaw_rad, x_center, sym_med_mm, sym_p95_mm = _solve_bilateral_symmetry(
        trusted_lev,
        z_min_cut=z_cut_lev,
        samples=n_samples,
        seed=42,
    )
    yaw_deg_removed = float(math.degrees(yaw_rad))
    T_yaw = trimesh.transformations.rotation_matrix(-yaw_rad, [0.0, 0.0, 1.0])

    # Compute canonical translation: X=0 at symmetry plane, Y centered, Z=0 at trusted min Z
    T_rot = T_yaw @ T_tilt
    trusted_sub = trusted_lev.copy()
    trusted_sub.apply_transform(T_yaw)
    y_center = 0.5 * float(trusted_sub.bounds[0, 1] + trusted_sub.bounds[1, 1])
    z_min_can = float(trusted_sub.bounds[0, 2])

    T_shift = np.eye(4, dtype=np.float64)
    T_shift[0, 3] = -x_center
    T_shift[1, 3] = -y_center
    T_shift[2, 3] = -z_min_can

    T_part_to_can = T_shift @ T_rot
    # Exact rigid inverse
    R_can = T_part_to_can[:3, :3]
    t_can = T_part_to_can[:3, 3]
    T_can_to_part = np.eye(4, dtype=np.float64)
    T_can_to_part[:3, :3] = R_can.T
    T_can_to_part[:3, 3] = -(R_can.T @ t_can)

    # Symmetry plane normal in the ORIGINAL part frame (maps to +X in canonical frame)
    sym_normal_part = R_can.T @ np.array([1.0, 0.0, 0.0], dtype=np.float64)
    sym_normal_part /= max(float(np.linalg.norm(sym_normal_part)), 1e-12)

    aligned_full = mesh.copy()
    aligned_full.apply_transform(T_part_to_can)
    export_meta = _export_mesh_atomic(aligned_full, out_path) if out_path is not None else None

    return to_json_safe(
        {
            "ok": True,
            "T_part_to_can": T_part_to_can.tolist(),
            "T_can_to_part": T_can_to_part.tolist(),
            "primary_normal": [round(float(x), 6) for x in primary_normal.tolist()],
            "primary_normal_source": normal_source,
            "symmetry_plane_normal": [round(float(x), 6) for x in sym_normal_part.tolist()],
            "symmetry_median_mm": round(float(sym_med_mm), 4),
            "symmetry_p95_mm": round(float(sym_p95_mm), 4),
            "confidence_masked_faces": int(confidence_masked_faces),
            "upper_band_faces": int(upper_lev_mask.sum()),
            "total_faces": n_faces,
            "upper_z_fraction": frac,
            "tilt_deg_removed": round(tilt_deg_removed, 3),
            "yaw_deg_removed": round(yaw_deg_removed, 3),
            "extents_canonical_mm": aligned_full.extents.tolist(),
            "export": export_meta,
        }
    )
