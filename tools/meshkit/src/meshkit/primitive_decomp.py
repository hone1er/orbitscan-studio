# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stage-1 RANSAC primitive decomposition and scan confidence / putty masking.

Extracts dominant planar facets, cylinders/cones, bilateral symmetry planes,
sharp dihedral creases, and pairwise analytic primitive intersection lines from
raw 3D scans so downstream CAD workflows build from crisp analytic intersections
instead of dense spline lofts. Also masks untrusted platter contact bands,
colored mounting putty/clay fixtures, and deep occluded concave cavities.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence
import json
import math
import os
import threading

import numpy as np
from PIL import Image
from scipy.optimize import minimize_scalar
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
import trimesh

from meshkit.io_utils import load_trimesh, raycast_first_hit, to_json_safe

__all__ = [
    "decompose_scan_primitives",
    "mask_scan_confidence",
]

_MAX_IMAGE_BYTES = 32 * 1024 * 1024
_MAX_SESSION_JSON_BYTES = 16 * 1024 * 1024
_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"})


# ---------------------------------------------------------------------------
# Security & atomic I/O helpers
# ---------------------------------------------------------------------------


def _reject_symlink(path: Path, label: str = "path") -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing symlinked {label}: {path.name}")


def _reject_symlink_ancestors(path: Path, label: str = "path") -> None:
    """Refuse symlinked parent or non-root ancestor directories BEFORE mkdir/resolve.

    Skips top-level OS root symlinks (e.g. macOS `/var -> private/var`, `/tmp -> private/tmp`
    where `len(parts) <= 2` on absolute paths) so standard temp paths remain valid.
    """
    parent = path.parent
    if parent != path and parent != Path("."):
        _reject_symlink(parent, label=f"{label} parent")
    for anc in path.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        _reject_symlink(anc, label=f"{label} ancestor")


def _load_session_json_safe(safe_session_dir: Path) -> dict[str, Any] | None:
    """Safely load `<session_dir>/session.json`, refusing symlinks, escapes, and files > 16 MiB."""
    raw_sj = safe_session_dir / "session.json"
    _reject_symlink(raw_sj, label="session.json")
    if not raw_sj.exists():
        return None
    sj_res = raw_sj.resolve()
    try:
        sj_res.relative_to(safe_session_dir)
    except ValueError as exc:
        raise ValueError("session.json escapes session_dir") from exc
    if not sj_res.is_file():
        return None
    st = sj_res.stat()
    if st.st_size > _MAX_SESSION_JSON_BYTES:
        raise ValueError(
            f"session.json exceeds maximum allowed size ({_MAX_SESSION_JSON_BYTES // (1024 * 1024)} MiB)"
        )
    loaded = json.loads(sj_res.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else None


def _validate_out_json_path(out_json: str | Path | None) -> Path | None:
    if out_json is None:
        return None
    raw = Path(out_json).expanduser()
    _reject_symlink(raw, label="out_json")
    _reject_symlink_ancestors(raw, label="out_json")
    parent = raw.parent
    parent.mkdir(parents=True, exist_ok=True)
    parent_res = parent.resolve()
    target_res = (parent_res / raw.name).resolve()
    try:
        target_res.relative_to(parent_res)
    except ValueError as exc:
        raise ValueError(f"out_json escapes parent directory: {raw.name}") from exc
    _reject_symlink(target_res, label="out_json")
    return target_res


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    _reject_symlink(tmp, label="temp json")
    tmp.write_text(json.dumps(to_json_safe(payload), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _normalize(v: np.ndarray, eps: float = 1e-12) -> np.ndarray | None:
    n = float(np.linalg.norm(v))
    if not math.isfinite(n) or n <= eps:
        return None
    return v / n


def _orthonormal_basis(axis: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return two unit vectors `(e1, e2)` orthogonal to unit `axis`."""
    a = np.asarray(axis, dtype=np.float64)
    ref = np.array([1.0, 0.0, 0.0], dtype=np.float64) if abs(float(a[0])) < 0.85 else np.array([0.0, 1.0, 0.0], dtype=np.float64)
    e1 = np.cross(a, ref)
    e1 /= max(float(np.linalg.norm(e1)), 1e-12)
    e2 = np.cross(a, e1)
    e2 /= max(float(np.linalg.norm(e2)), 1e-12)
    return e1, e2


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    if len(values) == 0:
        return 0.0
    order = np.argsort(values)
    v = values[order]
    w = np.maximum(weights[order], 0.0)
    tot = float(w.sum())
    if tot <= 0.0:
        return float(np.median(v))
    cdf = np.cumsum(w) / tot
    idx = int(np.searchsorted(cdf, 0.5))
    return float(v[min(idx, len(v) - 1)])


def _face_subset_bounds(mesh: trimesh.Trimesh, face_indices: np.ndarray) -> list[float]:
    verts = mesh.vertices[mesh.faces[face_indices].ravel()]
    lo = verts.min(axis=0)
    hi = verts.max(axis=0)
    return [
        round(float(lo[0]), 3),
        round(float(lo[1]), 3),
        round(float(lo[2]), 3),
        round(float(hi[0]), 3),
        round(float(hi[1]), 3),
        round(float(hi[2]), 3),
    ]


def _classify_plane_label(
    normal: np.ndarray,
    centroid: np.ndarray,
    mesh_bounds: np.ndarray,
) -> str:
    nx, ny, nz = float(normal[0]), float(normal[1]), float(normal[2])
    lo, hi = mesh_bounds[0], mesh_bounds[1]
    span = np.maximum(hi - lo, 1e-6)
    rel = (centroid - lo) / span
    if nz >= 0.85:
        return "top_plane" if rel[2] >= 0.65 else "top_step_plane"
    if nz <= -0.85:
        return "bottom_plane" if rel[2] <= 0.35 else "underside_plane"
    if ny <= -0.85:
        return "front_rim" if rel[1] <= 0.35 else "front_plane"
    if ny >= 0.85:
        return "rear_flat" if rel[1] >= 0.65 else "rear_plane"
    if abs(nx) >= 0.85:
        return "side_plane"
    if abs(nx) >= 0.40 and abs(ny) >= 0.40 and abs(nz) < 0.55:
        return "cheek_plane"
    return "angled_plane"


# ---------------------------------------------------------------------------
# Stage 1A: Primitive Extraction (Planes, Cylinders/Cones, Symmetry, Creases)
# ---------------------------------------------------------------------------


def _extract_planes(
    mesh: trimesh.Trimesh,
    centers: np.ndarray,
    normals: np.ndarray,
    areas: np.ndarray,
    total_area: float,
    diag: float,
    max_planes: int,
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Deterministic area-weighted normal-cluster + RANSAC plane extraction."""
    n_faces = len(centers)
    assigned = np.zeros(n_faces, dtype=bool)
    dist_tol = max(0.35, min(1.5, 0.006 * diag))
    cos_tol = math.cos(math.radians(14.0))
    rng = np.random.default_rng(104729)
    planes: list[dict[str, Any]] = []

    for _ in range(max(0, int(max_planes))):
        rem_idx = np.flatnonzero((~assigned) & (areas > 1e-12))
        if len(rem_idx) < 2:
            break
        rem_area = float(areas[rem_idx].sum())
        if rem_area / total_area < 0.025:
            break

        rem_c = centers[rem_idx]
        rem_n = normals[rem_idx]
        rem_a = areas[rem_idx]

        candidates: list[tuple[np.ndarray, float]] = []

        # 1) Deterministic quantized normal-sphere bins (top 14 by total area)
        q = np.rint(rem_n * 7.0).astype(np.int32)
        uniq_q, inv = np.unique(q, axis=0, return_inverse=True)
        bin_area = np.bincount(inv, weights=rem_a, minlength=len(uniq_q))
        top_bins = np.argsort(bin_area)[::-1][:14]
        for b in top_bins:
            bm = inv == b
            if float(rem_a[bm].sum()) < 0.015 * total_area:
                continue
            n_mean = _normalize(np.sum(rem_n[bm] * rem_a[bm, None], axis=0))
            if n_mean is None:
                continue
            d_med = _weighted_median(rem_c[bm] @ n_mean, rem_a[bm])
            candidates.append((n_mean, d_med))

        # 2) Deterministic area-weighted single-face RANSAC proposals
        probs = rem_a / max(float(rem_a.sum()), 1e-12)
        n_prop = min(48, len(rem_idx))
        picks = rng.choice(len(rem_idx), size=n_prop, replace=False, p=probs)
        for p_i in picks:
            n_p = _normalize(rem_n[p_i])
            if n_p is None:
                continue
            candidates.append((n_p, float(np.dot(n_p, rem_c[p_i]))))

        best_area = 0.0
        best_n: np.ndarray | None = None
        best_d = 0.0
        for cand_n, cand_d in candidates:
            dots = rem_n @ cand_n
            dists = np.abs((rem_c @ cand_n) - cand_d)
            inl = (dots >= cos_tol) & (dists <= dist_tol)
            a_sum = float(rem_a[inl].sum())
            if a_sum > best_area:
                best_area = a_sum
                best_n = cand_n
                best_d = cand_d

        if best_n is None or best_area < 0.025 * total_area:
            break

        # Area-weighted SVD refinement (2 passes)
        cur_n = best_n
        cur_d = best_d
        inl_local = np.empty(0, dtype=np.int64)
        for _ in range(2):
            dots = rem_n @ cur_n
            dists = np.abs((rem_c @ cur_n) - cur_d)
            inl_local = np.flatnonzero((dots >= cos_tol) & (dists <= dist_tol))
            if len(inl_local) < 2:
                break
            w = rem_a[inl_local]
            w_sum = float(w.sum())
            if w_sum <= 1e-12:
                break
            pts = rem_c[inl_local]
            mean_pt = np.sum(pts * w[:, None], axis=0) / w_sum
            mean_n = _normalize(np.sum(rem_n[inl_local] * w[:, None], axis=0))
            if len(inl_local) >= 3:
                centered = (pts - mean_pt) * np.sqrt(w)[:, None]
                _, svals, vh = np.linalg.svd(centered, full_matrices=False)
                # Use SVD normal when inliers span a real 2D area (not collinear centroids)
                if len(svals) == 3 and svals[1] > 1e-4 * max(svals[0], 1e-6):
                    svd_n = vh[-1]
                    if mean_n is not None and float(np.dot(svd_n, mean_n)) < 0.0:
                        svd_n = -svd_n
                    cand_ref = _normalize(svd_n)
                    if cand_ref is not None and (mean_n is None or float(np.dot(cand_ref, mean_n)) >= 0.90):
                        cur_n = cand_ref
                    elif mean_n is not None:
                        cur_n = mean_n
                elif mean_n is not None:
                    cur_n = mean_n
            elif mean_n is not None:
                cur_n = mean_n
            cur_d = float(np.dot(cur_n, mean_pt))

        if len(inl_local) < 2:
            break
        inl_global = rem_idx[inl_local]
        inl_area = float(areas[inl_global].sum())
        if inl_area < 0.025 * total_area:
            break

        # Final metrics on vertex-level residuals + normal coherence (rejects spherical caps on organic blobs)
        v_ids = np.unique(mesh.faces[inl_global].ravel())
        v_pts = mesh.vertices[v_ids]
        v_res = (v_pts @ cur_n) - cur_d
        rms = float(np.sqrt(np.mean(v_res * v_res))) if len(v_res) else 0.0
        n_dots_inl = normals[inl_global] @ cur_n
        tight_norm_frac = float(np.sum(areas[inl_global][n_dots_inl >= math.cos(math.radians(7.0))])) / max(inl_area, 1e-12)
        max_plane_rms = max(0.45, 0.005 * diag)
        if rms > max_plane_rms or tight_norm_frac < 0.72:
            # Retry once with tighter planar tolerance before rejecting curved patch
            tight = (np.abs((rem_c[inl_local] @ cur_n) - cur_d) <= 0.45 * dist_tol) & (
                (rem_n[inl_local] @ cur_n) >= math.cos(math.radians(7.0))
            )
            if int(np.sum(tight)) < 2:
                break
            inl_global = inl_global[tight]
            inl_area = float(areas[inl_global].sum())
            if inl_area < 0.025 * total_area:
                break
            v_ids = np.unique(mesh.faces[inl_global].ravel())
            v_res = (mesh.vertices[v_ids] @ cur_n) - cur_d
            rms = float(np.sqrt(np.mean(v_res * v_res))) if len(v_res) else 0.0
            if rms > max_plane_rms:
                break

        centroid = np.sum(centers[inl_global] * areas[inl_global, None], axis=0) / max(inl_area, 1e-12)
        cur_d = float(np.dot(cur_n, centroid))
        assigned[inl_global] = True

        planes.append(
            {
                "id": f"plane_{len(planes)}",
                "normal": [round(float(x), 6) for x in cur_n],
                "offset_mm": round(float(cur_d), 4),
                "centroid_mm": [round(float(x), 3) for x in centroid],
                "area_mm2": round(float(inl_area), 3),
                "area_fraction": round(float(inl_area / total_area), 4),
                "inlier_count": int(len(inl_global)),
                "residual_rms_mm": round(float(rms), 4),
                "bounds_mm": _face_subset_bounds(mesh, inl_global),
                "label": _classify_plane_label(cur_n, centroid, mesh.bounds),
            }
        )

    return planes, assigned


def _fit_axis_cylinder_or_cone(
    mesh: trimesh.Trimesh,
    rem_idx: np.ndarray,
    pts: np.ndarray,
    nrms: np.ndarray,
    weights: np.ndarray,
    axis: np.ndarray,
    rad_tol: float,
    diag: float,
) -> dict[str, Any] | None:
    """Fit a cylinder or tapered cone along candidate unit `axis` via normal-ray intersection + linear r(h)."""
    a = _normalize(axis)
    if a is None:
        return None
    # Canonicalize axis sign (prefer positive dominant coordinate)
    dom = int(np.argmax(np.abs(a)))
    if a[dom] < 0.0:
        a = -a

    s_vals = nrms @ a
    # Reject flat planes perpendicular to axis (|dot(n, a)| > 0.78 -> >51 deg cone half-angle)
    curved = np.abs(s_vals) <= 0.78
    if int(np.sum(curved)) < 10:
        return None

    # Dominant constant dot(n, a) ring (0 for cylinder, ±sin(alpha) for cone)
    s_curved = s_vals[curved]
    w_curved = weights[curved]
    s_med = _weighted_median(s_curved, w_curved)
    ring_mask = curved & (np.abs(s_vals - s_med) <= 0.14)
    if int(np.sum(ring_mask)) < 10:
        return None

    e1, e2 = _orthonormal_basis(a)
    p_r = pts[ring_mask]
    n_r = nrms[ring_mask]
    w_r = weights[ring_mask]

    u = p_r @ e1
    v = p_r @ e2
    h = p_r @ a
    nu = n_r @ e1
    nv = n_r @ e2
    n_rad_len = np.hypot(nu, nv)
    good_n = n_rad_len > 0.25
    if int(np.sum(good_n)) < 10:
        return None

    u = u[good_n]
    v = v[good_n]
    h = h[good_n]
    w_g = w_r[good_n]
    nru = nu[good_n] / n_rad_len[good_n]
    nrv = nv[good_n] / n_rad_len[good_n]

    # Exact 2D normal-ray intersection for axis center (u0, v0): works identically for cylinders AND cones!
    # Line equation: (-nrv) * u0 + (nru) * v0 = (-nrv) * u + (nru) * v
    sw = np.sqrt(np.maximum(w_g, 1e-12))
    A = np.column_stack([-nrv * sw, nru * sw])
    b = ((-nrv * u) + (nru * v)) * sw
    ata = A.T @ A
    if abs(float(np.linalg.det(ata))) < 1e-10:
        return None
    u0, v0 = np.linalg.solve(ata, A.T @ b)
    if not (math.isfinite(float(u0)) and math.isfinite(float(v0))):
        return None

    # Iterative trimmed refinement on ALL remaining faces
    all_u = pts @ e1
    all_v = pts @ e2
    all_h = pts @ a
    all_nu = nrms @ e1
    all_nv = nrms @ e2
    all_nlen = np.hypot(all_nu, all_nv)

    inl_idx = np.empty(0, dtype=np.int64)
    r0 = 0.0
    slope = 0.0
    h_ref = 0.0
    sign_outward = 1.0
    for _ in range(3):
        du = all_u - u0
        dv = all_v - v0
        rad = np.hypot(du, dv)
        # Check radial normal consistency (either all outward or all inward)
        rad_safe = np.maximum(rad, 1e-9)
        radial_dot = (du * all_nu + dv * all_nv) / (rad_safe * np.maximum(all_nlen, 1e-9))

        if len(inl_idx) == 0:
            # Bootstrap from initial ring
            ring_rad = np.hypot(u - u0, v - v0)
            h_ref = _weighted_median(h, w_g)
            dh_init = h - h_ref
            # Weighted linear regression r(h) = r0 + slope * (h - h_ref)
            X = np.column_stack([np.ones_like(dh_init) * sw, dh_init * sw])
            y = ring_rad * sw
            xtx = X.T @ X
            if abs(float(np.linalg.det(xtx))) > 1e-10:
                r0, slope = (float(val) for val in np.linalg.solve(xtx, X.T @ y))
            else:
                r0, slope = _weighted_median(ring_rad, w_g), 0.0
            # Expected normal dot with axis for cone slope m = dr/dh:
            # Outward surface f(r,h) = r - (r0 + m*(h-h_ref)) = 0 -> grad = (e_r - m*a) / sqrt(1 + m^2)
            r_dot_med = _weighted_median(radial_dot[ring_mask][good_n], w_g)
            sign_outward = 1.0 if r_dot_med >= 0.0 else -1.0

        slope = float(np.clip(slope, -1.0, 1.0))
        denom = math.hypot(1.0, slope)
        exp_radial = sign_outward / denom
        exp_axial = -sign_outward * slope / denom

        # Exact normal dot with expected cone/cylinder normal
        n_align = (radial_dot * (all_nlen * exp_radial)) + (s_vals * exp_axial)
        r_pred = r0 + slope * (all_h - h_ref)
        perp_err = np.abs(rad - r_pred) / denom

        cand_inl = np.flatnonzero((r_pred > 0.5) & (perp_err <= rad_tol) & (n_align >= math.cos(math.radians(18.0))))
        if len(cand_inl) < 10:
            return None
        inl_idx = cand_inl

        # Refine (u0, v0) from inlier normal rays
        wi = np.maximum(weights[inl_idx], 1e-12)
        swi = np.sqrt(wi)
        nli = np.maximum(all_nlen[inl_idx], 1e-9)
        nrui = all_nu[inl_idx] / nli
        nrvi = all_nv[inl_idx] / nli
        ui = all_u[inl_idx]
        vi = all_v[inl_idx]
        hi = all_h[inl_idx]
        Ai = np.column_stack([-nrvi * swi, nrui * swi])
        bi = ((-nrvi * ui) + (nrui * vi)) * swi
        atai = Ai.T @ Ai
        if abs(float(np.linalg.det(atai))) > 1e-10:
            u0_new, v0_new = np.linalg.solve(atai, Ai.T @ bi)
            if math.isfinite(float(u0_new)) and math.isfinite(float(v0_new)):
                u0, v0 = float(u0_new), float(v0_new)

        rad_i = np.hypot(ui - u0, vi - v0)
        h_ref = _weighted_median(hi, wi)
        dhi = hi - h_ref
        Xi = np.column_stack([np.ones_like(dhi) * swi, dhi * swi])
        yi = rad_i * swi
        xtxi = Xi.T @ Xi
        if abs(float(np.linalg.det(xtxi))) > 1e-10:
            r0, slope = (float(val) for val in np.linalg.solve(xtxi, Xi.T @ yi))
        else:
            r0, slope = _weighted_median(rad_i, wi), 0.0

    if len(inl_idx) < 10:
        return None

    hi = all_h[inl_idx]
    # Compute true axial extent from the vertices of inlier faces (not centroids, which shrink long triangles by 1/3)
    inl_global_tmp = rem_idx[inl_idx]
    inl_v_ids = np.unique(mesh.faces[inl_global_tmp].ravel())
    inl_v_h = mesh.vertices[inl_v_ids] @ a
    h_min = float(np.percentile(inl_v_h, 1))
    h_max = float(np.percentile(inl_v_h, 99))
    height = h_max - h_min
    if height < 1.5:
        return None

    # Require meaningful angular sweep (> 30 deg) so a flat strip isn't misclassified as a huge-radius cylinder
    ang = np.arctan2(all_v[inl_idx] - v0, all_u[inl_idx] - u0)
    ang_sorted = np.sort(ang)
    gaps = np.diff(np.concatenate([ang_sorted, [ang_sorted[0] + 2.0 * math.pi]]))
    arc_deg = math.degrees(2.0 * math.pi - float(np.max(gaps)))
    if arc_deg < 35.0:
        return None

    rad_i = np.hypot(all_u[inl_idx] - u0, all_v[inl_idx] - v0)
    wi = weights[inl_idx]
    # Meridian normal constancy: true cylinders/cones have constant dot(n, axis), whereas spheres/ellipsoids curve axially
    s_inl = s_vals[inl_idx]
    s_mean = float(np.average(s_inl, weights=wi))
    s_std = float(np.sqrt(np.average((s_inl - s_mean) ** 2, weights=wi)))
    if s_std > 0.075:
        return None

    denom_cone = math.hypot(1.0, slope)
    res_cone = np.abs(rad_i - (r0 + slope * (hi - h_ref))) / denom_cone
    rms_cone = float(np.sqrt(np.average(res_cone * res_cone, weights=wi)))

    r_cyl = float(np.average(rad_i, weights=wi))
    res_cyl = np.abs(rad_i - r_cyl)
    rms_cyl = float(np.sqrt(np.average(res_cyl * res_cyl, weights=wi)))

    half_angle_deg = math.degrees(math.atan(abs(slope)))
    if half_angle_deg < 2.0 or rms_cyl <= max(rms_cone * 1.25, 0.15):
        kind = "cylinder"
        half_angle_deg = 0.0
        r_bot = r_cyl
        r_top = r_cyl
        r_mid = r_cyl
        rms = rms_cyl
    elif half_angle_deg <= 45.0:
        kind = "cone"
        r_bot = float(r0 + slope * (h_min - h_ref))
        r_top = float(r0 + slope * (h_max - h_ref))
        if min(r_bot, r_top) < 0.2 or max(r_bot, r_top) > 4.0 * diag:
            return None
        r_mid = 0.5 * (r_bot + r_top)
        rms = rms_cone
    else:
        return None

    if r_mid < 1.0 or r_mid > 3.0 * diag or rms > max(0.55, 0.010 * diag):
        return None
    if height < 0.30 * r_mid:
        return None

    origin = (u0 * e1) + (v0 * e2) + (0.5 * (h_min + h_max) * a)
    return {
        "kind": kind,
        "axis": a,
        "origin_mm": origin,
        "radius_mm": r_mid,
        "radius_top_mm": r_top,
        "radius_bottom_mm": r_bot,
        "half_angle_deg": half_angle_deg,
        "height_mm": height,
        "h_min": h_min,
        "h_max": h_max,
        "inliers": inl_idx,
        "inlier_area": float(wi.sum()),
        "residual_rms_mm": rms,
    }


def _extract_cylinders_and_cones(
    mesh: trimesh.Trimesh,
    centers: np.ndarray,
    normals: np.ndarray,
    areas: np.ndarray,
    assigned_init: np.ndarray,
    total_area: float,
    diag: float,
    max_cylinders: int,
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Deterministic cylinder and cone fitting on non-planar faces."""
    assigned = assigned_init.copy()
    rad_tol = max(0.45, min(2.0, 0.012 * diag))
    rng = np.random.default_rng(209715)
    found: list[dict[str, Any]] = []

    for _ in range(max(0, int(max_cylinders))):
        rem_idx = np.flatnonzero((~assigned) & (areas > 1e-12))
        if len(rem_idx) < 12:
            break
        rem_area = float(areas[rem_idx].sum())
        if rem_area / total_area < 0.035:
            break

        rem_c = centers[rem_idx]
        rem_n = normals[rem_idx]
        rem_a = areas[rem_idx]

        # Build deterministic axis candidates: canonical XYZ + PCA axes + 3-normal triples (exact for both cylinders & cones!)
        axis_cands: list[np.ndarray] = [
            np.array([1.0, 0.0, 0.0]),
            np.array([0.0, 1.0, 0.0]),
            np.array([0.0, 0.0, 1.0]),
        ]
        # PCA axes of remaining centroids
        c_mean = np.average(rem_c, axis=0, weights=rem_a)
        _, _, vh_c = np.linalg.svd((rem_c - c_mean) * np.sqrt(rem_a)[:, None], full_matrices=False)
        for row in vh_c:
            n_row = _normalize(row)
            if n_row is not None:
                axis_cands.append(n_row)
        # Smallest singular vector of remaining normals (exact for cylinder)
        n_mean = np.average(rem_n, axis=0, weights=rem_a)
        _, _, vh_n = np.linalg.svd((rem_n - n_mean) * np.sqrt(rem_a)[:, None], full_matrices=False)
        for row in vh_n:
            n_row = _normalize(row)
            if n_row is not None:
                axis_cands.append(n_row)

        probs = rem_a / max(float(rem_a.sum()), 1e-12)
        n_triples = min(40, len(rem_idx) // 3)
        for _ in range(n_triples):
            tri = rng.choice(len(rem_idx), size=3, replace=False, p=probs)
            n0, n1, n2 = rem_n[tri[0]], rem_n[tri[1]], rem_n[tri[2]]
            a_cand = _normalize(np.cross(n1 - n0, n2 - n0))
            if a_cand is not None:
                axis_cands.append(a_cand)

        # Deduplicate near-parallel axis candidates (within ~4 deg)
        uniq_axes: list[np.ndarray] = []
        for ax in axis_cands:
            if all(abs(float(np.dot(ax, prev))) < 0.9975 for prev in uniq_axes):
                uniq_axes.append(ax)

        best_fit: dict[str, Any] | None = None
        best_score = 0.0
        for ax in uniq_axes:
            fit = _fit_axis_cylinder_or_cone(mesh, rem_idx, rem_c, rem_n, rem_a, ax, rad_tol=rad_tol, diag=diag)
            if fit is None:
                continue
            area_frac = fit["inlier_area"] / total_area
            if area_frac < 0.035:
                continue
            # Prefer high area coverage and tight RMS
            score = fit["inlier_area"] / (1.0 + fit["residual_rms_mm"])
            if score > best_score:
                best_score = score
                best_fit = fit

        if best_fit is None:
            break

        inl_global = rem_idx[best_fit["inliers"]]
        assigned[inl_global] = True
        prefix = "cone" if best_fit["kind"] == "cone" else "cylinder"
        found.append(
            {
                "id": f"{prefix}_{len(found)}",
                "kind": best_fit["kind"],
                "axis": [round(float(x), 6) for x in best_fit["axis"]],
                "origin_mm": [round(float(x), 3) for x in best_fit["origin_mm"]],
                "radius_mm": round(float(best_fit["radius_mm"]), 3),
                "radius_top_mm": round(float(best_fit["radius_top_mm"]), 3),
                "radius_bottom_mm": round(float(best_fit["radius_bottom_mm"]), 3),
                "half_angle_deg": round(float(best_fit["half_angle_deg"]), 3),
                "height_mm": round(float(best_fit["height_mm"]), 3),
                "area_fraction": round(float(best_fit["inlier_area"] / total_area), 4),
                "inlier_count": int(len(inl_global)),
                "residual_rms_mm": round(float(best_fit["residual_rms_mm"]), 4),
                "_h_min": best_fit["h_min"],
                "_h_max": best_fit["h_max"],
            }
        )

    return found, assigned


def _point_to_mesh_distances(pts: np.ndarray, mesh: trimesh.Trimesh, fallback_tree: cKDTree) -> np.ndarray:
    """Exact point-to-surface distances using libigl when available, falling back to KDTree."""
    try:
        import igl
    except ImportError:  # pragma: no cover
        igl = None
    if igl is not None and hasattr(igl, "point_mesh_squared_distance"):
        V = np.ascontiguousarray(mesh.vertices, dtype=np.float64)
        F = np.ascontiguousarray(mesh.faces, dtype=np.int64)
        P = np.ascontiguousarray(pts, dtype=np.float64)
        sqr_d, _, _ = igl.point_mesh_squared_distance(P, V, F)
        return np.sqrt(np.maximum(np.asarray(sqr_d, dtype=np.float64), 0.0))
    d, _ = fallback_tree.query(pts, workers=1)
    return np.asarray(d, dtype=np.float64)


def _detect_symmetry_plane(mesh: trimesh.Trimesh, diag: float) -> dict[str, Any]:
    """Detect the strongest bilateral mirror symmetry plane across canonical & PCA planes."""
    rng = np.random.default_rng(2026)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    tot = float(areas.sum())
    if len(mesh.faces) == 0 or tot <= 1e-12:
        return {"detected": False, "axis": "x", "normal": [1.0, 0.0, 0.0], "offset_mm": 0.0, "mirror_median_mm": None}

    n_pts = min(2000, max(300, len(mesh.faces) * 2))
    probs = areas / tot
    fidx = rng.choice(len(mesh.faces), size=n_pts, replace=True, p=probs)
    tris = mesh.triangles[fidx]
    r1 = np.sqrt(rng.random(n_pts))
    r2 = rng.random(n_pts)
    pts = (1.0 - r1)[:, None] * tris[:, 0] + (r1 * (1.0 - r2))[:, None] * tris[:, 1] + (r1 * r2)[:, None] * tris[:, 2]
    tree = cKDTree(pts)
    centroid = pts.mean(axis=0)

    candidates: list[tuple[str, np.ndarray]] = [
        ("x", np.array([1.0, 0.0, 0.0], dtype=np.float64)),
        ("y", np.array([0.0, 1.0, 0.0], dtype=np.float64)),
        ("z", np.array([0.0, 0.0, 1.0], dtype=np.float64)),
    ]
    _, _, vh = np.linalg.svd(pts - centroid, full_matrices=False)
    for row in vh:
        n_v = _normalize(row)
        if n_v is not None and all(abs(float(np.dot(n_v, prev))) < 0.99 for _, prev in candidates):
            candidates.append(("custom", n_v))

    best_med = float("inf")
    best_axis = "x"
    best_n = candidates[0][1]
    best_off = 0.0

    sub = pts[:: max(1, len(pts) // 500)]
    for ax_name, normal in candidates:
        proj = sub @ normal
        mid = float(0.5 * (proj.min() + proj.max()))
        span = max(float(proj.max() - proj.min()), 1.0)

        def _score_off(off: float, n_vec: np.ndarray = normal) -> float:
            signed = (sub @ n_vec) - off
            mirrored = sub - (2.0 * signed[:, None]) * n_vec[None, :]
            d = _point_to_mesh_distances(mirrored, mesh, tree)
            return float(np.median(d))

        res = minimize_scalar(_score_off, bounds=(mid - 0.12 * span, mid + 0.12 * span), method="bounded", options={"maxiter": 14})
        off_opt = float(res.x)
        # Evaluate on full sample set using exact point-to-surface mirror distance
        signed_full = (pts @ normal) - off_opt
        mirrored_full = pts - (2.0 * signed_full[:, None]) * normal[None, :]
        d_full = _point_to_mesh_distances(mirrored_full, mesh, tree)
        med = float(np.median(d_full))
        if med < best_med:
            best_med = med
            best_axis = ax_name
            best_n = normal
            best_off = off_opt

    # Canonicalize normal sign
    dom = int(np.argmax(np.abs(best_n)))
    if best_n[dom] < 0.0:
        best_n = -best_n
        best_off = -best_off

    detected = bool(best_med <= max(1.0, 0.015 * diag))
    return {
        "detected": detected,
        "axis": best_axis,
        "normal": [round(float(x), 6) for x in best_n],
        "offset_mm": round(float(best_off), 4),
        "mirror_median_mm": round(float(best_med), 4),
    }


def _extract_sharp_creases(
    mesh: trimesh.Trimesh,
    crease_angle_deg: float,
    max_segments: int = 64,
) -> list[dict[str, Any]]:
    """Extract sharp dihedral edges (`>= crease_angle_deg`) and merge collinear adjacent chains."""
    if len(mesh.faces) < 2 or len(mesh.face_adjacency_edges) == 0:
        return []
    angles_deg = np.degrees(np.asarray(mesh.face_adjacency_angles, dtype=np.float64))
    mask = np.isfinite(angles_deg) & (angles_deg >= float(crease_angle_deg))
    if not np.any(mask):
        return []

    edges = np.asarray(mesh.face_adjacency_edges[mask], dtype=np.int64)
    edge_ang = angles_deg[mask]
    verts = np.asarray(mesh.vertices, dtype=np.float64)

    # Build vertex -> incident sharp edge indices adjacency for fast collinear merging
    v_to_e: dict[int, list[int]] = {}
    for ei, (v0, v1) in enumerate(edges):
        v_to_e.setdefault(int(v0), []).append(ei)
        v_to_e.setdefault(int(v1), []).append(ei)

    used = np.zeros(len(edges), dtype=bool)
    collinear_cos = math.cos(math.radians(12.0))
    segments: list[dict[str, Any]] = []

    def _edge_dir(va: int, vb: int) -> np.ndarray | None:
        return _normalize(verts[vb] - verts[va])

    for start_e in range(len(edges)):
        if used[start_e]:
            continue
        used[start_e] = True
        a, b = int(edges[start_e, 0]), int(edges[start_e, 1])
        d_ref = _edge_dir(a, b)
        if d_ref is None:
            continue
        ang_acc = [float(edge_ang[start_e])]

        # Extend forward from b along +d_ref
        cur = b
        while True:
            extended = False
            for nxt_e in v_to_e.get(cur, ()):
                if used[nxt_e]:
                    continue
                u0, u1 = int(edges[nxt_e, 0]), int(edges[nxt_e, 1])
                other = u1 if u0 == cur else u0
                d_n = _edge_dir(cur, other)
                if d_n is not None and float(np.dot(d_n, d_ref)) >= collinear_cos:
                    used[nxt_e] = True
                    ang_acc.append(float(edge_ang[nxt_e]))
                    cur = other
                    extended = True
                    break
            if not extended:
                break
        end_b = cur

        # Extend backward from a along -d_ref
        cur = a
        while True:
            extended = False
            for nxt_e in v_to_e.get(cur, ()):
                if used[nxt_e]:
                    continue
                u0, u1 = int(edges[nxt_e, 0]), int(edges[nxt_e, 1])
                other = u1 if u0 == cur else u0
                d_n = _edge_dir(other, cur)
                if d_n is not None and float(np.dot(d_n, d_ref)) >= collinear_cos:
                    used[nxt_e] = True
                    ang_acc.append(float(edge_ang[nxt_e]))
                    cur = other
                    extended = True
                    break
            if not extended:
                break
        end_a = cur

        p0 = verts[end_a]
        p1 = verts[end_b]
        length = float(np.linalg.norm(p1 - p0))
        if length >= 0.5:
            segments.append(
                {
                    "p0_mm": [round(float(x), 3) for x in p0],
                    "p1_mm": [round(float(x), 3) for x in p1],
                    "length_mm": round(length, 3),
                    "dihedral_deg": round(float(np.mean(ang_acc)), 2),
                }
            )

    segments.sort(key=lambda item: item["length_mm"], reverse=True)
    return segments[:max_segments]


def _bounds_overlap_1d(lo1: float, hi1: float, lo2: float, hi2: float, pad: float) -> bool:
    return (lo1 - pad) <= (hi2 + pad) and (lo2 - pad) <= (hi1 + pad)


def _compute_primitive_intersections(
    planes: Sequence[dict[str, Any]],
    cyls: Sequence[dict[str, Any]],
    diag: float,
) -> list[dict[str, Any]]:
    """Compute analytic pairwise intersection lines/curves between extracted planes and cylinders/cones."""
    pad = max(3.0, 0.06 * diag)
    intersections: list[dict[str, Any]] = []

    # 1) Plane-Plane analytic intersection lines
    for i in range(len(planes)):
        pa = planes[i]
        na = np.asarray(pa["normal"], dtype=np.float64)
        da = float(pa["offset_mm"])
        ba = pa["bounds_mm"]
        ca = np.asarray(pa["centroid_mm"], dtype=np.float64)
        for j in range(i + 1, len(planes)):
            pb = planes[j]
            nb = np.asarray(pb["normal"], dtype=np.float64)
            db = float(pb["offset_mm"])
            bb = pb["bounds_mm"]
            cb = np.asarray(pb["centroid_mm"], dtype=np.float64)

            if not (
                _bounds_overlap_1d(ba[0], ba[3], bb[0], bb[3], pad)
                and _bounds_overlap_1d(ba[1], ba[4], bb[1], bb[4], pad)
                and _bounds_overlap_1d(ba[2], ba[5], bb[2], bb[5], pad)
            ):
                continue

            ldir = np.cross(na, nb)
            lnorm = float(np.linalg.norm(ldir))
            if lnorm < 0.15:
                continue
            ldir /= lnorm
            dom = int(np.argmax(np.abs(ldir)))
            if ldir[dom] < 0.0:
                ldir = -ldir

            mid = 0.5 * (ca + cb)
            M = np.vstack([na, nb, ldir])
            rhs = np.array([da, db, float(np.dot(ldir, mid))], dtype=np.float64)
            try:
                p_line = np.linalg.solve(M, rhs)
            except np.linalg.LinAlgError:
                continue

            # Project overlapping AABB corners onto intersection line to estimate span
            ov_lo = np.maximum([ba[0], ba[1], ba[2]], [bb[0], bb[1], bb[2]]) - pad
            ov_hi = np.minimum([ba[3], ba[4], ba[5]], [bb[3], bb[4], bb[5]]) + pad
            if np.any(ov_lo > ov_hi):
                continue
            # Check distance of line to overlap box center
            ov_center = 0.5 * (ov_lo + ov_hi)
            ov_half = 0.5 * (ov_hi - ov_lo)
            diff_c = ov_center - p_line
            perp_dist = float(np.linalg.norm(diff_c - np.dot(diff_c, ldir) * ldir))
            if perp_dist > float(np.linalg.norm(ov_half)) + pad:
                continue

            # Project 8 corners of overlap box onto ldir
            corners = np.array(
                [
                    [x, y, z]
                    for x in (ov_lo[0], ov_hi[0])
                    for y in (ov_lo[1], ov_hi[1])
                    for z in (ov_lo[2], ov_hi[2])
                ],
                dtype=np.float64,
            )
            ts = (corners - p_line) @ ldir
            span = max(0.0, float(ts.max() - ts.min()) - 2.0 * pad)
            if span < 0.5:
                span = float(max(0.5, min(diag, ts.max() - ts.min())))
            p_mid_line = p_line + (0.5 * (float(ts.min()) + float(ts.max()))) * ldir

            intersections.append(
                {
                    "a_id": pa["id"],
                    "b_id": pb["id"],
                    "kind": "plane_plane_line",
                    "line_point_mm": [round(float(x), 3) for x in p_mid_line],
                    "line_dir": [round(float(x), 6) for x in ldir],
                    "span_mm": round(float(span), 3),
                }
            )

    # 2) Plane - Cylinder/Cone analytic intersections
    for pa in planes:
        na = np.asarray(pa["normal"], dtype=np.float64)
        da = float(pa["offset_mm"])
        for cy in cyls:
            ax = np.asarray(cy["axis"], dtype=np.float64)
            orig = np.asarray(cy["origin_mm"], dtype=np.float64)
            dot_na = float(np.dot(na, ax))
            h_min = float(cy.get("_h_min", float(np.dot(orig, ax)) - 0.5 * float(cy["height_mm"])))
            h_max = float(cy.get("_h_max", float(np.dot(orig, ax)) + 0.5 * float(cy["height_mm"])))
            if abs(dot_na) >= 0.75:
                # Plane intersects axis at point P = orig + t * ax
                t = (da - float(np.dot(na, orig))) / dot_na
                p_hit = orig + t * ax
                h_hit = float(np.dot(p_hit, ax))
                if (h_min - pad) <= h_hit <= (h_max + pad):
                    frac = np.clip((h_hit - h_min) / max(h_max - h_min, 1e-6), 0.0, 1.0)
                    r_at = (1.0 - frac) * float(cy["radius_bottom_mm"]) + frac * float(cy["radius_top_mm"])
                    intersections.append(
                        {
                            "a_id": pa["id"],
                            "b_id": cy["id"],
                            "kind": f"plane_{cy['kind']}_circle",
                            "line_point_mm": [round(float(x), 3) for x in p_hit],
                            "line_dir": [round(float(x), 6) for x in ax],
                            "span_mm": round(float(2.0 * r_at), 3),
                        }
                    )
            elif abs(dot_na) <= 0.35:
                # Plane roughly parallel to axis: check radial distance to axis <= radius + pad
                signed_d = float(np.dot(na, orig)) - da
                r_max = max(float(cy["radius_top_mm"]), float(cy["radius_bottom_mm"]))
                if abs(signed_d) <= r_max + pad:
                    p_hit = orig - signed_d * na
                    intersections.append(
                        {
                            "a_id": pa["id"],
                            "b_id": cy["id"],
                            "kind": f"plane_{cy['kind']}_seam",
                            "line_point_mm": [round(float(x), 3) for x in p_hit],
                            "line_dir": [round(float(x), 6) for x in ax],
                            "span_mm": round(float(cy["height_mm"]), 3),
                        }
                    )

    intersections.sort(key=lambda item: item["span_mm"], reverse=True)
    return intersections[:48]


def _recommend_strategy(
    planes: Sequence[dict[str, Any]],
    cyls: Sequence[dict[str, Any]],
    intersections: Sequence[dict[str, Any]],
    coverage_fraction: float,
) -> tuple[str, str]:
    plane_area_frac = sum(float(p["area_fraction"]) for p in planes)
    cyl_area_frac = sum(float(c["area_fraction"]) for c in cyls)
    if coverage_fraction >= 0.70 and (len(cyls) == 0 or (plane_area_frac >= 0.65 and cyl_area_frac < 0.25)):
        return (
            "prismatic_boolean",
            (
                f"{coverage_fraction * 100:.1f}% of surface area is captured by {len(planes)} crisp planes "
                f"and {len(cyls)} analytic cylinder/cone primitives; build directly from datum extrusions and booleans."
            ),
        )
    if coverage_fraction >= 0.50 and (len(cyls) >= 1 and (len(planes) >= 2 or len(intersections) >= 1)):
        return (
            "primitive_intersection_shell",
            (
                f"{coverage_fraction * 100:.1f}% analytic coverage ({len(planes)} planes + {len(cyls)} cylinders/cones, "
                f"{len(intersections)} crisp intersections); construct analytic revolve/cone/cylinder shell trimmed by "
                "datum planes instead of multi-station spline lofting."
            ),
        )
    if coverage_fraction >= 0.30:
        return (
            "hybrid_ruled_loft",
            (
                f"{coverage_fraction * 100:.1f}% analytic coverage ({len(planes)} planes + {len(cyls)} cylinders/cones); "
                "anchor datum faces/axes analytically and bridge remaining sculptural transitions with ruled/guide lofts."
            ),
        )
    return (
        "organic_nurbs_loft",
        (
            f"Only {coverage_fraction * 100:.1f}% of surface fits analytic primitives; "
            "use clean multi-station smooth NURBS/profile lofting guided by bilateral symmetry and crease lines."
        ),
    )


def decompose_scan_primitives(
    mesh_path: str | Path,
    *,
    out_json: str | Path | None = None,
    max_planes: int = 8,
    max_cylinders: int = 4,
    crease_angle_deg: float = 28.0,
) -> dict[str, Any]:
    """Decompose a scanned triangle mesh into analytic planes, cylinders/cones, symmetry, creases, and intersections."""
    raw_mesh_p = Path(mesh_path).expanduser()
    _reject_symlink(raw_mesh_p, label="mesh_path")
    _reject_symlink_ancestors(raw_mesh_p, label="mesh_path")
    mesh_res = raw_mesh_p.resolve()
    if not mesh_res.is_file():
        raise FileNotFoundError(f"Mesh file not found: {raw_mesh_p.name}")

    safe_out = _validate_out_json_path(out_json)

    mesh = load_trimesh(mesh_res, process=False, merge_vertices=True)
    if len(mesh.faces) == 0 or len(mesh.vertices) == 0:
        raise ValueError(f"Mesh contains no geometry: {raw_mesh_p.name}")

    centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total_area = max(float(areas.sum()), 1e-12)
    diag = max(float(np.linalg.norm(mesh.extents)), 1e-3)

    planes, assigned = _extract_planes(
        mesh,
        centers,
        normals,
        areas,
        total_area,
        diag,
        max_planes=max(0, min(32, int(max_planes))),
    )
    cyls_raw, assigned = _extract_cylinders_and_cones(
        mesh,
        centers,
        normals,
        areas,
        assigned,
        total_area,
        diag,
        max_cylinders=max(0, min(16, int(max_cylinders))),
    )
    intersections = _compute_primitive_intersections(planes, cyls_raw, diag)
    # Strip internal _h_min/_h_max keys after intersection computation
    cyls = [{k: v for k, v in c.items() if not k.startswith("_")} for c in cyls_raw]

    symmetry = _detect_symmetry_plane(mesh, diag)
    creases = _extract_sharp_creases(mesh, crease_angle_deg=float(crease_angle_deg))

    coverage = min(1.0, max(0.0, float(areas[assigned].sum()) / total_area))
    strategy, rationale = _recommend_strategy(planes, cyls, intersections, coverage)

    result: dict[str, Any] = {
        "ok": True,
        "mesh_path": str(mesh_res),
        "extents_mm": [round(float(x), 3) for x in mesh.extents],
        "out_json": str(safe_out) if safe_out is not None else None,
        "planes": planes,
        "cylinders_and_cones": cyls,
        "symmetry_plane": symmetry,
        "sharp_creases": creases,
        "primitive_intersections": intersections,
        "primitive_coverage_fraction": round(coverage, 4),
        "recommended_strategy": strategy,
        "strategy_rationale": rationale,
    }
    if safe_out is not None:
        _atomic_write_json(safe_out, result)
    return to_json_safe(result)


# ---------------------------------------------------------------------------
# Stage 1B: Scan Confidence, Putty/Fixture & Occluded Cavity Masking
# ---------------------------------------------------------------------------


def _rgb_to_hsv_np(rgb_u8: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized RGB (0..255) -> (H_deg [0..360), S [0..1], V [0..1])."""
    rgb = np.asarray(rgb_u8, dtype=np.float64) / 255.0
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin

    h = np.zeros_like(cmax)
    nz = delta > 1e-6
    r_max = nz & (cmax == r)
    g_max = nz & (cmax == g) & (~r_max)
    b_max = nz & (~r_max) & (~g_max)
    h[r_max] = (60.0 * (((g[r_max] - b[r_max]) / delta[r_max]) % 6.0))
    h[g_max] = (60.0 * (((b[g_max] - r[g_max]) / delta[g_max]) + 2.0))
    h[b_max] = (60.0 * (((r[b_max] - g[b_max]) / delta[b_max]) + 4.0))

    s = np.where(cmax > 1e-6, delta / np.maximum(cmax, 1e-6), 0.0)
    return h, s, cmax


def _extract_mesh_face_rgb(mesh_unwelded: trimesh.Trimesh) -> np.ndarray | None:
    """Extract per-face RGB (F, 3) uint8 from ColorVisuals or TextureVisuals when non-uniform."""
    vis = getattr(mesh_unwelded, "visual", None)
    n_faces = len(mesh_unwelded.faces)
    if vis is None or n_faces == 0:
        return None

    rgb: np.ndarray | None = None
    kind = getattr(vis, "kind", None)
    if kind == "face":
        fc = getattr(vis, "face_colors", None)
        if fc is not None and len(fc) == n_faces:
            rgb = np.asarray(fc[:, :3], dtype=np.uint8)
    elif kind == "vertex":
        vc = getattr(vis, "vertex_colors", None)
        if vc is not None and len(vc) == len(mesh_unwelded.vertices):
            rgb = np.rint(np.asarray(vc[mesh_unwelded.faces, :3], dtype=np.float64).mean(axis=1)).astype(np.uint8)
    elif kind == "texture":
        uv = getattr(vis, "uv", None)
        mat = getattr(vis, "material", None)
        img = getattr(mat, "image", None) if mat is not None else None
        if uv is not None and img is not None and len(uv) == len(mesh_unwelded.vertices):
            try:
                arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
                h, w, _ = arr.shape
                if h > 0 and w > 0:
                    f_uv = np.asarray(uv[mesh_unwelded.faces], dtype=np.float64).mean(axis=1)
                    px = np.clip(np.rint(np.mod(f_uv[:, 0], 1.0) * (w - 1)).astype(np.int64), 0, w - 1)
                    py = np.clip(np.rint((1.0 - np.mod(f_uv[:, 1], 1.0)) * (h - 1)).astype(np.int64), 0, h - 1)
                    rgb = arr[py, px]
            except Exception:
                rgb = None

    if rgb is None or len(rgb) != n_faces:
        return None
    if float(np.std(rgb)) < 2.0:
        return None
    return rgb


def _project_session_photo_rgb(
    centers: np.ndarray,
    normals: np.ndarray,
    session_dir: Path,
    session_data: dict[str, Any],
    canonical_transform_4x4: Sequence[Sequence[float]] | None,
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Project face centroids into calibrated session photos (if K/R/t present) -> (rgb_u8, valid_mask)."""
    frames_dir = session_dir / "frames"
    if frames_dir.is_symlink() or not frames_dir.is_dir():
        return None, None
    frames_res = frames_dir.resolve()
    frames = session_data.get("frames")
    if not isinstance(frames, list) or not frames:
        return None, None

    # Map canonical coordinates back to raw scan world coordinates if canonical_transform_4x4 was applied
    pts_world = centers
    nrm_world = normals
    if canonical_transform_4x4 is not None:
        try:
            tf = np.asarray(canonical_transform_4x4, dtype=np.float64)
            if tf.shape == (4, 4) and np.all(np.isfinite(tf)):
                tf_inv = np.linalg.inv(tf)
                pts_world = (centers @ tf_inv[:3, :3].T) + tf_inv[:3, 3]
                nrm_world = normals @ tf_inv[:3, :3].T
                nlen = np.linalg.norm(nrm_world, axis=1, keepdims=True)
                nrm_world = np.divide(nrm_world, np.maximum(nlen, 1e-12))
        except Exception:
            pass

    n_faces = len(centers)
    rgb_accum = np.zeros((n_faces, 3), dtype=np.float64)
    w_accum = np.zeros(n_faces, dtype=np.float64)
    used_photos = 0

    for frame in frames:
        if used_photos >= 8 or not isinstance(frame, dict):
            break
        fname = frame.get("filename")
        if (
            not isinstance(fname, str)
            or not fname
            or "/" in fname
            or "\\" in fname
            or fname.startswith(".")
            or Path(fname).name != fname
        ):
            continue
        p_raw = frames_res / fname
        if p_raw.suffix.lower() not in _PHOTO_EXTS or p_raw.is_symlink() or not p_raw.is_file():
            continue
        p_res = p_raw.resolve()
        try:
            p_res.relative_to(frames_res)
        except ValueError:
            continue
        if p_res.stat().st_size > _MAX_IMAGE_BYTES:
            continue

        analysis = frame.get("analysis") if isinstance(frame.get("analysis"), dict) else {}
        pose = analysis.get("pose") if isinstance(analysis.get("pose"), dict) else {}
        k_raw = pose.get("K") or frame.get("K")
        t4_raw = (
            pose.get("T_mat_to_cam")
            or pose.get("T_world_to_cam")
            or frame.get("T_mat_to_cam")
            or frame.get("T_world_to_cam")
        )
        r_raw = pose.get("R_world_to_cam") or frame.get("R_world_to_cam")
        t_raw = pose.get("t_world_to_cam_mm") or frame.get("t_world_to_cam_mm")
        if k_raw is None:
            continue
        try:
            K = np.asarray(k_raw, dtype=np.float64)
            if K.shape != (3, 3) or not np.all(np.isfinite(K)):
                continue
            if t4_raw is not None:
                T_mat = np.asarray(t4_raw, dtype=np.float64)
                if T_mat.shape != (4, 4) or not np.all(np.isfinite(T_mat)):
                    continue
                R = T_mat[:3, :3]
                t = T_mat[:3, 3]
            elif r_raw is not None and t_raw is not None:
                R = np.asarray(r_raw, dtype=np.float64)
                t = np.asarray(t_raw, dtype=np.float64).reshape(3)
                if R.shape != (3, 3) or not (np.all(np.isfinite(R)) and np.all(np.isfinite(t))):
                    continue
            else:
                continue
        except (TypeError, ValueError):
            continue

        try:
            with Image.open(p_res) as im:
                arr = np.asarray(im.convert("RGB"), dtype=np.uint8)
        except Exception:
            continue
        h_img, w_img, _ = arr.shape
        if h_img < 8 or w_img < 8:
            continue

        # Rescale K if stored pose image_size [orig_w, orig_h] differs from decoded photo dims
        img_size_raw = pose.get("image_size") or frame.get("image_size")
        if isinstance(img_size_raw, (list, tuple)) and len(img_size_raw) == 2:
            if not (isinstance(img_size_raw[0], bool) or isinstance(img_size_raw[1], bool)):
                try:
                    orig_w, orig_h = float(img_size_raw[0]), float(img_size_raw[1])
                    if math.isfinite(orig_w) and math.isfinite(orig_h) and orig_w > 0.0 and orig_h > 0.0:
                        if abs(orig_w - w_img) > 0.5 or abs(orig_h - h_img) > 0.5:
                            sx = float(w_img) / orig_w
                            sy = float(h_img) / orig_h
                            K = K.copy()
                            K[0, 0] *= sx
                            K[0, 2] *= sx
                            K[1, 1] *= sy
                            K[1, 2] *= sy
                except (TypeError, ValueError):
                    pass

        x_cam = (pts_world @ R.T) + t[None, :]
        n_cam = nrm_world @ R.T
        z_cam = x_cam[:, 2]
        # Front-facing faces in OpenCV cam (+Z forward, visible normal faces -Z toward camera)
        front = (z_cam > 5.0) & (n_cam[:, 2] < -0.25)
        if not np.any(front):
            continue

        idx_f = np.flatnonzero(front)
        xc = x_cam[idx_f]
        u = K[0, 0] * (xc[:, 0] / xc[:, 2]) + K[0, 2]
        v = K[1, 1] * (xc[:, 1] / xc[:, 2]) + K[1, 2]
        in_img = (u >= 0.0) & (u < w_img - 1) & (v >= 0.0) & (v < h_img - 1)
        if not np.any(in_img):
            continue

        idx_v = idx_f[in_img]
        px = np.rint(u[in_img]).astype(np.int64)
        py = np.rint(v[in_img]).astype(np.int64)
        cos_w = np.clip(-n_cam[idx_v, 2], 0.1, 1.0)
        rgb_accum[idx_v] += arr[py, px].astype(np.float64) * cos_w[:, None]
        w_accum[idx_v] += cos_w
        used_photos += 1

    valid = w_accum > 0.0
    if not np.any(valid):
        return None, None
    out_rgb = np.zeros((n_faces, 3), dtype=np.uint8)
    out_rgb[valid] = np.clip(np.rint(rgb_accum[valid] / w_accum[valid, None]), 0, 255).astype(np.uint8)
    return out_rgb, valid


def _cluster_face_mask(mesh: trimesh.Trimesh, mask: np.ndarray) -> list[np.ndarray]:
    """Split a boolean face mask into edge-connected face-index clusters."""
    sel = np.flatnonzero(mask)
    if len(sel) == 0:
        return []
    n_faces = len(mesh.faces)
    adj = np.asarray(mesh.face_adjacency, dtype=np.int64)
    if len(adj) == 0:
        return [sel]
    both = mask[adj[:, 0]] & mask[adj[:, 1]]
    if not np.any(both):
        return [sel]

    # Map global face indices to compact 0..len(sel)-1
    local_map = np.full(n_faces, -1, dtype=np.int64)
    local_map[sel] = np.arange(len(sel), dtype=np.int64)
    e0 = local_map[adj[both, 0]]
    e1 = local_map[adj[both, 1]]
    graph = coo_matrix((np.ones(len(e0), dtype=np.int8), (e0, e1)), shape=(len(sel), len(sel)))
    n_comp, labels = connected_components(graph, directed=False)
    clusters = [sel[labels == c] for c in range(n_comp)]
    clusters.sort(key=len, reverse=True)
    return clusters


def _detect_fixture_putty_zones(
    mesh_geo: trimesh.Trimesh,
    face_rgb: np.ndarray,
    valid_color_mask: np.ndarray,
    centers: np.ndarray,
    areas: np.ndarray,
    total_area: float,
    z_min: float,
    height: float,
    platter_band_mm: float,
    source_label: str,
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Detect high-chroma mounting putty/clay/tape hue-outlier clusters via HSV analysis."""
    n_faces = len(centers)
    putty_mask = np.zeros(n_faces, dtype=bool)
    zones: list[dict[str, Any]] = []

    h_deg, sat, val = _rgb_to_hsv_np(face_rgb)

    # Dominant part albedo from upper bulk (above platter contact band)
    bulk = valid_color_mask & (centers[:, 2] > z_min + max(platter_band_mm, 0.15 * height))
    if int(np.sum(bulk)) < 10:
        bulk = valid_color_mask
    if int(np.sum(bulk)) < 4:
        return zones, putty_mask

    med_s = _weighted_median(sat[bulk], areas[bulk])

    if med_s < 0.25:
        # Predominantly dark / neutral / achromatic part -> high-chroma colored blobs are fixture putty/tape
        raw_out = valid_color_mask & (sat >= 0.42) & (val >= 0.18)
    else:
        # Colored part -> circular dominant hue + wide hue deviation
        rad_h = np.radians(h_deg[bulk])
        w_b = areas[bulk] * np.maximum(sat[bulk], 0.05)
        dom_h = math.degrees(math.atan2(float(np.sum(w_b * np.sin(rad_h))), float(np.sum(w_b * np.cos(rad_h))))) % 360.0
        hue_diff = np.abs(((h_deg - dom_h + 180.0) % 360.0) - 180.0)
        raw_out = valid_color_mask & (sat >= 0.40) & (val >= 0.18) & (hue_diff >= 55.0)

    if not np.any(raw_out):
        return zones, putty_mask

    for cluster in _cluster_face_mask(mesh_geo, raw_out):
        c_area_frac = float(areas[cluster].sum()) / total_area
        c_face_frac = float(len(cluster)) / max(n_faces, 1)
        if len(cluster) < 4 or c_area_frac < 0.004 or c_area_frac > 0.35:
            continue
        putty_mask[cluster] = True
        mean_h = float(np.median(h_deg[cluster]))
        mean_s = float(np.median(sat[cluster]))
        near_bottom = float(np.min(centers[cluster, 2])) <= z_min + max(12.0, 0.25 * height)
        loc_note = " near bottom contact" if near_bottom else ""
        zones.append(
            {
                "kind": "fixture_putty",
                "bounds_mm": _face_subset_bounds(mesh_geo, cluster),
                "face_fraction": round(c_face_frac, 4),
                "reason": (
                    f"High-chroma HSV outlier ({source_label}, H={mean_h:.0f} deg, S={mean_s:.2f}, "
                    f"part median S={med_s:.2f}){loc_note} indicating mounting putty/clay/tape contamination."
                ),
            }
        )

    return zones, putty_mask


def _compute_hemisphere_occlusion(
    mesh: trimesh.Trimesh,
    centers: np.ndarray,
    normals: np.ndarray,
    diag: float,
) -> np.ndarray:
    """Compute per-face upper-hemisphere self-occlusion ratio `[0, 1]` using bounded-memory libigl AABB raycasting."""
    n_faces = len(centers)
    if n_faces == 0:
        return np.empty(0, dtype=np.float64)

    max_sample = 3500
    if n_faces <= max_sample:
        sample_idx = np.arange(n_faces, dtype=np.int64)
    else:
        sample_idx = np.linspace(0, n_faces - 1, max_sample, dtype=np.int64)

    sc = centers[sample_idx]
    sn = normals[sample_idx]
    sn_len = np.linalg.norm(sn, axis=1, keepdims=True)
    sn = np.divide(sn, np.maximum(sn_len, 1e-12))

    # Build vectorized orthonormal frames (e1, e2, sn) for every sampled face
    use_y = np.abs(sn[:, 0]) > 0.85
    ref = np.zeros_like(sn)
    ref[~use_y, 0] = 1.0
    ref[use_y, 1] = 1.0
    e1 = np.cross(sn, ref)
    e1 /= np.maximum(np.linalg.norm(e1, axis=1, keepdims=True), 1e-12)
    e2 = np.cross(sn, e1)

    # 9 deterministic upper-hemisphere directions (1 normal + 4 at 30 deg + 4 at 58 deg)
    ray_specs: list[tuple[float, float, float]] = [(0.0, 0.0, 1.0)]
    for polar_deg, az_off in ((30.0, 0.0), (58.0, 45.0)):
        sp = math.sin(math.radians(polar_deg))
        cp = math.cos(math.radians(polar_deg))
        for k in range(4):
            az = math.radians(az_off + k * 90.0)
            ray_specs.append((sp * math.cos(az), sp * math.sin(az), cp))

    n_rays_per = len(ray_specs)
    eps = max(0.05, 1.5e-3 * diag)
    max_dist = 0.90 * diag

    origins = np.repeat(sc + eps * sn, n_rays_per, axis=0)
    dirs = np.empty_like(origins)
    for k, (cu, cv, cw) in enumerate(ray_specs):
        dirs[k::n_rays_per] = cu * e1 + cv * e2 + cw * sn

    hit_ray, _, hit_loc = raycast_first_hit(mesh, origins, dirs)
    occ_counts = np.zeros(len(sample_idx), dtype=np.float64)
    if len(hit_ray) > 0:
        hit_dist = np.linalg.norm(hit_loc - origins[hit_ray], axis=1)
        valid_hit = (hit_dist > 2.0 * eps) & (hit_dist < max_dist)
        if np.any(valid_hit):
            face_local = hit_ray[valid_hit] // n_rays_per
            np.add.at(occ_counts, face_local, 1.0)

    sample_occ = occ_counts / float(n_rays_per)
    if n_faces <= max_sample:
        return sample_occ

    # Propagate smoothly to all faces via nearest sampled face centroid
    tree = cKDTree(sc)
    _, nn = tree.query(centers, workers=1)
    return sample_occ[nn]


def mask_scan_confidence(
    mesh_path: str | Path,
    *,
    session_dir: str | Path | None = None,
    session_data: dict[str, Any] | None = None,
    canonical_transform_4x4: Sequence[Sequence[float]] | None = None,
    out_json: str | Path | None = None,
    platter_band_mm: float = 3.0,
) -> dict[str, Any]:
    """Identify untrusted scan zones: platter contact band, colored fixture putty, and occluded concave cavities."""
    raw_mesh_p = Path(mesh_path).expanduser()
    _reject_symlink(raw_mesh_p, label="mesh_path")
    _reject_symlink_ancestors(raw_mesh_p, label="mesh_path")
    mesh_res = raw_mesh_p.resolve()
    if not mesh_res.is_file():
        raise FileNotFoundError(f"Mesh file not found: {raw_mesh_p.name}")

    safe_session_dir: Path | None = None
    if session_dir is not None:
        raw_sd = Path(session_dir).expanduser()
        _reject_symlink(raw_sd, label="session_dir")
        _reject_symlink_ancestors(raw_sd, label="session_dir")
        safe_session_dir = raw_sd.resolve()

    effective_session_data = session_data
    if safe_session_dir is not None and effective_session_data is None:
        effective_session_data = _load_session_json_safe(safe_session_dir)

    safe_out = _validate_out_json_path(out_json)

    band_mm = float(platter_band_mm)
    if not math.isfinite(band_mm) or band_mm < 0.0:
        raise ValueError(f"platter_band_mm must be finite and >= 0 (got {platter_band_mm})")

    # Load unwelded first to preserve vertex/face/UV colors, then weld topology for adjacency & raycasting
    mesh_raw = load_trimesh(mesh_res, process=False, merge_vertices=False)
    mesh_geo = load_trimesh(mesh_res, process=False, merge_vertices=True)
    if len(mesh_geo.faces) == 0 or len(mesh_geo.vertices) == 0:
        raise ValueError(f"Mesh contains no geometry: {raw_mesh_p.name}")

    n_faces = len(mesh_geo.faces)
    centers = np.asarray(mesh_geo.triangles_center, dtype=np.float64)
    normals = np.asarray(mesh_geo.face_normals, dtype=np.float64)
    areas = np.asarray(mesh_geo.area_faces, dtype=np.float64)
    total_area = max(float(areas.sum()), 1e-12)
    z_min = float(mesh_geo.bounds[0, 2])
    height = max(float(mesh_geo.extents[2]), 1e-3)
    diag = max(float(np.linalg.norm(mesh_geo.extents)), 1e-3)

    untrusted_zones: list[dict[str, Any]] = []
    untrusted_mask = np.zeros(n_faces, dtype=bool)

    # 1) Platter contact band
    if band_mm > 0.0:
        platter_mask = centers[:, 2] <= (z_min + band_mm)
        if np.any(platter_mask):
            p_idx = np.flatnonzero(platter_mask)
            untrusted_mask |= platter_mask
            untrusted_zones.append(
                {
                    "kind": "platter_contact",
                    "bounds_mm": _face_subset_bounds(mesh_geo, p_idx),
                    "face_fraction": round(float(len(p_idx)) / n_faces, 4),
                    "reason": f"Faces within {band_mm:.1f} mm of platter contact plane (z_min={z_min:.2f} mm).",
                }
            )

    # 2) Fixture putty / clay / tape detection (mesh vertex/face/UV colors OR calibrated session photos)
    face_rgb: np.ndarray | None = None
    valid_rgb_mask = np.zeros(n_faces, dtype=bool)
    color_source = "mesh_color"
    if len(mesh_raw.faces) == n_faces:
        mesh_rgb = _extract_mesh_face_rgb(mesh_raw)
        if mesh_rgb is not None:
            face_rgb = mesh_rgb
            valid_rgb_mask = np.ones(n_faces, dtype=bool)

    photo_rgb: np.ndarray | None = None
    photo_valid: np.ndarray | None = None
    if safe_session_dir is not None and isinstance(effective_session_data, dict):
        photo_rgb, photo_valid = _project_session_photo_rgb(
            centers, normals, safe_session_dir, effective_session_data, canonical_transform_4x4
        )
        if face_rgb is None and photo_rgb is not None and photo_valid is not None:
            face_rgb = photo_rgb
            valid_rgb_mask = photo_valid
            color_source = "session_photos"

    fixture_detected = False
    if face_rgb is not None and np.any(valid_rgb_mask):
        putty_zones, putty_mask = _detect_fixture_putty_zones(
            mesh_geo,
            face_rgb,
            valid_rgb_mask,
            centers,
            areas,
            total_area,
            z_min=z_min,
            height=height,
            platter_band_mm=band_mm,
            source_label=color_source,
        )
        if putty_zones:
            fixture_detected = True
            untrusted_mask |= putty_mask
            untrusted_zones.extend(putty_zones)

    # 3) Deep concave occluded cavity / low-visibility interior detection
    ao_occ = _compute_hemisphere_occlusion(mesh_geo, centers, normals, diag)
    low_vis_mask = ao_occ >= 0.65

    # Augment with dark low-luma pixels from calibrated photos when combined with moderate occlusion
    if photo_rgb is not None and photo_valid is not None:
        _, _, photo_v = _rgb_to_hsv_np(photo_rgb)
        low_vis_mask |= photo_valid & (photo_v < 0.14) & (ao_occ >= 0.45)

    # Exclude faces already tagged as platter contact or putty
    cavity_cand = low_vis_mask & (~untrusted_mask)
    occluded_cavity_detected = False
    cavity_face_frac_total = 0.0

    for cluster in _cluster_face_mask(mesh_geo, cavity_cand):
        c_face_frac = float(len(cluster)) / n_faces
        c_area_frac = float(areas[cluster].sum()) / total_area
        if len(cluster) < 6 or (c_face_frac < 0.025 and c_area_frac < 0.025):
            continue
        occluded_cavity_detected = True
        cavity_face_frac_total += c_face_frac
        untrusted_mask[cluster] = True
        mean_occ = float(np.mean(ao_occ[cluster]))
        untrusted_zones.append(
            {
                "kind": "occluded_cavity",
                "bounds_mm": _face_subset_bounds(mesh_geo, cluster),
                "face_fraction": round(c_face_frac, 4),
                "reason": (
                    f"Deep concave interior self-occlusion (mean hemisphere occlusion {mean_occ * 100:.0f}%); "
                    "photogrammetry wall thickness in this cavity is unreliable."
                ),
            }
        )

    wall_thickness_readable = not (occluded_cavity_detected and cavity_face_frac_total >= 0.08)
    trusted_face_fraction = round(float(np.mean(~untrusted_mask)), 4)
    recommended_ignore_boxes = [z["bounds_mm"] for z in untrusted_zones]

    parts_summary = [f"trusted={trusted_face_fraction * 100:.1f}%"]
    if fixture_detected:
        parts_summary.append("fixture_putty=DETECTED")
    if occluded_cavity_detected:
        parts_summary.append(
            f"occluded_cavity=DETECTED ({cavity_face_frac_total * 100:.1f}% faces, wall_thickness_readable={wall_thickness_readable})"
        )
    if not fixture_detected and not occluded_cavity_detected:
        parts_summary.append("no fixture putty or deep cavity occlusion detected")

    result: dict[str, Any] = {
        "ok": True,
        "mesh_path": str(mesh_res),
        "trusted_face_fraction": trusted_face_fraction,
        "wall_thickness_readable": bool(wall_thickness_readable),
        "untrusted_zones": untrusted_zones,
        "recommended_ignore_boxes_mm": recommended_ignore_boxes,
        "fixture_detected": bool(fixture_detected),
        "occluded_cavity_detected": bool(occluded_cavity_detected),
        "summary": "; ".join(parts_summary),
        "out_json": str(safe_out) if safe_out is not None else None,
    }
    if safe_out is not None:
        _atomic_write_json(safe_out, result)
    return to_json_safe(result)
