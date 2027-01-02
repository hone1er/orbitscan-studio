# SPDX-License-Identifier: AGPL-3.0-or-later
"""Universal OrbitScan Mesh Analysis MCP Server, CLI, and Multi-Provider Tool Registry.

Provides 6 deterministic, zero-GPU trimesh/numpy/scipy/PIL mesh analysis tools:
  1. inspect_scan_mesh
  2. slice_cross_sections
  3. detect_primitive_features
  4. compare_cad_to_scan
  5. qa_printability
  6. render_comparison_views

Exposes:
  - Standard JSON-RPC 2.0 MCP over stdio (`initialize`, `tools/list`, `tools/call`)
  - Direct CLI mode (`--cli <tool> --args '<json>'`)
  - Multi-provider tool schemas (MCP, OpenAI, Anthropic, Gemini)
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import itertools
import json
import math
import os
import re
import ssl
import struct
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import trimesh
from PIL import Image, ImageDraw
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components as _csgraph_connected_components
from scipy.spatial import cKDTree

try:
    import cv2
except Exception:
    cv2 = None  # type: ignore[assignment]

from backend.printer_profiles import check_part_fit

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "orbitscan-mesh"
SERVER_VERSION = "0.3.0"
MAX_MESH_BYTES = 200 * 1024 * 1024
MAX_MESH_FACES = 10_000_000
MAX_CONFIDENCE_JSON_BYTES = 16 * 1024 * 1024

_SEMANTIC_REGIONS: Tuple[str, ...] = ("front", "back", "left", "right", "top", "bottom")
_SEMANTIC_REGION_DIRS = np.array(
    [
        [0.0, -1.0, 0.0],  # front (-Y)
        [0.0, 1.0, 0.0],   # back (+Y)
        [-1.0, 0.0, 0.0],  # left (-X)
        [1.0, 0.0, 0.0],   # right (+X)
        [0.0, 0.0, 1.0],   # top (+Z)
        [0.0, 0.0, -1.0],  # bottom (-Z)
    ],
    dtype=np.float64,
)
_REGION_SUMMARY_ORDER: Tuple[str, ...] = ("top", "bottom", "front", "back", "left", "right")


_MESH_CACHE_LOCK = threading.Lock()
_MESH_CACHE: Dict[str, Tuple[Tuple[int, int, int], trimesh.Trimesh]] = {}
_MESH_CACHE_MAX = 8


def _load_trimesh(mesh_path: str | Path) -> trimesh.Trimesh:
    p = Path(mesh_path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Mesh file not found: {p}")
    st = p.stat()
    if st.st_size > MAX_MESH_BYTES:
        raise ValueError(f"Mesh file exceeds maximum allowed size ({MAX_MESH_BYTES // (1024 * 1024)} MB): {p.name}")
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    cache_key = str(p)
    with _MESH_CACHE_LOCK:
        hit = _MESH_CACHE.get(cache_key)
        if hit is not None and hit[0] == sig:
            return hit[1]
    loaded = trimesh.load(str(p), force="mesh", process=True)
    if isinstance(loaded, trimesh.Scene):
        geoms = [g for g in loaded.geometry.values() if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0]
        if not geoms:
            raise ValueError(f"Scene contains no triangle meshes: {p}")
        mesh = trimesh.util.concatenate(geoms)
    elif isinstance(loaded, trimesh.Trimesh):
        mesh = loaded
    else:
        raise ValueError(f"Unsupported mesh type in {p}")
    if len(mesh.vertices) == 0 or len(mesh.faces) == 0:
        raise ValueError(f"Mesh is empty: {p}")
    if len(mesh.faces) > MAX_MESH_FACES:
        raise ValueError(f"Mesh face count ({len(mesh.faces)}) exceeds limit ({MAX_MESH_FACES})")
    with _MESH_CACHE_LOCK:
        if len(_MESH_CACHE) >= _MESH_CACHE_MAX and cache_key not in _MESH_CACHE:
            _MESH_CACHE.pop(next(iter(_MESH_CACHE)))
        _MESH_CACHE[cache_key] = (sig, mesh)
    return mesh


def _fit_circle_2d(pts: np.ndarray) -> Optional[Tuple[float, float, float, float]]:
    """Algebraic Kasa circle fit returning (cx, cy, radius, radial_rms)."""
    if len(pts) < 6:
        return None
    x = pts[:, 0].astype(np.float64)
    y = pts[:, 1].astype(np.float64)
    A = np.column_stack([2.0 * x, 2.0 * y, np.ones_like(x)])
    b = x * x + y * y
    try:
        sol, _, rank, _ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    if rank < 3:
        return None
    cx, cy, c_val = float(sol[0]), float(sol[1]), float(sol[2])
    r2 = cx * cx + cy * cy + c_val
    if not math.isfinite(r2) or r2 <= 1e-6:
        return None
    r = math.sqrt(r2)
    dists = np.hypot(x - cx, y - cy)
    rms = float(np.sqrt(np.mean((dists - r) ** 2)))
    return cx, cy, r, rms


def _poly_area_and_perimeter(pts: np.ndarray) -> Tuple[float, float]:
    if len(pts) < 3:
        return 0.0, 0.0
    x = pts[:, 0]
    y = pts[:, 1]
    x_next = np.roll(x, -1)
    y_next = np.roll(y, -1)
    area = 0.5 * float(abs(np.sum(x * y_next - x_next * y)))
    perim = float(np.sum(np.hypot(x_next - x, y_next - y)))
    return area, perim


def _estimate_wall_thickness(mesh: trimesh.Trimesh, max_samples: int = 2000) -> Dict[str, Any]:
    """Fast antipodal surface-pair wall thickness estimate using cKDTree (zero ray-engine dependency)."""
    n_samples = min(max_samples, max(400, len(mesh.faces)))
    pts, face_idx = trimesh.sample.sample_surface(mesh, n_samples)
    pts = np.asarray(pts, dtype=np.float64)
    norms = np.asarray(mesh.face_normals[face_idx], dtype=np.float64)
    norm_lens = np.linalg.norm(norms, axis=1, keepdims=True)
    valid = (norm_lens[:, 0] > 1e-6)
    pts = pts[valid]
    norms = norms[valid] / norm_lens[valid]
    if len(pts) < 20:
        return {"estimated": False, "min_mm": None, "p10_mm": None, "median_mm": None, "p90_mm": None}

    tree = cKDTree(pts)
    k = min(24, len(pts))
    _, idxs = tree.query(pts, k=k)
    thicknesses: List[float] = []
    max_wall = float(np.max(mesh.extents)) * 0.6
    for i in range(len(pts)):
        pi = pts[i]
        ni = norms[i]
        nbrs = idxs[i, 1:]
        diffs = pts[nbrs] - pi
        # Antipodal surface check: opposing normal AND lies along inward direction (-ni)
        dot_n = norms[nbrs] @ ni
        inward_proj = -(diffs @ ni)
        dists = np.linalg.norm(diffs, axis=1)
        # Require opponent roughly aligned along inward normal (angle < ~35 deg)
        cos_align = inward_proj / np.maximum(dists, 1e-6)
        mask = (dot_n < -0.75) & (inward_proj > 0.25) & (inward_proj < max_wall) & (cos_align > 0.80)
        if np.any(mask):
            thicknesses.append(float(np.min(inward_proj[mask])))

    if len(thicknesses) < 5:
        return {"estimated": False, "min_mm": None, "p10_mm": None, "median_mm": None, "p90_mm": None}

    arr = np.asarray(thicknesses, dtype=np.float64)
    return {
        "estimated": True,
        "sample_pairs": int(len(arr)),
        "min_mm": round(float(np.min(arr)), 2),
        "p10_mm": round(float(np.percentile(arr, 10)), 2),
        "median_mm": round(float(np.median(arr)), 2),
        "p90_mm": round(float(np.percentile(arr, 90)), 2),
    }


def _principal_frame(pts: np.ndarray) -> np.ndarray:
    """Return right-handed 3x3 column basis of principal axes (sorted descending by variance)."""
    c = pts - pts.mean(axis=0, keepdims=True)
    cov = (c.T @ c) / max(len(c), 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    basis = eigvecs[:, order]
    if np.linalg.det(basis) < 0:
        basis[:, 2] *= -1.0
    return basis


def _trimmed_svd_icp(
    src_pts: np.ndarray,
    dst_pts: np.ndarray,
    max_iters: int = 24,
    trim_fraction: float = 0.85,
    extra_rotations: Optional[Sequence[np.ndarray]] = None,
    src_normals: Optional[np.ndarray] = None,
    dst_normals: Optional[np.ndarray] = None,
    normal_cos_min: float = 0.65,
) -> Tuple[np.ndarray, np.ndarray]:
    """Deterministic multi-start (identity + PCA SO(3) seeds) trimmed SVD ICP returning (4x4 transform, transformed src_pts).

    When `src_normals` and `dst_normals` are provided, correspondences are gated to compatible
    outward normals (`dot(R @ n_src, n_dst) >= normal_cos_min`) using k-nearest candidate filtering
    so thin-wall faces do not snap onto the opposite wall.
    """
    src0 = src_pts.astype(np.float64)
    dst = dst_pts.astype(np.float64)
    tree = cKDTree(dst)
    src_c = src0.mean(axis=0)
    dst_c = dst.mean(axis=0)

    use_normals = False
    src_n0: Optional[np.ndarray] = None
    dst_n: Optional[np.ndarray] = None
    if src_normals is not None and dst_normals is not None:
        sn = np.asarray(src_normals, dtype=np.float64)
        dn = np.asarray(dst_normals, dtype=np.float64)
        if sn.shape == src0.shape and dn.shape == dst.shape and len(sn) > 0 and len(dn) > 0:
            sn_len = np.linalg.norm(sn, axis=1, keepdims=True)
            dn_len = np.linalg.norm(dn, axis=1, keepdims=True)
            if np.all(np.isfinite(sn)) and np.all(np.isfinite(dn)):
                src_n0 = np.divide(sn, np.maximum(sn_len, 1e-12))
                dst_n = np.divide(dn, np.maximum(dn_len, 1e-12))
                use_normals = True

    # Candidate initial rotations: identity + the 4 proper right-handed PCA sign alignments
    b_src = _principal_frame(src0)
    b_dst = _principal_frame(dst)
    sign_flips = [
        np.diag([1.0, 1.0, 1.0]),
        np.diag([1.0, -1.0, -1.0]),
        np.diag([-1.0, 1.0, -1.0]),
        np.diag([-1.0, -1.0, 1.0]),
    ]
    candidates: List[np.ndarray] = [np.eye(3, dtype=np.float64)]
    for sf in sign_flips:
        R_cand = b_dst @ sf @ b_src.T
        if np.linalg.det(R_cand) < 0:
            continue
        candidates.append(R_cand)
    for raw_r in extra_rotations or ():
        try:
            r_cand = np.asarray(raw_r, dtype=np.float64)
            if (
                r_cand.shape == (3, 3)
                and np.all(np.isfinite(r_cand))
                and np.linalg.det(r_cand) > 0.5
                and np.max(np.abs(r_cand.T @ r_cand - np.eye(3))) < 1e-2
            ):
                candidates.append(r_cand)
        except Exception:
            continue

    # Pick the best initial rotation by trimmed median distance on a fast subsample
    sub_stride = max(1, len(src0) // 600)
    sub = src0[::sub_stride]
    sub_n = src_n0[::sub_stride] if (use_normals and src_n0 is not None) else None
    best_R = candidates[0]
    best_score = float("inf")
    k_init = min(6, len(dst)) if use_normals else 1
    for R_cand in candidates:
        t_cand = dst_c - R_cand @ src_c
        moved = (sub @ R_cand.T) + t_cand
        if use_normals and sub_n is not None and dst_n is not None and k_init > 1:
            d_k, i_k = tree.query(moved, k=k_init, workers=1)
            rn = sub_n @ R_cand.T
            dots = np.einsum("ij,ikj->ik", rn, dst_n[i_k])
            compat = dots >= float(normal_cos_min)
            has_any = np.any(compat, axis=1)
            if int(np.sum(has_any)) >= max(12, int(0.25 * len(sub))):
                first_hit = np.argmax(compat[has_any], axis=1)
                d_compat = d_k[has_any, first_hit]
                score = float(np.percentile(d_compat, 50))
            else:
                score = float(np.percentile(d_k[:, 0], 50)) * 2.0 + 1.0
        else:
            d_cand, _ = tree.query(moved, workers=1)
            score = float(np.percentile(d_cand, 50))
        if score < best_score:
            best_score = score
            best_R = R_cand

    t_init = dst_c - best_R @ src_c
    total_tf = np.eye(4, dtype=np.float64)
    total_tf[:3, :3] = best_R
    total_tf[:3, 3] = t_init
    src = (src0 @ best_R.T) + t_init

    prev_err = float("inf")
    n_keep = max(16, int(len(src) * trim_fraction))
    k_iter = min(8, len(dst)) if use_normals else 1
    min_normal_pairs = max(16, int(0.15 * n_keep))
    for _ in range(max_iters):
        if use_normals and src_n0 is not None and dst_n is not None and k_iter > 1:
            d_k, i_k = tree.query(src, k=k_iter, workers=1)
            cur_n = src_n0 @ total_tf[:3, :3].T
            dots = np.einsum("ij,ikj->ik", cur_n, dst_n[i_k])
            compat = dots >= float(normal_cos_min)
            valid_src = np.flatnonzero(np.any(compat, axis=1))
            if len(valid_src) >= min_normal_pairs:
                first_col = np.argmax(compat[valid_src], axis=1)
                cand_d = d_k[valid_src, first_col]
                cand_i = i_k[valid_src, first_col]
                k_trim = min(n_keep, len(valid_src))
                if k_trim < len(valid_src):
                    sel = np.argpartition(cand_d, k_trim - 1)[:k_trim]
                else:
                    sel = np.arange(len(valid_src))
                p = src[valid_src[sel]]
                q = dst[cand_i[sel]]
                mean_err = float(np.mean(cand_d[sel]))
            else:
                dists = d_k[:, 0]
                idxs = i_k[:, 0]
                order = np.argpartition(dists, min(n_keep - 1, len(dists) - 1))[:n_keep]
                p = src[order]
                q = dst[idxs[order]]
                mean_err = float(np.mean(dists[order]))
        else:
            dists, idxs = tree.query(src, workers=1)
            order = np.argpartition(dists, min(n_keep - 1, len(dists) - 1))[:n_keep]
            p = src[order]
            q = dst[idxs[order]]
            mean_err = float(np.mean(dists[order]))

        pc = p.mean(axis=0)
        qc = q.mean(axis=0)
        H = (p - pc).T @ (q - qc)
        U, _, Vt = np.linalg.svd(H)
        R = Vt.T @ U.T
        if np.linalg.det(R) < 0:
            Vt[-1, :] *= -1.0
            R = Vt.T @ U.T
        t = qc - R @ pc

        step_tf = np.eye(4, dtype=np.float64)
        step_tf[:3, :3] = R
        step_tf[:3, 3] = t
        total_tf = step_tf @ total_tf
        src = (src @ R.T) + t

        if abs(prev_err - mean_err) < 1e-4:
            break
        prev_err = mean_err

    return total_tf, src


# ---------------------------------------------------------------------------
# 1. inspect_scan_mesh
# ---------------------------------------------------------------------------
def inspect_scan_mesh(mesh_path: str) -> Dict[str, Any]:
    """Inspect watertightness, millimeter extents, volume, centroid, principal axes, and scale sanity."""
    mesh = _load_trimesh(mesh_path)
    ext = [round(float(v), 2) for v in mesh.extents]
    bmin = [round(float(v), 2) for v in mesh.bounds[0]]
    bmax = [round(float(v), 2) for v in mesh.bounds[1]]
    centroid = [round(float(v), 2) for v in mesh.centroid]
    watertight = bool(mesh.is_watertight)
    winding = bool(mesh.is_winding_consistent)
    vol_cm3 = round(abs(float(mesh.volume)) / 1000.0, 3) if watertight else None
    area_cm2 = round(float(mesh.area) / 100.0, 3)

    # Principal axes via PCA on centered vertices (fast & works on open scans too)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    if len(verts) > 25000:
        step = max(1, len(verts) // 25000)
        verts_sub = verts[::step]
    else:
        verts_sub = verts
    centered = verts_sub - verts_sub.mean(axis=0)
    try:
        _, _, vt = np.linalg.svd(centered, full_matrices=False)
        principal_axes = [[round(float(c), 4) for c in row] for row in vt[:3]]
    except np.linalg.LinAlgError:
        principal_axes = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]

    max_dim = max(ext)
    if max_dim < 2.0:
        scale_sanity = "likely_meters_or_too_small"
    elif max_dim > 600.0:
        scale_sanity = "oversized_check_units"
    else:
        scale_sanity = "ok_millimeters"

    return {
        "mesh_path": str(Path(mesh_path).expanduser().resolve()),
        "watertight": watertight,
        "winding_consistent": winding,
        "vertices": int(len(mesh.vertices)),
        "faces": int(len(mesh.faces)),
        "extents_mm": {"x": ext[0], "y": ext[1], "z": ext[2]},
        "extents_list_mm": ext,
        "bounds_min_mm": bmin,
        "bounds_max_mm": bmax,
        "centroid_mm": centroid,
        "volume_cm3": vol_cm3,
        "surface_area_cm2": area_cm2,
        "principal_axes": principal_axes,
        "max_dimension_mm": round(max_dim, 2),
        "scale_sanity": scale_sanity,
    }


# ---------------------------------------------------------------------------
# 2. slice_cross_sections & raycast_surface_profile
# ---------------------------------------------------------------------------
def _rdp_open_2d(pts: np.ndarray, eps: float) -> np.ndarray:
    """Iterative Ramer-Douglas-Peucker simplification for an open 2D polyline."""
    n = len(pts)
    if n <= 2:
        return pts
    keep = np.zeros(n, dtype=bool)
    keep[0] = True
    keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i0, i1 = stack.pop()
        if i1 - i0 <= 1:
            continue
        a = pts[i0]
        b = pts[i1]
        ab = b - a
        ab_len = float(np.hypot(ab[0], ab[1]))
        seg = pts[i0 + 1 : i1]
        if ab_len < 1e-12:
            dists = np.linalg.norm(seg - a, axis=1)
        else:
            cross = np.abs(ab[0] * (seg[:, 1] - a[1]) - ab[1] * (seg[:, 0] - a[0]))
            dists = cross / ab_len
        rel_idx = int(np.argmax(dists))
        if float(dists[rel_idx]) > eps:
            split = i0 + 1 + rel_idx
            keep[split] = True
            stack.append((i0, split))
            stack.append((split, i1))
    return pts[keep]


def _rdp_simplify_closed_2d(pts: np.ndarray, max_vertices: int = 24, eps_mm: float = 0.25) -> np.ndarray:
    """Simplify a closed 2D polygon using closed-loop RDP bounded to `<= max_vertices`."""
    arr = np.asarray(pts, dtype=np.float64)
    cap = max(3, int(max_vertices))
    if len(arr) <= 3:
        return arr

    # Pick anchor at min-u (tie-break min-v) and farthest vertex for stable split
    i_a = int(np.lexsort((arr[:, 1], arr[:, 0]))[0])
    d_from_a = np.linalg.norm(arr - arr[i_a], axis=1)
    i_b = int(np.argmax(d_from_a))
    if i_a == i_b:
        return arr[: min(len(arr), cap)]
    if i_a > i_b:
        i_a, i_b = i_b, i_a

    chain1 = arr[i_a : i_b + 1]
    chain2 = np.concatenate([arr[i_b:], arr[: i_a + 1]], axis=0)
    span = float(max(np.ptp(arr[:, 0]), np.ptp(arr[:, 1]), 1.0))

    eps = max(1e-3, float(eps_mm))
    best = arr
    for _ in range(18):
        s1 = _rdp_open_2d(chain1, eps)
        s2 = _rdp_open_2d(chain2, eps)
        combined = np.concatenate([s1[:-1], s2[:-1]], axis=0)
        if len(combined) < 3:
            break
        best = combined
        if len(best) <= cap:
            return best
        eps = min(span * 0.5, eps * 1.45)

    if len(best) > cap:
        idx = np.linspace(0, len(best) - 1, cap, dtype=np.int64)
        best = best[idx]
    return best


def _resample_closed_polygon(uv: np.ndarray, max_pts: int = 256) -> np.ndarray:
    """Uniformly resample vertices along a closed 2D polygon perimeter for wall-thickness queries."""
    pts = np.asarray(uv, dtype=np.float64)
    if len(pts) < 2:
        return pts
    nxt = np.roll(pts, -1, axis=0)
    seg_lens = np.linalg.norm(nxt - pts, axis=1)
    total_len = float(np.sum(seg_lens))
    if total_len <= 1e-9:
        return pts
    n_samples = max(24, min(max_pts, int(round(total_len / 0.5))))
    cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
    targets = np.linspace(0.0, total_len, n_samples, endpoint=False)
    seg_idx = np.clip(np.searchsorted(cum, targets, side="right") - 1, 0, len(pts) - 1)
    seg_t = np.divide(targets - cum[seg_idx], np.maximum(seg_lens[seg_idx], 1e-12))
    return pts[seg_idx] + (nxt[seg_idx] - pts[seg_idx]) * seg_t[:, None]


def slice_cross_sections(
    mesh_path: str,
    axis: str = "z",
    positions_mm: Optional[List[float]] = None,
    num_slices: int = 5,
    include_polygons: bool = True,
    max_polygon_vertices: int = 24,
) -> Dict[str, Any]:
    """Slice planar cross-sections along X/Y/Z with RDP 2D polygons, wall-thickness estimates, slots, and bores."""
    mesh = _load_trimesh(mesh_path)
    ax = str(axis or "z").strip().lower()
    if ax not in ("x", "y", "z"):
        raise ValueError("axis must be 'x', 'y', or 'z'")
    ax_idx = {"x": 0, "y": 1, "z": 2}[ax]
    uv_idx = [i for i in (0, 1, 2) if i != ax_idx]
    uv_names = [{"0": "x", "1": "y", "2": "z"}[str(i)] for i in uv_idx]
    poly_cap = max(3, min(128, int(max_polygon_vertices)))

    normal = np.zeros(3, dtype=np.float64)
    normal[ax_idx] = 1.0

    bmin = float(mesh.bounds[0][ax_idx])
    bmax = float(mesh.bounds[1][ax_idx])
    span = bmax - bmin
    if positions_mm:
        slice_pos = [float(p) for p in positions_mm[:25]]
    else:
        n = max(1, min(25, int(num_slices)))
        if span <= 1e-4:
            slice_pos = [bmin]
        else:
            slice_pos = [float(v) for v in np.linspace(bmin + 0.08 * span, bmax - 0.08 * span, n)]

    slices_out: List[Dict[str, Any]] = []
    for pos in slice_pos:
        origin = np.zeros(3, dtype=np.float64)
        origin[ax_idx] = pos
        sec = mesh.section(plane_origin=origin, plane_normal=normal)
        contours: List[Dict[str, Any]] = []
        circles: List[Dict[str, Any]] = []
        slots_uv_mm: List[List[float]] = []

        if sec is not None:
            raw_polys: List[np.ndarray] = []
            for poly3d in sec.discrete:
                if len(poly3d) < 3:
                    continue
                uv = np.asarray(poly3d[:, uv_idx], dtype=np.float64)
                # Drop duplicate closing vertex if present
                if len(uv) > 3 and np.linalg.norm(uv[0] - uv[-1]) < 1e-5:
                    uv = uv[:-1]
                if len(uv) >= 3:
                    raw_polys.append(uv)

            # Compute contour metrics and sort largest area first
            poly_infos = []
            for uv in raw_polys:
                area, perim = _poly_area_and_perimeter(uv)
                umin, vmin = float(np.min(uv[:, 0])), float(np.min(uv[:, 1]))
                umax, vmax = float(np.max(uv[:, 0])), float(np.max(uv[:, 1]))
                poly_infos.append((area, perim, umin, umax, vmin, vmax, uv))
            poly_infos.sort(key=lambda item: item[0], reverse=True)

            outer_bboxes = [(it[2], it[3], it[4], it[5]) for it in poly_infos[:1]]
            outer_tree: Optional[cKDTree] = None
            if poly_infos:
                outer_tree = cKDTree(_resample_closed_polygon(poly_infos[0][6]))
            inner_wall_samples: List[float] = []

            for idx_p, (area, perim, umin, umax, vmin, vmax, uv) in enumerate(poly_infos):
                is_inner = False
                if idx_p > 0 and outer_bboxes:
                    ou0, ou1, ov0, ov1 = outer_bboxes[0]
                    is_inner = (umin > ou0 + 0.1 and umax < ou1 - 0.1 and vmin > ov0 + 0.1 and vmax < ov1 - 0.1)

                # Circle fit check for bores / bosses
                is_circle = False
                if perim > 1.0 and area > 0.5:
                    circularity = (4.0 * math.pi * area) / (perim * perim)
                    fit = _fit_circle_2d(uv)
                    if fit is not None:
                        cx, cy, r, rms = fit
                        diam = 2.0 * r
                        if circularity >= 0.78 and (rms / max(r, 1e-6)) <= 0.12 and 1.0 <= diam <= 300.0:
                            is_circle = True
                            circles.append({
                                "center_uv_mm": [round(cx, 2), round(cy, 2)],
                                "diameter_mm": round(diam, 2),
                                "radius_mm": round(r, 2),
                                "circularity": round(circularity, 3),
                                "radial_rms_mm": round(rms, 3),
                                "kind": "bore_hole" if is_inner else "outer_boss",
                            })

                du = umax - umin
                dv = vmax - vmin
                wall_est: Optional[float] = None
                if is_inner and outer_tree is not None:
                    inner_pts = _resample_closed_polygon(uv)
                    d_wall, _ = outer_tree.query(inner_pts, workers=1)
                    if len(d_wall) > 0:
                        w_med = float(np.median(d_wall))
                        if math.isfinite(w_med) and w_med > 0.05:
                            wall_est = round(w_med, 2)
                            inner_wall_samples.append(w_med)
                elif not is_inner and perim > 1.0 and area > 0.1:
                    # Thin-strip heuristic (e.g. open C-channel / U-bracket rib): strip thickness ~= 2*A/P
                    strip_t = (2.0 * area) / perim
                    if strip_t < 0.35 * min(du, dv) and strip_t >= 0.2:
                        wall_est = round(strip_t, 2)

                slot_bounds: Optional[List[float]] = None
                if is_inner and not is_circle:
                    slot_bounds = [round(umin, 2), round(umax, 2), round(vmin, 2), round(vmax, 2)]
                    slots_uv_mm.append(slot_bounds)

                entry: Dict[str, Any] = {
                    "index": idx_p,
                    "is_inner": is_inner,
                    "bounds_uv_mm": [round(umin, 2), round(umax, 2), round(vmin, 2), round(vmax, 2)],
                    "size_uv_mm": [round(du, 2), round(dv, 2)],
                    "area_mm2": round(area, 2),
                    "perimeter_mm": round(perim, 2),
                    "points": int(len(uv)),
                    "wall_thickness_est_mm": wall_est,
                    "slot_bounds_uv_mm": slot_bounds,
                }
                if include_polygons:
                    simp = _rdp_simplify_closed_2d(uv, max_vertices=poly_cap)
                    entry["vertices_uv_mm"] = [[round(float(p[0]), 2), round(float(p[1]), 2)] for p in simp]
                contours.append(entry)

            # Propagate median inner-to-outer wall thickness onto the outer shell contour when present
            if contours and inner_wall_samples and contours[0].get("wall_thickness_est_mm") is None:
                contours[0]["wall_thickness_est_mm"] = round(float(np.median(inner_wall_samples)), 2)

        slices_out.append({
            "position_mm": round(pos, 2),
            "contour_count": len(contours),
            "contours": contours,
            "circular_candidates": circles,
            "slots_uv_mm": slots_uv_mm,
        })

    return {
        "mesh_path": str(Path(mesh_path).expanduser().resolve()),
        "axis": ax,
        "uv_axes": uv_names,
        "slice_count": len(slices_out),
        "slices": slices_out,
    }


def raycast_surface_profile(
    mesh_path: str,
    axis: str = "z",
    u_mm: Optional[float] = None,
    v_mm: Optional[float] = None,
    num_samples: int = 25,
) -> Dict[str, Any]:
    """Cast orthographic rays along `axis` across a line (or at a fixed `(u_mm, v_mm)`) to measure exact surface heights/steps."""
    mesh = _load_trimesh(mesh_path)
    ax = str(axis or "z").strip().lower()
    if ax not in ("x", "y", "z"):
        raise ValueError("axis must be 'x', 'y', or 'z'")
    ax_idx = {"x": 0, "y": 1, "z": 2}[ax]
    uv_idx = [i for i in (0, 1, 2) if i != ax_idx]
    uv_names = [{"0": "x", "1": "y", "2": "z"}[str(i)] for i in uv_idx]

    n = max(1, min(100, int(num_samples)))
    bmin = np.asarray(mesh.bounds[0], dtype=np.float64)
    bmax = np.asarray(mesh.bounds[1], dtype=np.float64)
    span_u = float(bmax[uv_idx[0]] - bmin[uv_idx[0]])
    span_v = float(bmax[uv_idx[1]] - bmin[uv_idx[1]])
    pad_ax = max(10.0, float(bmax[ax_idx] - bmin[ax_idx]) * 0.25)

    u_val = None if u_mm is None else float(u_mm)
    v_val = None if v_mm is None else float(v_mm)
    if u_val is not None and not math.isfinite(u_val):
        raise ValueError("u_mm must be finite")
    if v_val is not None and not math.isfinite(v_val):
        raise ValueError("v_mm must be finite")

    if u_val is not None and v_val is not None:
        uv_pairs = [(u_val, v_val)]
        sweep_axis = "point"
    elif u_val is not None:
        vs = np.linspace(bmin[uv_idx[1]] + 0.02 * span_v, bmax[uv_idx[1]] - 0.02 * span_v, n) if span_v > 1e-4 else [float(bmin[uv_idx[1]])]
        uv_pairs = [(u_val, float(v)) for v in vs]
        sweep_axis = uv_names[1]
    elif v_val is not None:
        us = np.linspace(bmin[uv_idx[0]] + 0.02 * span_u, bmax[uv_idx[0]] - 0.02 * span_u, n) if span_u > 1e-4 else [float(bmin[uv_idx[0]])]
        uv_pairs = [(float(u), v_val) for u in us]
        sweep_axis = uv_names[0]
    else:
        v_mid = 0.5 * float(bmin[uv_idx[1]] + bmax[uv_idx[1]])
        us = np.linspace(bmin[uv_idx[0]] + 0.02 * span_u, bmax[uv_idx[0]] - 0.02 * span_u, n) if span_u > 1e-4 else [float(bmin[uv_idx[0]])]
        uv_pairs = [(float(u), v_mid) for u in us]
        sweep_axis = uv_names[0]

    origins = np.zeros((len(uv_pairs), 3), dtype=np.float64)
    directions = np.zeros((len(uv_pairs), 3), dtype=np.float64)
    for i, (uu, vv) in enumerate(uv_pairs):
        origins[i, uv_idx[0]] = uu
        origins[i, uv_idx[1]] = vv
        origins[i, ax_idx] = float(bmin[ax_idx]) - pad_ax
        directions[i, ax_idx] = 1.0

    locs, idx_ray, _ = mesh.ray.intersects_location(origins, directions, multiple_hits=True)
    hits_by_ray: List[List[float]] = [[] for _ in range(len(uv_pairs))]
    for loc, r_idx in zip(locs, idx_ray, strict=True):
        hits_by_ray[int(r_idx)].append(float(loc[ax_idx]))

    samples_out: List[Dict[str, Any]] = []
    all_mins: List[float] = []
    all_maxs: List[float] = []
    for (uu, vv), raw_hits in zip(uv_pairs, hits_by_ray, strict=True):
        raw_hits.sort()
        dedup: List[float] = []
        for h in raw_hits:
            if not dedup or abs(h - dedup[-1]) > 1e-3:
                dedup.append(h)
        min_h = round(dedup[0], 3) if dedup else None
        max_h = round(dedup[-1], 3) if dedup else None
        span_h = round(dedup[-1] - dedup[0], 3) if len(dedup) >= 2 else None
        if min_h is not None:
            all_mins.append(min_h)
        if max_h is not None:
            all_maxs.append(max_h)
        samples_out.append({
            "u_mm": round(uu, 3),
            "v_mm": round(vv, 3),
            "hit_count": len(dedup),
            "hits_mm": [round(h, 3) for h in dedup],
            "min_mm": min_h,
            "max_mm": max_h,
            "span_mm": span_h,
        })

    return {
        "mesh_path": str(Path(mesh_path).expanduser().resolve()),
        "axis": ax,
        "uv_axes": uv_names,
        "sweep_axis": sweep_axis,
        "sample_count": len(samples_out),
        "hit_samples": sum(1 for s in samples_out if s["hit_count"] > 0),
        "profile_min_mm": round(min(all_mins), 3) if all_mins else None,
        "profile_max_mm": round(max(all_maxs), 3) if all_maxs else None,
        "samples": samples_out,
    }


# ---------------------------------------------------------------------------
# 3. detect_primitive_features
# ---------------------------------------------------------------------------
def detect_primitive_features(mesh_path: str) -> Dict[str, Any]:
    """Detect dominant planar faces, wall-thickness estimate, circular holes/bosses, and X/Y symmetry."""
    mesh = _load_trimesh(mesh_path)
    total_area = max(float(mesh.area), 1e-6)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    centers = np.asarray(mesh.triangles_center, dtype=np.float64)

    # 1. Dominant planar face clustering (quantize normals to 5 deg sphere bins, then merge within cos >= 0.96)
    quant = np.round(normals * 12.0).astype(np.int32)
    buckets: Dict[Tuple[int, int, int], List[int]] = {}
    for i, key_arr in enumerate(quant):
        if areas[i] <= 1e-9:
            continue
        k = (int(key_arr[0]), int(key_arr[1]), int(key_arr[2]))
        buckets.setdefault(k, []).append(i)

    clusters: List[Dict[str, Any]] = []
    for idxs in sorted(buckets.values(), key=lambda ids: float(np.sum(areas[ids])), reverse=True)[:40]:
        w = areas[idxs]
        w_sum = float(np.sum(w))
        avg_n = np.sum(normals[idxs] * w[:, None], axis=0)
        n_len = float(np.linalg.norm(avg_n))
        if n_len < 1e-6:
            continue
        avg_n /= n_len
        offsets = centers[idxs] @ avg_n
        med_off = float(np.median(offsets))

        merged = False
        for cl in clusters:
            cn = np.asarray(cl["_n"], dtype=np.float64)
            if float(cn @ avg_n) >= 0.96 and abs(cl["_off"] - med_off) <= 1.5:
                cl["_area"] += w_sum
                merged = True
                break
        if not merged:
            clusters.append({"_n": avg_n, "_off": med_off, "_area": w_sum})

    clusters.sort(key=lambda c: c["_area"], reverse=True)
    dominant_planes = [
        {
            "normal": [round(float(v), 4) for v in c["_n"]],
            "offset_mm": round(float(c["_off"]), 2),
            "area_mm2": round(float(c["_area"]), 2),
            "area_fraction": round(float(c["_area"]) / total_area, 4),
        }
        for c in clusters[:8]
        if (c["_area"] / total_area) >= 0.015
    ]

    # 2. Wall thickness estimate
    wall_thickness = _estimate_wall_thickness(mesh)

    # 3. Circular hole / boss feature aggregation across Z slices
    z_slices = slice_cross_sections(mesh_path, axis="z", num_slices=7)
    grouped_circles: List[Dict[str, Any]] = []
    for sl in z_slices["slices"]:
        z_pos = sl["position_mm"]
        for circ in sl["circular_candidates"]:
            cu, cv = circ["center_uv_mm"]
            diam = circ["diameter_mm"]
            matched = False
            for g in grouped_circles:
                du = g["center_uv_mm"][0] - cu
                dv = g["center_uv_mm"][1] - cv
                if math.hypot(du, dv) <= 1.8 and abs(g["diameter_mm"] - diam) <= max(1.0, 0.12 * diam):
                    g["_z"].append(z_pos)
                    g["_d"].append(diam)
                    g["_u"].append(cu)
                    g["_v"].append(cv)
                    g["diameter_mm"] = round(float(np.median(g["_d"])), 2)
                    g["center_uv_mm"] = [round(float(np.median(g["_u"])), 2), round(float(np.median(g["_v"])), 2)]
                    matched = True
                    break
            if not matched:
                grouped_circles.append({
                    "axis": "z",
                    "kind": circ["kind"],
                    "center_uv_mm": [cu, cv],
                    "diameter_mm": diam,
                    "_z": [z_pos],
                    "_d": [diam],
                    "_u": [cu],
                    "_v": [cv],
                })

    circular_features = []
    for g in grouped_circles:
        if len(g["_z"]) >= 2:
            circular_features.append({
                "axis": g["axis"],
                "kind": g["kind"],
                "center_xy_mm": g["center_uv_mm"],
                "diameter_mm": g["diameter_mm"],
                "z_range_mm": [round(min(g["_z"]), 2), round(max(g["_z"]), 2)],
                "slice_hits": len(g["_z"]),
            })

    # 4. X & Y plane symmetry scores
    sample_pts, _ = trimesh.sample.sample_surface(mesh, min(2000, max(400, len(mesh.faces))))
    pts_c = np.asarray(sample_pts, dtype=np.float64) - np.asarray(mesh.centroid, dtype=np.float64)
    tree = cKDTree(pts_c)
    scale_ref = max(float(np.max(mesh.extents)) * 0.05, 0.5)

    pts_mx = pts_c.copy()
    pts_mx[:, 0] *= -1.0
    dx = float(np.mean(tree.query(pts_mx)[0]))
    sym_x = round(float(math.exp(-dx / scale_ref)), 3)

    pts_my = pts_c.copy()
    pts_my[:, 1] *= -1.0
    dy = float(np.mean(tree.query(pts_my)[0]))
    sym_y = round(float(math.exp(-dy / scale_ref)), 3)

    return {
        "mesh_path": str(Path(mesh_path).expanduser().resolve()),
        "dominant_planes": dominant_planes,
        "wall_thickness_mm": wall_thickness,
        "circular_features": circular_features,
        "symmetry": {
            "x_plane_score": sym_x,
            "y_plane_score": sym_y,
            "x_mirror_mean_mm": round(dx, 3),
            "y_mirror_mean_mm": round(dy, 3),
        },
    }


# ---------------------------------------------------------------------------
# 4. compare_cad_to_scan
# ---------------------------------------------------------------------------
def _fast_sample_surface(mesh: trimesh.Trimesh, count: int, rng: np.random.Generator) -> Tuple[np.ndarray, np.ndarray]:
    """Vectorized area-weighted barycentric surface sampler (3-5x faster than trimesh.sample.sample_surface)."""
    faces = np.asarray(mesh.faces, dtype=np.int64)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total = float(np.sum(areas))
    if len(faces) == 0 or total <= 1e-12:
        pts, fidx = trimesh.sample.sample_surface(mesh, count)
        return np.asarray(pts, dtype=np.float64), np.asarray(fidx, dtype=np.int64)
    cdf = np.cumsum(areas)
    cdf /= cdf[-1]
    face_idx = np.searchsorted(cdf, rng.random(count), side="right")
    np.clip(face_idx, 0, len(faces) - 1, out=face_idx)
    r1 = np.sqrt(rng.random(count))
    r2 = rng.random(count)
    a = 1.0 - r1
    b = r1 * (1.0 - r2)
    c = r1 * r2
    f = faces[face_idx]
    pts = a[:, None] * verts[f[:, 0]] + b[:, None] * verts[f[:, 1]] + c[:, None] * verts[f[:, 2]]
    return pts, face_idx.astype(np.int64)


def _surface_to_mesh_distances(
    query_pts: np.ndarray,
    ref_pts: np.ndarray,
    ref_face_idx: np.ndarray,
    ref_triangles: np.ndarray,
    k_candidates: int = 6,
    *,
    tree: Optional[cKDTree] = None,
) -> np.ndarray:
    """Exact point-to-triangle distance against the k nearest sampled triangles (zero sampling-noise floor)."""
    if tree is None:
        tree = cKDTree(ref_pts)
    k = min(k_candidates, len(ref_pts))
    workers = -1 if len(query_pts) >= 2000 else 1
    _, nn = tree.query(query_pts, k=k, workers=workers)
    if k == 1:
        nn = nn[:, None]
    cand_fidx = ref_face_idx[nn]  # (N, k)
    min_d = np.full(len(query_pts), np.inf, dtype=np.float64)
    for j in range(k):
        f_j = cand_fidx[:, j]
        if j == 0:
            cp = trimesh.triangles.closest_point(ref_triangles[f_j], query_pts)
            min_d = np.linalg.norm(query_pts - cp, axis=1)
        else:
            # Skip queries whose j-th neighbor lies on a triangle already evaluated in 0..j-1
            is_new = np.all(cand_fidx[:, :j] != f_j[:, None], axis=1)
            idx_new = np.flatnonzero(is_new)
            if len(idx_new) == 0:
                continue
            q_sub = query_pts[idx_new]
            cp = trimesh.triangles.closest_point(ref_triangles[f_j[idx_new]], q_sub)
            d_sub = np.linalg.norm(q_sub - cp, axis=1)
            min_d[idx_new] = np.minimum(min_d[idx_new], d_sub)

    # Guard against sparse large-triangle corners (e.g. big flat box faces) where the k nearest
    # sampled points can miss the closest triangle edge: re-check only isolated outliers > 0.5 mm.
    outliers = np.flatnonzero(min_d > 0.5)
    if 0 < len(outliers) <= max(200, int(0.03 * len(query_pts))):
        if len(ref_triangles) <= 500:
            q_out = query_pts[outliers]
            for f_idx in range(len(ref_triangles)):
                tri_rep = np.broadcast_to(ref_triangles[f_idx], (len(q_out), 3, 3))
                cp = trimesh.triangles.closest_point(tri_rep, q_out)
                d_sub = np.linalg.norm(q_out - cp, axis=1)
                min_d[outliers] = np.minimum(min_d[outliers], d_sub)
        elif len(ref_pts) > k:
            k2 = min(48, len(ref_pts))
            _, nn2 = tree.query(query_pts[outliers], k=k2, workers=1)
            if k2 == 1:
                nn2 = nn2[:, None]
            cand2 = ref_face_idx[nn2]
            prev = cand_fidx[outliers]
            for j in range(k2):
                f_j = cand2[:, j]
                seen_prev = np.any(prev == f_j[:, None], axis=1)
                if j > 0:
                    seen_prev = seen_prev | np.any(cand2[:, :j] == f_j[:, None], axis=1)
                sub_pos = np.flatnonzero(~seen_prev)
                if len(sub_pos) == 0:
                    continue
                q_idx = outliers[sub_pos]
                cp = trimesh.triangles.closest_point(ref_triangles[f_j[sub_pos]], query_pts[q_idx])
                d_sub = np.linalg.norm(query_pts[q_idx] - cp, axis=1)
                min_d[q_idx] = np.minimum(min_d[q_idx], d_sub)
    return min_d


def _octahedral_rotations() -> List[np.ndarray]:
    """Return all 24 proper cube/octahedral rotation matrices in SO(3) (det = +1)."""
    mats: List[np.ndarray] = []
    for perm in itertools.permutations((0, 1, 2)):
        for signs in itertools.product((-1.0, 1.0), repeat=3):
            p = np.zeros((3, 3), dtype=np.float64)
            for col, (row, sgn) in enumerate(zip(perm, signs, strict=True)):
                p[row, col] = sgn
            if float(np.linalg.det(p)) > 0.5:
                mats.append(p)
    return mats


def _project_to_so3(mat: np.ndarray) -> np.ndarray:
    """Project a 3x3 matrix onto the nearest proper rotation in SO(3) (det = +1)."""
    u, _, vt = np.linalg.svd(mat.astype(np.float64))
    r = u @ vt
    if float(np.linalg.det(r)) < 0.0:
        u[:, -1] *= -1.0
        r = u @ vt
    return r


def _rotation_geodesic_deg(r1: np.ndarray, r2: np.ndarray) -> float:
    cos_v = float(np.clip((np.trace(r1.T @ r2) - 1.0) * 0.5, -1.0, 1.0))
    return float(np.rad2deg(np.arccos(cos_v)))


def _outward_sampled_normals(mesh: trimesh.Trimesh, face_idx: np.ndarray) -> np.ndarray:
    """Return unit outward face normals for sampled face indices."""
    nrms = np.asarray(mesh.face_normals[face_idx], dtype=np.float64).copy()
    if mesh.is_watertight and float(mesh.volume) < 0.0:
        nrms *= -1.0
    lens = np.linalg.norm(nrms, axis=1, keepdims=True)
    return nrms / np.maximum(lens, 1e-12)


_CAD_VIEW_ALIGNMENT_VERSION = 2


def _normal_compat_trimmed_rms(
    d_k: np.ndarray,
    i_k: np.ndarray,
    rot_src_n: np.ndarray,
    dst_n: np.ndarray,
    k_trim: int,
    nrm_penalty: float,
    cos_min: float = 0.20,
) -> float:
    """Compute trimmed RMS choosing the closest normal-compatible neighbor among k candidates."""
    if d_k.ndim == 1:
        d_k = d_k[:, None]
        i_k = i_k[:, None]
    dots = np.einsum("ij,ikj->ik", rot_src_n, dst_n[i_k])
    compat = dots > cos_min
    has_compat = np.any(compat, axis=1)
    first_col = np.argmax(compat, axis=1)
    best_d = d_k[np.arange(len(d_k)), first_col]
    eff = np.where(has_compat, best_d, d_k[:, 0] + nrm_penalty)
    k_keep = max(1, min(int(k_trim), len(eff)))
    k_idx = min(k_keep, len(eff) - 1)
    return float(np.sqrt(np.mean(np.partition(eff, k_idx)[:k_keep] ** 2)))


def _trimmed_umeyama_sim3_icp(
    src_pts: np.ndarray,
    dst_pts: np.ndarray,
    dst_tree: cKDTree,
    init_r: np.ndarray,
    init_s: float,
    init_t: np.ndarray,
    *,
    max_iters: int = 30,
    trim_fraction: float = 0.80,
    src_normals: Optional[np.ndarray] = None,
    dst_normals: Optional[np.ndarray] = None,
    normal_cos_min: float = 0.25,
) -> Tuple[np.ndarray, float, np.ndarray]:
    """Trimmed Umeyama Sim(3) ICP refining (R, s, t) with det(R) = +1 strictly enforced."""
    r = _project_to_so3(init_r)
    s = float(np.clip(init_s, 0.01, 100.0))
    t = init_t.astype(np.float64).copy()
    n_keep = max(24, int(len(src_pts) * trim_fraction))
    use_normals = src_normals is not None and dst_normals is not None and len(src_normals) == len(src_pts)
    k_query = min(6, len(dst_pts)) if use_normals else 1
    min_compat = max(24, int(0.15 * n_keep))
    prev_err = float("inf")

    for _ in range(max_iters):
        moved = s * (src_pts @ r.T) + t
        if use_normals and k_query > 1 and src_normals is not None and dst_normals is not None:
            d_k, i_k = dst_tree.query(moved, k=k_query, workers=1)
            cur_n = src_normals @ r.T
            dots = np.einsum("ij,ikj->ik", cur_n, dst_normals[i_k])
            compat = dots >= normal_cos_min
            has_compat = np.any(compat, axis=1)
            if int(np.sum(has_compat)) >= min_compat:
                first_col = np.argmax(compat, axis=1)
                row_idx = np.arange(len(moved))
                d_sel = d_k[row_idx, first_col]
                i_sel = i_k[row_idx, first_col]
                c_idx = np.flatnonzero(has_compat)
                dists = d_sel[c_idx]
                idxs = i_sel[c_idx]
                moved_use = moved[c_idx]
                n_keep_cur = max(24, min(n_keep, int(len(dists) * 0.90) if len(dists) > n_keep else len(dists)))
            else:
                dists = d_k[:, 0]
                idxs = i_k[:, 0]
                moved_use = moved
                n_keep_cur = n_keep
        else:
            dists, idxs = dst_tree.query(moved, workers=1)
            moved_use = moved
            n_keep_cur = n_keep

        k_idx = min(n_keep_cur - 1, len(dists) - 1)
        med_idx = len(dists) // 2
        part = np.partition(dists, [k_idx, med_idx])
        cutoff = float(part[k_idx])
        med = float(part[med_idx])
        thresh = max(min(cutoff, max(2.5 * med, 0.15)), 1e-6)
        mask = dists <= thresh
        if int(np.sum(mask)) < 24:
            order = np.argpartition(dists, min(23, len(dists) - 1))[:24]
            mask = np.zeros(len(dists), dtype=bool)
            mask[order] = True

        p = moved_use[mask]
        q = dst_pts[idxs[mask]]
        mean_err = float(np.mean(dists[mask]))

        pc = p.mean(axis=0)
        qc = q.mean(axis=0)
        x = p - pc
        y = q - qc
        h = x.T @ y
        u, singular_vals, vt = np.linalg.svd(h)
        dr = vt.T @ u.T
        s_sign = np.ones(3, dtype=np.float64)
        if float(np.linalg.det(dr)) < 0.0:
            vt[-1, :] *= -1.0
            s_sign[-1] = -1.0
            dr = vt.T @ u.T

        var_x = float(np.sum(x * x))
        ds = float(np.sum(singular_vals * s_sign) / var_x) if var_x > 1e-12 else 1.0
        new_s = float(np.clip(s * ds, 0.01, 100.0))
        eff_ds = new_s / max(s, 1e-12)
        dt = qc - eff_ds * (dr @ pc)

        r = _project_to_so3(dr @ r)
        t = eff_ds * (dr @ t) + dt
        s = new_s

        if abs(prev_err - mean_err) < 1e-4 and abs(eff_ds - 1.0) < 1e-4:
            break
        prev_err = mean_err

    return r, s, t


def _trimmed_rigid_icp_from_init(
    src_pts: np.ndarray,
    dst_pts: np.ndarray,
    dst_tree: cKDTree,
    init_r: np.ndarray,
    init_t: np.ndarray,
    *,
    max_iters: int = 30,
    trim_fraction: float = 0.85,
    src_normals: Optional[np.ndarray] = None,
    dst_normals: Optional[np.ndarray] = None,
    normal_cos_min: float = 0.25,
) -> np.ndarray:
    """Rigid SE(3) SVD ICP initialized from a known rotation R and translation t (det(R) = +1)."""
    r = _project_to_so3(init_r)
    t = init_t.astype(np.float64).copy()
    n_keep = max(24, int(len(src_pts) * trim_fraction))
    use_normals = src_normals is not None and dst_normals is not None and len(src_normals) == len(src_pts)
    k_query = min(6, len(dst_pts)) if use_normals else 1
    min_compat = max(24, int(0.15 * n_keep))
    prev_err = float("inf")

    for _ in range(max_iters):
        moved = (src_pts @ r.T) + t
        if use_normals and k_query > 1 and src_normals is not None and dst_normals is not None:
            d_k, i_k = dst_tree.query(moved, k=k_query, workers=1)
            cur_n = src_normals @ r.T
            dots = np.einsum("ij,ikj->ik", cur_n, dst_normals[i_k])
            compat = dots >= normal_cos_min
            has_compat = np.any(compat, axis=1)
            if int(np.sum(has_compat)) >= min_compat:
                first_col = np.argmax(compat, axis=1)
                row_idx = np.arange(len(moved))
                d_sel = d_k[row_idx, first_col]
                i_sel = i_k[row_idx, first_col]
                c_idx = np.flatnonzero(has_compat)
                dists = d_sel[c_idx]
                idxs = i_sel[c_idx]
                moved_use = moved[c_idx]
                n_keep_cur = max(24, min(n_keep, len(dists)))
            else:
                dists = d_k[:, 0]
                idxs = i_k[:, 0]
                moved_use = moved
                n_keep_cur = n_keep
        else:
            dists, idxs = dst_tree.query(moved, workers=1)
            moved_use = moved
            n_keep_cur = n_keep

        k_idx = min(n_keep_cur - 1, len(dists) - 1)
        order = np.argpartition(dists, k_idx)[:n_keep_cur]
        p = moved_use[order]
        q = dst_pts[idxs[order]]
        mean_err = float(np.mean(dists[order]))

        pc = p.mean(axis=0)
        qc = q.mean(axis=0)
        h = (p - pc).T @ (q - qc)
        u, _, vt = np.linalg.svd(h)
        dr = vt.T @ u.T
        if float(np.linalg.det(dr)) < 0.0:
            vt[-1, :] *= -1.0
            dr = vt.T @ u.T
        dt = qc - dr @ pc

        r = _project_to_so3(dr @ r)
        t = dr @ t + dt

        if abs(prev_err - mean_err) < 1e-4:
            break
        prev_err = mean_err

    tf = np.eye(4, dtype=np.float64)
    tf[:3, :3] = r
    tf[:3, 3] = t
    return tf


def _compute_view_alignment_meshes(
    scan_in: trimesh.Trimesh,
    cad_in: trimesh.Trimesh,
    *,
    scan_file: str,
    cad_file: str,
    sample_count: int = 3000,
) -> Dict[str, Any]:
    """Core hollow-shell & capped-scan safe Sim(3)/SE(3) alignment mapping `scan -> cad`."""
    scan = scan_in.copy()
    cad = cad_in.copy()
    if scan.is_watertight and float(scan.volume) < 0.0:
        scan.invert()
    if cad.is_watertight and float(cad.volume) < 0.0:
        cad.invert()

    n = max(400, min(12000, int(sample_count)))
    rng = np.random.default_rng(42)

    scan_pts, scan_fidx = _fast_sample_surface(scan, n, rng)
    cad_pts, cad_fidx = _fast_sample_surface(cad, n, rng)
    scan_nrm = _outward_sampled_normals(scan, scan_fidx)
    cad_nrm = _outward_sampled_normals(cad, cad_fidx)

    scan_c = scan_pts.mean(axis=0)
    cad_c = cad_pts.mean(axis=0)
    scan_centered = scan_pts - scan_c
    cad_centered = cad_pts - cad_c

    rad_scan = float(np.median(np.linalg.norm(scan_centered, axis=1)))
    rad_cad = float(np.median(np.linalg.norm(cad_centered, axis=1)))
    if rad_scan > 1e-6 and rad_cad > 1e-6:
        s0 = rad_cad / rad_scan
    else:
        s0 = float(np.linalg.norm(cad.extents)) / max(float(np.linalg.norm(scan.extents)), 1e-6)
    s0 = float(np.clip(s0, 0.01, 100.0))

    # Build SO(3) candidate pool: 24 cube rotations + 24 PCA alignments + 24 Z yaws (15° step, upright & Rx180)
    # + canonical-frame relative transforms when available.
    oct_rots = _octahedral_rotations()
    b_scan = _principal_frame(scan_pts)
    b_cad = _principal_frame(cad_pts)
    rx180 = np.diag([1.0, -1.0, -1.0])
    rz180_4 = np.diag([-1.0, -1.0, 1.0, 1.0])

    raw_rots: List[np.ndarray] = list(oct_rots)
    for p in oct_rots:
        raw_rots.append(_project_to_so3(b_cad @ p @ b_scan.T))
    for yaw_deg in np.linspace(0.0, 345.0, 24):
        rad = math.radians(float(yaw_deg))
        c_y, s_y = math.cos(rad), math.sin(rad)
        rz = np.array([[c_y, -s_y, 0.0], [s_y, c_y, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        raw_rots.append(rz)
        raw_rots.append(rz @ rx180)

    canon_rel_tfs: List[Tuple[np.ndarray, np.ndarray]] = []
    try:
        from backend.cad_detail_vision import compute_canonical_build_transform

        scan_canon_tf, _ = compute_canonical_build_transform(scan)
        cad_canon_tf, _ = compute_canonical_build_transform(cad)
        cad_canon_inv = np.linalg.inv(cad_canon_tf)
        for mid in (np.eye(4, dtype=np.float64), rz180_4):
            rel_tf = cad_canon_inv @ mid @ scan_canon_tf
            rel_r = _project_to_so3(rel_tf[:3, :3])
            raw_rots.append(rel_r)
            canon_rel_tfs.append((rel_r, rel_tf[:3, 3].copy()))
    except Exception:
        pass

    # Deduplicate near-identical rotations within 4 degrees
    cand_rots: List[np.ndarray] = []
    for r_cand in raw_rots:
        if all(_rotation_geodesic_deg(r_cand, existing) >= 4.0 for existing in cand_rots):
            cand_rots.append(r_cand)

    # Vectorized normal-compatible asymmetric coarse scoring (65% scan->cad, 50% cad->scan)
    n_sub = min(500, n)
    scan_sub = s0 * scan_centered[:n_sub]
    cad_sub = cad_centered[:n_sub]
    scan_n_sub = scan_nrm[:n_sub]
    cad_n_sub = cad_nrm[:n_sub]
    tree_cad_sub = cKDTree(cad_sub)
    tree_scan_sub = cKDTree(scan_sub)
    k_coarse = min(6, n_sub)

    stacked_s2c = np.vstack([scan_sub @ r0.T for r0 in cand_rots])
    all_d_s2c, all_i_s2c = tree_cad_sub.query(stacked_s2c, k=k_coarse, workers=-1)
    if k_coarse == 1:
        all_d_s2c = all_d_s2c[:, None]
        all_i_s2c = all_i_s2c[:, None]
    d_s2c_grid = all_d_s2c.reshape(len(cand_rots), n_sub, k_coarse)
    i_s2c_grid = all_i_s2c.reshape(len(cand_rots), n_sub, k_coarse)

    stacked_c2s = np.vstack([cad_sub @ r0 for r0 in cand_rots])
    all_d_c2s, all_i_c2s = tree_scan_sub.query(stacked_c2s, k=k_coarse, workers=-1)
    if k_coarse == 1:
        all_d_c2s = all_d_c2s[:, None]
        all_i_c2s = all_i_c2s[:, None]
    d_c2s_grid = all_d_c2s.reshape(len(cand_rots), n_sub, k_coarse)
    i_c2s_grid = all_i_c2s.reshape(len(cand_rots), n_sub, k_coarse)

    k_sub_s2c = max(24, int(n_sub * 0.65))
    k_sub_c2s = max(24, int(n_sub * 0.50))
    nrm_penalty = max(1.0, 0.15 * max(rad_cad, 1.0))

    scored_coarse: List[Tuple[float, np.ndarray]] = []
    for idx_r, r0 in enumerate(cand_rots):
        rms_s2c = _normal_compat_trimmed_rms(
            d_s2c_grid[idx_r], i_s2c_grid[idx_r], scan_n_sub @ r0.T, cad_n_sub, k_sub_s2c, nrm_penalty
        )
        rms_c2s = _normal_compat_trimmed_rms(
            d_c2s_grid[idx_r], i_c2s_grid[idx_r], cad_n_sub @ r0, scan_n_sub, k_sub_c2s, nrm_penalty
        )
        scored_coarse.append((0.5 * (rms_s2c + rms_c2s), r0))

    scored_coarse.sort(key=lambda item: item[0])
    top_rots: List[np.ndarray] = []
    for _, r0 in scored_coarse:
        if all(_rotation_geodesic_deg(r0, sel) >= 15.0 for sel in top_rots):
            top_rots.append(r0)
            if len(top_rots) >= 6:
                break
    if len(top_rots) < 6:
        for _, r0 in scored_coarse:
            if len(top_rots) >= 6:
                break
            if all(_rotation_geodesic_deg(r0, sel) >= 1.0 for sel in top_rots):
                top_rots.append(r0)

    # Refine top diverse candidates with normal-gated Trimmed Umeyama Sim(3) ICP
    n_icp = min(2000, n)
    src_icp = scan_pts[:n_icp]
    src_n_icp = scan_nrm[:n_icp]
    cad_icp = cad_pts[:n_icp]
    cad_n_icp = cad_nrm[:n_icp]
    tree_cad_full = cKDTree(cad_pts)
    tree_scan_icp = cKDTree(src_icp)
    k_eval_s2c = max(24, int(n_icp * 0.65))
    k_eval_c2s = max(24, int(n_icp * 0.50))
    k_eval = min(6, len(cad_pts))
    k_eval_scan = min(6, len(src_icp))

    def _score_sim3(r_cur: np.ndarray, s_cur: float, t_cur: np.ndarray) -> float:
        moved = s_cur * (src_icp @ r_cur.T) + t_cur
        d_s2c, idx_s2c = tree_cad_full.query(moved, k=k_eval, workers=1)
        rms_s2c = _normal_compat_trimmed_rms(
            d_s2c, idx_s2c, src_n_icp @ r_cur.T, cad_nrm, k_eval_s2c, nrm_penalty
        )
        cad_in_scan = ((cad_icp - t_cur) / max(s_cur, 1e-12)) @ r_cur
        d_c2s_raw, idx_c2s = tree_scan_icp.query(cad_in_scan, k=k_eval_scan, workers=1)
        rms_c2s = _normal_compat_trimmed_rms(
            d_c2s_raw * s_cur, idx_c2s, cad_n_icp @ r_cur, src_n_icp, k_eval_c2s, nrm_penalty
        )
        return 0.5 * (rms_s2c + rms_c2s)

    best_score = float("inf")
    best_r = np.eye(3, dtype=np.float64)
    best_s = s0
    best_t = cad_c - s0 * scan_c

    for r0 in top_rots:
        t0 = cad_c - s0 * (r0 @ scan_c)
        r_ref, s_ref, t_ref = _trimmed_umeyama_sim3_icp(
            src_icp,
            cad_pts,
            tree_cad_full,
            r0,
            s0,
            t0,
            max_iters=30,
            trim_fraction=0.70,
            src_normals=src_n_icp,
            dst_normals=cad_nrm,
        )
        score = _score_sim3(r_ref, s_ref, t_ref)
        if score < best_score:
            best_score = score
            best_r = r_ref
            best_s = s_ref
            best_t = t_ref

    diag_scan = float(np.linalg.norm(scan.extents))
    diag_cad = float(np.linalg.norm(cad.extents))
    diag_ratio = diag_cad / max(diag_scan, 1e-6)
    same_scale = bool(0.85 <= best_s <= 1.18)
    if not same_scale and 0.85 <= diag_ratio <= 1.18:
        id_score = _score_sim3(np.eye(3, dtype=np.float64), 1.0, np.zeros(3, dtype=np.float64))
        if id_score <= max(2.5, 0.15 * max(rad_cad, 1.0)):
            same_scale = True

    rigid_4x4: Optional[np.ndarray] = None
    rot_r = best_r

    if same_scale:
        eye3 = np.eye(3, dtype=np.float64)
        zero3 = np.zeros(3, dtype=np.float64)
        rigid_candidates: List[np.ndarray] = [np.eye(4, dtype=np.float64)]
        rigid_inits: List[Tuple[np.ndarray, np.ndarray]] = [
            (eye3, zero3),
            (best_r, best_t),
            (best_r, cad_c - best_r @ scan_c),
        ]
        for r_c, t_c in canon_rel_tfs:
            rigid_inits.append((r_c, t_c))

        for r_init, t_init in rigid_inits:
            rigid_candidates.append(
                _trimmed_rigid_icp_from_init(
                    src_icp,
                    cad_pts,
                    tree_cad_full,
                    r_init,
                    t_init,
                    max_iters=30,
                    trim_fraction=0.70,
                    src_normals=src_n_icp,
                    dst_normals=cad_nrm,
                )
            )

        best_rigid_score = float("inf")
        best_rigid = rigid_candidates[0]
        id_score = float("inf")
        for idx_c, cand_tf in enumerate(rigid_candidates):
            r_cand = _project_to_so3(cand_tf[:3, :3])
            t_cand = cand_tf[:3, 3]
            sc = _score_sim3(r_cand, 1.0, t_cand)
            if idx_c == 0:
                id_score = sc
            if sc < best_rigid_score:
                best_rigid_score = sc
                best_rigid = np.eye(4, dtype=np.float64)
                best_rigid[:3, :3] = r_cand
                best_rigid[:3, 3] = t_cand

        # Guard centered/symmetric parts with asymmetric face offsets against drifting off Identity
        k_guard_s2c = max(24, int(n_icp * 0.85))
        d_id_s2c, idx_id_s2c = tree_cad_full.query(src_icp, k=k_eval, workers=1)
        id_rms_85 = _normal_compat_trimmed_rms(
            d_id_s2c, idx_id_s2c, src_n_icp, cad_nrm, k_guard_s2c, nrm_penalty
        )
        id_med_s2c = float(np.median(d_id_s2c[:, 0] if d_id_s2c.ndim > 1 else d_id_s2c))
        best_r_cand = best_rigid[:3, :3]
        best_t_cand = best_rigid[:3, 3]
        moved_best = (src_icp @ best_r_cand.T) + best_t_cand
        d_b_s2c, idx_b_s2c = tree_cad_full.query(moved_best, k=k_eval, workers=1)
        best_rms_85 = _normal_compat_trimmed_rms(
            d_b_s2c, idx_b_s2c, src_n_icp @ best_r_cand.T, cad_nrm, k_guard_s2c, nrm_penalty
        )
        if id_score <= best_rigid_score + 1e-3 or (id_med_s2c <= 2.5 and best_rms_85 >= id_rms_85 - 1e-3):
            best_rigid = np.eye(4, dtype=np.float64)

        rigid_4x4 = best_rigid
        rot_r = _project_to_so3(rigid_4x4[:3, :3])

    rot_4x4 = np.eye(4, dtype=np.float64)
    rot_4x4[:3, :3] = _project_to_so3(rot_r)

    # Exact point-to-triangle bidirectional error in CAD millimeters after alignment
    n_dist = min(2500, n)
    if same_scale and rigid_4x4 is not None:
        eval_s = 1.0
        eval_r = rigid_4x4[:3, :3]
        eval_t = rigid_4x4[:3, 3]
    else:
        eval_s = best_s
        eval_r = best_r
        eval_t = best_t

    scan_aligned_pts = eval_s * (scan_pts[:n_dist] @ eval_r.T) + eval_t
    d_s2c_exact = _surface_to_mesh_distances(
        scan_aligned_pts, cad_pts, cad_fidx, cad.triangles, k_candidates=4, tree=tree_cad_full
    )
    sim_tf = np.eye(4, dtype=np.float64)
    sim_tf[:3, :3] = eval_s * eval_r
    sim_tf[:3, 3] = eval_t
    scan_sim_mesh = scan.copy()
    scan_sim_mesh.apply_transform(sim_tf)
    scan_sim_pts = eval_s * (scan_pts @ eval_r.T) + eval_t
    d_c2s_exact = _surface_to_mesh_distances(
        cad_pts[:n_dist], scan_sim_pts, scan_fidx, scan_sim_mesh.triangles, k_candidates=4
    )
    all_aligned_d = np.concatenate([d_s2c_exact, d_c2s_exact])
    med_in_cad_mm = float(np.median(all_aligned_d))
    p95_in_cad_mm = float(np.percentile(all_aligned_d, 95))

    return {
        "alignment_version": _CAD_VIEW_ALIGNMENT_VERSION,
        "scan_to_cad_rotation": [[round(float(v), 6) for v in row] for row in rot_4x4.tolist()],
        "scan_to_cad_rigid": (
            [[round(float(v), 6) for v in row] for row in rigid_4x4.tolist()]
            if rigid_4x4 is not None
            else None
        ),
        "scale_ratio": round(float(best_s), 6),
        "same_scale": same_scale,
        "aligned_median_mm": round(med_in_cad_mm, 3),
        "aligned_p95_mm": round(p95_in_cad_mm, 3),
        "scan_file": scan_file,
        "cad_file": cad_file,
    }


def compute_cad_view_alignment(
    scan_path: str,
    cad_path: str,
    sample_count: int = 3000,
) -> Dict[str, Any]:
    """Estimate scale-invariant Sim(3) alignment mapping `scan -> cad` for honest 3D viewer angle sync.

    When the raw scan and CAD share approximately the same scale (`0.85 <= s <= 1.18`),
    returns both pure SO(3) `scan_to_cad_rotation` and full rigid SE(3) `scan_to_cad_rigid`.
    When scales diverge (e.g. uncalibrated 2x-5x scan vs caliper-scaled CAD), returns
    `scan_to_cad_rigid = None` and pure SO(3) `scan_to_cad_rotation` so the viewer aligns
    angles without distorting the raw scan's millimeters.
    """
    scan = _load_trimesh(scan_path)
    cad = _load_trimesh(cad_path)
    return _compute_view_alignment_meshes(
        scan,
        cad,
        scan_file=Path(scan_path).name,
        cad_file=Path(cad_path).name,
        sample_count=sample_count,
    )


def _weighted_quantile(values: np.ndarray, weights: np.ndarray, q: float) -> float:
    """Compute a weighted quantile `q in [0, 1]` on 1D non-negative weights."""
    v = np.asarray(values, dtype=np.float64)
    w = np.maximum(np.asarray(weights, dtype=np.float64), 0.0)
    if len(v) == 0 or float(np.sum(w)) <= 1e-12:
        return float(np.quantile(v, q)) if len(v) else 0.0
    order = np.argsort(v)
    v_s = v[order]
    cdf = np.cumsum(w[order])
    cdf /= cdf[-1]
    idx = int(np.searchsorted(cdf, q, side="left"))
    idx = min(max(idx, 0), len(v_s) - 1)
    return float(v_s[idx])


def _load_seam_confidence(scan_path: str | Path, vertex_count: int) -> Optional[np.ndarray]:
    """Load `stitch_seam_confidence.bin` next to `scan_path` if present, safe, and matching `vertex_count`."""
    try:
        sp = Path(scan_path).expanduser().resolve()
        conf_path = sp.parent / "stitch_seam_confidence.bin"
        if not conf_path.is_file() or conf_path.is_symlink():
            return None
        raw = np.fromfile(str(conf_path), dtype="<f4")
        if len(raw) != vertex_count:
            return None
        if not np.all(np.isfinite(raw)):
            return None
        return np.clip(raw.astype(np.float64), 0.0, 1.0)
    except Exception:
        return None


def _closest_surface_points_and_faces(
    query_pts: np.ndarray,
    ref_pts: np.ndarray,
    ref_face_idx: np.ndarray,
    ref_triangles: np.ndarray,
    k_candidates: int = 6,
    *,
    tree: Optional[cKDTree] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return `(closest_points, distances, best_face_indices)` against `k_candidates` nearest triangles."""
    if tree is None:
        tree = cKDTree(ref_pts)
    k = min(k_candidates, len(ref_pts))
    workers = -1 if len(query_pts) >= 2000 else 1
    _, nn = tree.query(query_pts, k=k, workers=workers)
    if k == 1:
        nn = nn[:, None]
    cand_fidx = ref_face_idx[nn]

    best_d = np.full(len(query_pts), np.inf, dtype=np.float64)
    best_cp = np.zeros_like(query_pts, dtype=np.float64)
    best_fi = np.zeros(len(query_pts), dtype=np.int64)

    for j in range(k):
        f_j = cand_fidx[:, j]
        if j == 0:
            cp = trimesh.triangles.closest_point(ref_triangles[f_j], query_pts)
            d = np.linalg.norm(query_pts - cp, axis=1)
            best_d = d
            best_cp = cp
            best_fi = f_j
        else:
            is_new = np.all(cand_fidx[:, :j] != f_j[:, None], axis=1)
            idx_new = np.flatnonzero(is_new)
            if len(idx_new) == 0:
                continue
            q_sub = query_pts[idx_new]
            cp = trimesh.triangles.closest_point(ref_triangles[f_j[idx_new]], q_sub)
            d_sub = np.linalg.norm(q_sub - cp, axis=1)
            better = d_sub < best_d[idx_new]
            if np.any(better):
                upd = idx_new[better]
                best_d[upd] = d_sub[better]
                best_cp[upd] = cp[better]
                best_fi[upd] = f_j[upd]

    # Guard against sparse large-triangle corners (e.g. big flat box faces) where the k nearest
    # sampled points can miss the closest triangle edge: re-check only isolated outliers > 0.5 mm.
    outliers = np.flatnonzero(best_d > 0.5)
    if 0 < len(outliers) <= max(200, int(0.03 * len(query_pts))):
        if len(ref_triangles) <= 500:
            q_out = query_pts[outliers]
            for f_idx in range(len(ref_triangles)):
                tri_rep = np.broadcast_to(ref_triangles[f_idx], (len(q_out), 3, 3))
                cp = trimesh.triangles.closest_point(tri_rep, q_out)
                d_sub = np.linalg.norm(q_out - cp, axis=1)
                better = d_sub < best_d[outliers]
                if np.any(better):
                    upd = outliers[better]
                    best_d[upd] = d_sub[better]
                    best_cp[upd] = cp[better]
                    best_fi[upd] = f_idx
        elif len(ref_pts) > k:
            k2 = min(48, len(ref_pts))
            _, nn2 = tree.query(query_pts[outliers], k=k2, workers=1)
            if k2 == 1:
                nn2 = nn2[:, None]
            cand2 = ref_face_idx[nn2]
            prev = cand_fidx[outliers]
            for j in range(k2):
                f_j = cand2[:, j]
                seen_prev = np.any(prev == f_j[:, None], axis=1)
                if j > 0:
                    seen_prev = seen_prev | np.any(cand2[:, :j] == f_j[:, None], axis=1)
                sub_pos = np.flatnonzero(~seen_prev)
                if len(sub_pos) == 0:
                    continue
                q_idx = outliers[sub_pos]
                cp = trimesh.triangles.closest_point(ref_triangles[f_j[sub_pos]], query_pts[q_idx])
                d_sub = np.linalg.norm(query_pts[q_idx] - cp, axis=1)
                better = d_sub < best_d[q_idx]
                if np.any(better):
                    upd = q_idx[better]
                    best_d[upd] = d_sub[better]
                    best_cp[upd] = cp[better]
                    best_fi[upd] = f_j[sub_pos][better]

    return best_cp, best_d, best_fi


def _reject_symlink_and_ancestors(raw_path: Path, *, field_name: str) -> None:
    """Reject symlinked path or non-root ancestor directories BEFORE resolve()/open()."""
    if raw_path.is_symlink():
        raise ValueError(f"Refusing symlinked {field_name}: {raw_path.name}")
    for anc in raw_path.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        if anc.is_symlink():
            raise ValueError(f"Refusing symlinked ancestor directory for {field_name}: {raw_path.name}")


def _parse_aabb_box(item: Any) -> Optional[Tuple[np.ndarray, np.ndarray]]:
    """Parse a 3D AABB from `[x0,y0,z0,x1,y1,z1]`, `[[x0,y0,z0],[x1,y1,z1]]`, or dict box formats."""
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
            lo = vals[:3]
            hi = vals[3:]
            return np.minimum(lo, hi), np.maximum(lo, hi)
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


def _dedupe_aabb_boxes(boxes: Sequence[Tuple[np.ndarray, np.ndarray]]) -> List[Tuple[np.ndarray, np.ndarray]]:
    seen: set[Tuple[float, ...]] = set()
    out: List[Tuple[np.ndarray, np.ndarray]] = []
    for lo, hi in boxes:
        key = tuple(round(float(v), 5) for v in (*lo.tolist(), *hi.tolist()))
        if key not in seen:
            seen.add(key)
            out.append((lo, hi))
    return out


def _load_confidence_ignore_boxes(confidence_json_path: Optional[str | Path]) -> List[Tuple[np.ndarray, np.ndarray]]:
    """Load untrusted/ignore AABB boxes from `scan_confidence.json` with pre-resolve symlink & 16 MiB checks."""
    if confidence_json_path is None:
        return []
    raw_str = str(confidence_json_path).strip()
    if not raw_str:
        return []
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_str):
        raise ValueError("confidence_json_path must not contain control characters")
    raw_p = Path(raw_str).expanduser()
    _reject_symlink_and_ancestors(raw_p, field_name="confidence_json_path")
    resolved = raw_p.resolve()
    if resolved.is_symlink():
        raise ValueError(f"Refusing symlinked confidence_json_path: {raw_p.name}")
    if not resolved.is_file():
        raise FileNotFoundError(f"confidence_json_path not found: {resolved}")
    st = resolved.stat()
    if st.st_size > MAX_CONFIDENCE_JSON_BYTES:
        raise ValueError(
            f"confidence_json_path exceeds maximum allowed size ({MAX_CONFIDENCE_JSON_BYTES // (1024 * 1024)} MiB)"
        )
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in confidence_json_path: {exc}") from exc

    raw_items: List[Any] = []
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
        raise ValueError("confidence_json_path must contain a JSON object or array")

    parsed: List[Tuple[np.ndarray, np.ndarray]] = []
    for item in raw_items:
        box = _parse_aabb_box(item)
        if box is not None:
            parsed.append(box)
    return _dedupe_aabb_boxes(parsed)


def _outward_face_normals(mesh: trimesh.Trimesh) -> np.ndarray:
    """Return unit outward face normals for all faces of `mesh`."""
    fn = np.asarray(mesh.face_normals, dtype=np.float64).copy()
    if mesh.is_watertight and float(mesh.volume) < 0.0:
        fn *= -1.0
    lens = np.linalg.norm(fn, axis=1, keepdims=True)
    return np.divide(fn, np.maximum(lens, 1e-12))


def _assign_semantic_regions(normals: np.ndarray) -> np.ndarray:
    """Assign unit normals to `_SEMANTIC_REGIONS` indices (0..5)."""
    if len(normals) == 0:
        return np.empty(0, dtype=np.int64)
    dots = normals @ _SEMANTIC_REGION_DIRS.T
    return np.argmax(dots, axis=1).astype(np.int64)


def _compute_signed_regions_and_hotspots(
    cad_pts: np.ndarray,
    cad_nrm: np.ndarray,
    cad_cp: np.ndarray,
    cad_d: np.ndarray,
    cad_ref_nrm: np.ndarray,
    scan_pts: np.ndarray,
    scan_nrm: np.ndarray,
    scan_cp: np.ndarray,
    scan_d: np.ndarray,
    scan_ref_nrm: np.ndarray,
    part_diag_mm: float,
    max_hotspots: int = 5,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """Compute signed per-region summary (`+` CAD proud, `-` CAD recessed) and top-K localized hotspot clusters."""
    # CAD -> Scan signed deviations (+ = CAD proud of scan, - = CAD recessed inside scan)
    if len(cad_pts) > 0:
        diff_c = cad_pts - cad_cp
        proj_c = np.einsum("ij,ij->i", diff_c, cad_ref_nrm)
        amb_c = np.abs(proj_c) < (1e-3 * np.maximum(cad_d, 1e-6))
        if np.any(amb_c):
            proj_c = np.where(amb_c, np.einsum("ij,ij->i", diff_c, cad_nrm), proj_c)
        signed_c = np.where(cad_d < 1e-6, 0.0, np.where(proj_c >= 0.0, 1.0, -1.0) * cad_d)
        reg_c = _assign_semantic_regions(cad_nrm)
    else:
        signed_c = np.empty(0, dtype=np.float64)
        reg_c = np.empty(0, dtype=np.int64)

    # Scan -> CAD signed deviations (flipped sign so + = CAD proud, - = CAD recessed)
    if len(scan_pts) > 0:
        diff_s = scan_pts - scan_cp
        proj_s = np.einsum("ij,ij->i", diff_s, scan_ref_nrm)
        amb_s = np.abs(proj_s) < (1e-3 * np.maximum(scan_d, 1e-6))
        if np.any(amb_s):
            proj_s = np.where(amb_s, np.einsum("ij,ij->i", diff_s, scan_nrm), proj_s)
        signed_s = np.where(scan_d < 1e-6, 0.0, np.where(proj_s >= 0.0, -1.0, 1.0) * scan_d)
        reg_s = _assign_semantic_regions(scan_nrm)
    else:
        signed_s = np.empty(0, dtype=np.float64)
        reg_s = np.empty(0, dtype=np.int64)

    all_pts = np.vstack([cad_pts, scan_pts]) if (len(cad_pts) and len(scan_pts)) else (cad_pts if len(cad_pts) else scan_pts)
    all_signed = np.concatenate([signed_c, signed_s])
    all_reg = np.concatenate([reg_c, reg_s])

    region_summary: Dict[str, Dict[str, Any]] = {}
    name_to_idx = {name: idx for idx, name in enumerate(_SEMANTIC_REGIONS)}
    for rname in _REGION_SUMMARY_ORDER:
        r_idx = name_to_idx[rname]
        vals = all_signed[all_reg == r_idx]
        if len(vals) == 0:
            region_summary[rname] = {
                "sample_count": 0,
                "signed_median_mm": 0.0,
                "signed_mean_mm": 0.0,
                "abs_p95_mm": 0.0,
                "signed_min_mm": 0.0,
                "signed_max_mm": 0.0,
                "direction": "flush",
            }
            continue
        med_v = float(np.median(vals))
        mean_v = float(np.mean(vals))
        abs_p95 = float(np.percentile(np.abs(vals), 95))
        min_v = float(np.min(vals))
        max_v = float(np.max(vals))
        if med_v > 0.1 or (abs(med_v) <= 0.1 and mean_v > 0.15):
            direction = "proud"
        elif med_v < -0.1 or (abs(med_v) <= 0.1 and mean_v < -0.15):
            direction = "recessed"
        else:
            direction = "flush"
        region_summary[rname] = {
            "sample_count": int(len(vals)),
            "signed_median_mm": round(med_v, 3),
            "signed_mean_mm": round(mean_v, 3),
            "abs_p95_mm": round(abs_p95, 3),
            "signed_min_mm": round(min_v, 3),
            "signed_max_mm": round(max_v, 3),
            "direction": direction,
        }

    # Localized worst hotspot clusters (connected-component clustering per semantic region & sign)
    hotspots: List[Dict[str, Any]] = []
    if len(all_signed) > 0:
        abs_all = np.abs(all_signed)
        cand_mask = abs_all >= 0.15
        if np.any(cand_mask):
            link_r = float(np.clip(part_diag_mm * 0.08, 3.0, 20.0))
            raw_clusters: List[Dict[str, Any]] = []

            for r_idx, r_name in enumerate(_SEMANTIC_REGIONS):
                for is_proud in (True, False):
                    if is_proud:
                        g_mask = cand_mask & (all_reg == r_idx) & (all_signed >= 0.0)
                    else:
                        g_mask = cand_mask & (all_reg == r_idx) & (all_signed < 0.0)
                    g_idx = np.flatnonzero(g_mask)
                    if len(g_idx) == 0:
                        continue

                    # Keep spatial uniformity when downsampling large uniform faces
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
                        raw_clusters.append(
                            {
                                "center_xyz_mm": [round(float(v), 2) for v in center.tolist()],
                                "signed_mm": round(rep_signed, 3),
                                "abs_mm": round(abs(rep_signed), 3),
                                "direction": "proud" if rep_signed >= 0.0 else "recessed",
                                "region": r_name,
                                "sample_count": int(len(mem) * stride),
                            }
                        )

            raw_clusters.sort(key=lambda h: (-h["abs_mm"], -h["sample_count"], h["region"], h["direction"]))
            hotspots = raw_clusters[:max_hotspots]

    return region_summary, hotspots


def _uniform_scale_mesh_copy(mesh: trimesh.Trimesh, scale: float) -> trimesh.Trimesh:
    """Return a copy of `mesh` scaled uniformly around its XY centroid and Z_min base."""
    s = float(scale)
    if not math.isfinite(s) or s < 0.05 or s > 20.0:
        raise ValueError(f"expected_scale must be between 0.05 and 20.0 (got {scale})")
    out = mesh.copy()
    if abs(s - 1.0) <= 1e-6 or len(out.vertices) == 0:
        return out
    verts = np.asarray(out.vertices, dtype=np.float64).copy()
    bounds = out.bounds
    xy_center = (bounds[0, :2] + bounds[1, :2]) * 0.5
    z_min = float(bounds[0, 2])
    verts[:, :2] = (verts[:, :2] - xy_center) * s + xy_center
    verts[:, 2] = (verts[:, 2] - z_min) * s
    out.vertices = verts
    return out


def compute_cad_deviation_mesh(
    scan_path: str,
    cad_path: str,
    *,
    align_icp: bool = True,
    expected_scale: float = 1.0,
) -> Tuple[Dict[str, Any], bytes, bytes]:
    """Build an indexed CAD mesh + per-vertex little-endian Float32 signed deviation array (mm).

    Sign convention:
      - `+` (positive): CAD vertex is proud of (outside) the scan surface.
      - `-` (negative): CAD vertex is recessed inside the scan surface.

    Packed binary geometry layout (`geometry_bytes`, little-endian):
      - bytes `[0..4)`: `uint32` `vertex_count` (`V`)
      - bytes `[4..8)`: `uint32` `face_count` (`F`)
      - bytes `[8 .. 8 + 12*V)`: `float32[3 * V]` vertices in mm `[x0, y0, z0, ...]`
      - bytes `[8 + 12*V .. 8 + 12*V + 12*F)`: `uint32[3 * F]` triangle indices `[i0, i1, i2, ...]`

    Packed binary deviation values (`values_bytes`, little-endian):
      - `float32[V]` signed mm per vertex (`len == 4 * V`).
    """
    eff_scale = float(expected_scale)
    if not math.isfinite(eff_scale) or eff_scale < 0.05 or eff_scale > 20.0:
        raise ValueError(f"expected_scale must be between 0.05 and 20.0 (got {expected_scale})")
    scan = _load_trimesh(scan_path).copy()
    if abs(eff_scale - 1.0) > 1e-4:
        scan = _uniform_scale_mesh_copy(scan, eff_scale)
    cad = _load_trimesh(cad_path).copy()
    if scan.is_watertight and float(scan.volume) < 0.0:
        scan.invert()
    if cad.is_watertight and float(cad.volume) < 0.0:
        cad.invert()

    rng = np.random.default_rng(42)
    n_ref = max(12_000, min(40_000, len(scan.faces) * 2))
    scan_pts, scan_fidx = _fast_sample_surface(scan, n_ref, rng)
    cad_pts_sample, cad_fidx_sample = _fast_sample_surface(cad, min(10_000, max(2000, len(cad.faces) * 2)), rng)

    scan_aligned = scan
    va_for_viewer: Optional[Dict[str, Any]] = None
    if align_icp:
        va = _compute_view_alignment_meshes(
            scan,
            cad,
            scan_file=Path(scan_path).name,
            cad_file=Path(cad_path).name,
            sample_count=3000,
        )
        applied_tf = np.eye(4, dtype=np.float64)
        used_va_rigid = False
        if va.get("same_scale") and va.get("scan_to_cad_rigid") is not None:
            tf_cand = np.asarray(va["scan_to_cad_rigid"], dtype=np.float64)
            sub_s = scan_pts[: min(500, len(scan_pts))]
            cad_tree_tmp = cKDTree(cad_pts_sample)
            pre_d = _surface_to_mesh_distances(sub_s, cad_pts_sample, cad_fidx_sample, cad.triangles, k_candidates=4, tree=cad_tree_tmp)
            post_s = (sub_s @ tf_cand[:3, :3].T) + tf_cand[:3, 3]
            post_d = _surface_to_mesh_distances(post_s, cad_pts_sample, cad_fidx_sample, cad.triangles, k_candidates=4, tree=cad_tree_tmp)
            pre_rms = float(np.sqrt(np.mean(pre_d * pre_d)))
            post_rms = float(np.sqrt(np.mean(post_d * post_d)))
            if post_rms < pre_rms - 1e-3 and float(np.median(post_d)) <= float(np.median(pre_d)) + 1e-3:
                applied_tf = tf_cand
                used_va_rigid = True
            if used_va_rigid:
                scan_aligned = scan.copy()
                scan_aligned.apply_transform(applied_tf)
                scan_pts = (scan_pts @ applied_tf[:3, :3].T) + applied_tf[:3, 3]
            if abs(eff_scale - 1.0) <= 1e-4:
                va_for_viewer = dict(va)
                if not used_va_rigid:
                    eye_list = [[round(float(v), 6) for v in row] for row in np.eye(4, dtype=np.float64).tolist()]
                    va_for_viewer["scan_to_cad_rigid"] = eye_list
                    va_for_viewer["scan_to_cad_rotation"] = eye_list
        else:
            sub_n = min(2500, len(scan_pts), len(cad_pts_sample))
            idx_s = rng.choice(len(scan_pts), size=sub_n, replace=False)
            idx_c = rng.choice(len(cad_pts_sample), size=sub_n, replace=False)
            sub_s = scan_pts[idx_s]
            sub_c = cad_pts_sample[idx_c]
            scan_n_sub = _outward_sampled_normals(scan, scan_fidx[idx_s])
            cad_n_sub = _outward_sampled_normals(cad, cad_fidx_sample[idx_c])
            cad_tree_tmp = cKDTree(cad_pts_sample)
            tf_s2c, _ = _trimmed_svd_icp(sub_s, sub_c, src_normals=scan_n_sub, dst_normals=cad_n_sub)
            pre_d = _surface_to_mesh_distances(sub_s[:500], cad_pts_sample, cad_fidx_sample, cad.triangles, k_candidates=4, tree=cad_tree_tmp)
            post_s = (sub_s[:500] @ tf_s2c[:3, :3].T) + tf_s2c[:3, 3]
            post_d = _surface_to_mesh_distances(post_s, cad_pts_sample, cad_fidx_sample, cad.triangles, k_candidates=4, tree=cad_tree_tmp)
            pre_rms = float(np.sqrt(np.mean(pre_d * pre_d)))
            post_rms = float(np.sqrt(np.mean(post_d * post_d)))
            if post_rms < pre_rms - 1e-3 and float(np.median(post_d)) <= float(np.median(pre_d)) + 1e-3:
                scan_aligned = scan.copy()
                scan_aligned.apply_transform(tf_s2c)
                scan_pts = (scan_pts @ tf_s2c[:3, :3].T) + tf_s2c[:3, 3]
            if abs(eff_scale - 1.0) <= 1e-4:
                va_for_viewer = dict(va)

    cad_verts = np.asarray(cad.vertices, dtype=np.float64)
    cad_faces = np.asarray(cad.faces, dtype=np.uint32)
    v_count = int(len(cad_verts))
    f_count = int(len(cad_faces))

    scan_tree = cKDTree(scan_pts)
    closest_pts, unsigned_d, best_fi = _closest_surface_points_and_faces(
        cad_verts, scan_pts, scan_fidx, scan_aligned.triangles, k_candidates=6, tree=scan_tree
    )

    scan_fn = np.asarray(scan_aligned.face_normals, dtype=np.float64)
    n_at_cp = scan_fn[best_fi]
    diff = cad_verts - closest_pts
    proj = np.sum(diff * n_at_cp, axis=1)

    # Disambiguate sharp edges/corners where closest-triangle normal is nearly orthogonal to `diff`
    ambiguous = np.abs(proj) < (1e-3 * np.maximum(unsigned_d, 1e-6))
    if np.any(ambiguous):
        cad_vn = np.asarray(cad.vertex_normals, dtype=np.float64)
        proj = np.where(ambiguous, np.sum(diff * cad_vn, axis=1), proj)

    # Watertight fallback for interior/exterior sign consistency when vertices lie far inside scan
    if scan_aligned.is_watertight:
        # Use signed normal projection everywhere; clamp tiny numerical noise (<1e-6 mm) to 0
        pass

    sign = np.where(proj >= 0.0, 1.0, -1.0)
    signed_f64 = np.where(unsigned_d < 1e-6, 0.0, sign * unsigned_d)
    signed_f32 = np.ascontiguousarray(signed_f64, dtype="<f4")

    verts_f32 = np.ascontiguousarray(cad_verts, dtype="<f4")
    faces_u32 = np.ascontiguousarray(cad_faces, dtype="<u4")
    header = struct.pack("<II", v_count, f_count)
    geometry_bytes = header + verts_f32.tobytes() + faces_u32.tobytes()
    values_bytes = signed_f32.tobytes()

    mesh_hash = hashlib.sha256(geometry_bytes).hexdigest()[:16]
    abs_d = np.abs(signed_f64)
    seam_conf_avail = _load_seam_confidence(scan_path, len(scan.vertices)) is not None

    meta: Dict[str, Any] = {
        "alignment_version": _CAD_VIEW_ALIGNMENT_VERSION,
        "mesh_hash": mesh_hash,
        "vertex_count": v_count,
        "face_count": f_count,
        "units": "mm",
        "expected_scale": round(eff_scale, 6),
        "p95_mm": round(float(np.percentile(abs_d, 95)), 4),
        "median_mm": round(float(np.median(abs_d)), 4),
        "signed_min_mm": round(float(np.min(signed_f64)), 4),
        "signed_max_mm": round(float(np.max(signed_f64)), 4),
        "sign_convention": "+ = CAD proud of scan, - = CAD recessed inside scan",
        "seam_confidence_available": bool(seam_conf_avail),
        "scan_file": Path(scan_path).name,
        "cad_file": Path(cad_path).name,
        "geometry_format": {
            "endianness": "little",
            "header_bytes": 8,
            "header_fields": ["uint32 vertex_count", "uint32 face_count"],
            "vertices_offset_bytes": 8,
            "vertices_dtype": "float32",
            "vertices_stride": 3,
            "indices_offset_bytes": 8 + (12 * v_count),
            "indices_dtype": "uint32",
            "indices_stride": 3,
            "total_bytes": len(geometry_bytes),
            "values_dtype": "float32",
            "values_total_bytes": len(values_bytes),
        },
    }
    if va_for_viewer is not None:
        meta["view_alignment"] = va_for_viewer
    return meta, geometry_bytes, values_bytes


def compare_cad_to_scan(
    scan_path: str,
    cad_path: str,
    align_icp: bool = True,
    sample_count: int = 15000,
    expected_scale: float = 1.0,
    edit_zones: Optional[Sequence[Dict[str, Any]]] = None,
    confidence_json_path: Optional[str] = None,
    exclude_boxes: Optional[Sequence[Any]] = None,
    outer_skin_only: bool = False,
) -> Dict[str, Any]:
    """Align CAD to scan (optional normal-gated trimmed SVD ICP) and compute exact point-to-surface deviation statistics."""
    eff_scale = float(expected_scale)
    if not math.isfinite(eff_scale) or eff_scale < 0.05 or eff_scale > 20.0:
        raise ValueError(f"expected_scale must be between 0.05 and 20.0 (got {expected_scale})")

    # Validate & parse confidence/exclude boxes up front (pre-resolve symlink check + 16 MiB cap)
    conf_boxes: List[Tuple[np.ndarray, np.ndarray]] = _load_confidence_ignore_boxes(confidence_json_path)
    if exclude_boxes is not None:
        extra_parsed: List[Tuple[np.ndarray, np.ndarray]] = []
        for item in exclude_boxes:
            box = _parse_aabb_box(item)
            if box is not None:
                extra_parsed.append(box)
        conf_boxes = _dedupe_aabb_boxes([*conf_boxes, *extra_parsed])

    scan = _load_trimesh(scan_path)
    if abs(eff_scale - 1.0) > 1e-4:
        scan = _uniform_scale_mesh_copy(scan, eff_scale)
    cad = _load_trimesh(cad_path)
    n = max(500, min(50000, int(sample_count)))

    part_diag_mm = float(np.linalg.norm(scan.extents))
    if part_diag_mm <= 200.0:
        tol_scale = max(1.0, eff_scale)
    else:
        tol_scale = max(1.0, eff_scale, min(2.0, part_diag_mm / 200.0))

    rng = np.random.default_rng(42)
    scan_pts, scan_fidx = _fast_sample_surface(scan, n, rng)
    cad_pts, cad_fidx = _fast_sample_surface(cad, n, rng)
    scan_fn = _outward_face_normals(scan)
    cad_fn0 = _outward_face_normals(cad)
    scan_tree = cKDTree(scan_pts)
    scan_tris = scan.triangles

    icp_applied = False
    cad_aligned = cad
    tf_used = np.eye(4, dtype=np.float64)
    if align_icp:
        sub_n = min(3000, n)
        sub_idx_c = rng.choice(n, size=sub_n, replace=False)
        sub_idx_s = rng.choice(n, size=sub_n, replace=False)
        extra_rots: List[np.ndarray] = []
        try:
            from backend.cad_detail_vision import compute_canonical_build_transform

            canon_tf, canon_yaw = compute_canonical_build_transform(scan)
            if abs(canon_yaw) > 0.5:
                extra_rots.append(np.asarray(canon_tf[:3, :3], dtype=np.float64).T)
        except Exception:
            pass
        tf, _ = _trimmed_svd_icp(
            cad_pts[sub_idx_c],
            scan_pts[sub_idx_s],
            extra_rotations=extra_rots,
            src_normals=cad_fn0[cad_fidx[sub_idx_c]],
            dst_normals=scan_fn[scan_fidx[sub_idx_s]],
        )
        # Only accept ICP transform if it improves or preserves alignment (avoids tiny sampling jitter on already-aligned meshes)
        pre_d = _surface_to_mesh_distances(cad_pts[sub_idx_c[:500]], scan_pts, scan_fidx, scan_tris, k_candidates=4, tree=scan_tree)
        post_pts = (cad_pts[sub_idx_c[:500]] @ tf[:3, :3].T) + tf[:3, 3]
        post_d = _surface_to_mesh_distances(post_pts, scan_pts, scan_fidx, scan_tris, k_candidates=4, tree=scan_tree)
        if float(np.median(post_d)) < float(np.median(pre_d)) - 1e-3:
            cad_pts = (cad_pts @ tf[:3, :3].T) + tf[:3, 3]
            cad_aligned = cad.copy()
            cad_aligned.apply_transform(tf)
            tf_used = tf
        icp_applied = True

    cad_fn = _outward_face_normals(cad_aligned)

    # Full unmasked bidirectional point-to-surface distances + closest points/faces
    cp_c2s_all, d_c2s_all, fi_c2s_all = _closest_surface_points_and_faces(
        cad_pts, scan_pts, scan_fidx, scan_tris, k_candidates=6, tree=scan_tree
    )
    cp_s2c_all, d_s2c_all, fi_s2c_all = _closest_surface_points_and_faces(
        scan_pts, cad_pts, cad_fidx, cad_aligned.triangles, k_candidates=6
    )

    raw_all_dists = np.concatenate([d_c2s_all, d_s2c_all])
    raw_unmasked_metrics = {
        "median_mm": round(float(np.median(raw_all_dists)), 3),
        "p95_mm": round(float(np.percentile(raw_all_dists, 95)), 3),
        "max_mm": round(float(np.max(raw_all_dists)), 3),
    }

    # Confidence / exclude_boxes masking
    cad_keep_mask = np.ones(len(cad_pts), dtype=bool)
    scan_keep_mask = np.ones(len(scan_pts), dtype=bool)
    confidence_excluded_points = 0
    if conf_boxes:
        cad_in_conf = np.zeros(len(cad_pts), dtype=bool)
        scan_in_conf = np.zeros(len(scan_pts), dtype=bool)
        for lo, hi in conf_boxes:
            cad_in_conf |= np.all((cad_pts >= lo) & (cad_pts <= hi), axis=1)
            scan_in_conf |= np.all((scan_pts >= lo) & (scan_pts <= hi), axis=1)
        if np.any(~cad_in_conf) and np.any(~scan_in_conf):
            cad_keep_mask = ~cad_in_conf
            scan_keep_mask = ~scan_in_conf
            confidence_excluded_points = int(np.sum(cad_in_conf)) + int(np.sum(scan_in_conf))

    # H6: Detect open-bottom mat scans (non-watertight scan with no downward-facing bottom surface
    # near scan_z_min) so a perfect watertight CAD model isn't falsely graded FAIL on its unscanned base!
    scan_z_min = float(np.min(scan_pts[:, 2]))
    bottom_band_mm = 1.5 * eff_scale
    scan_bottom_down = (scan_pts[:, 2] <= scan_z_min + bottom_band_mm) & (scan_fn[scan_fidx, 2] < -0.75)
    scan_has_open_bottom = (not bool(scan.is_watertight)) and (float(np.mean(scan_bottom_down)) < 0.015)

    open_bottom_excluded = 0
    if scan_has_open_bottom:
        cad_bottom_cap = cad_keep_mask & (cad_pts[:, 2] <= scan_z_min + bottom_band_mm) & (cad_fn[cad_fidx, 2] < -0.75)
        keep_after_ob = cad_keep_mask & (~cad_bottom_cap)
        if int(np.sum(keep_after_ob)) >= max(200, int(0.2 * len(cad_pts))):
            open_bottom_excluded = int(np.sum(cad_bottom_cap))
            cad_keep_mask = keep_after_ob

    cad_eval_pts = cad_pts[cad_keep_mask]
    cad_eval_fidx = cad_fidx[cad_keep_mask]
    d_c2s_eval = d_c2s_all[cad_keep_mask]
    cp_c2s_eval = cp_c2s_all[cad_keep_mask]
    fi_c2s_eval = fi_c2s_all[cad_keep_mask]

    scan_eval_pts = scan_pts[scan_keep_mask]
    scan_eval_fidx = scan_fidx[scan_keep_mask]
    d_s2c_eval = d_s2c_all[scan_keep_mask]
    cp_s2c_eval = cp_s2c_all[scan_keep_mask]
    fi_s2c_eval = fi_s2c_all[scan_keep_mask]

    # Single-sided / hollow-shell & outer-skin classification:
    # Exclude only unobserved interior cavity walls (opposite normal OR non-aligned face strictly behind
    # the observed outer scan surface); keep proud vertical ribs/fins and angled outer protrusions graded!
    _, nearest_scan_idx = scan_tree.query(cad_eval_pts, workers=1)
    cad_n_eval = cad_fn[cad_eval_fidx]
    nearest_scan_n = scan_fn[scan_fidx[nearest_scan_idx]]
    normal_dots = np.einsum("ij,ij->i", cad_n_eval, nearest_scan_n)
    signed_outward = np.einsum("ij,ij->i", cad_eval_pts - scan_pts[nearest_scan_idx], nearest_scan_n)
    aligned_cad_mask = normal_dots >= 0.5
    opposite_cad_mask = normal_dots <= -0.35
    unobserved_interior_mask = opposite_cad_mask | ((~aligned_cad_mask) & (signed_outward < -0.5 * max(1.0, eff_scale)))
    matched_cad_mask = ~unobserved_interior_mask

    # Automatic false-floor detection (even on watertight capped scans):
    # Synthetic flat bottom cap at z <= scan_z_min + 1.5*eff_scale (normal.z < -0.85, area share >= 5%)
    # with large scan-to-CAD distance (median > 3.0 mm) while CAD is an open-bottom hollow shell above it
    # (interior/opposite-normal faces above z_min + 2.0 mm AND outer non-floor faces match scan well).
    scan_face_centers = np.asarray(scan.triangles_center, dtype=np.float64)
    scan_face_areas = np.asarray(scan.area_faces, dtype=np.float64)
    scan_floor_faces = (scan_face_centers[:, 2] <= scan_z_min + bottom_band_mm) & (scan_fn[:, 2] < -0.85)
    scan_floor_area_share = float(np.sum(scan_face_areas[scan_floor_faces])) / max(float(np.sum(scan_face_areas)), 1e-9)
    scan_floor_pts_mask = (scan_eval_pts[:, 2] <= scan_z_min + bottom_band_mm) & (scan_fn[scan_eval_fidx, 2] < -0.85)

    d_c2s_outer = d_c2s_eval[matched_cad_mask] if np.any(matched_cad_mask) else d_c2s_eval
    d_s2c_non_floor = d_s2c_eval[~scan_floor_pts_mask] if np.any(~scan_floor_pts_mask) else d_s2c_eval
    cand_outer_dists = np.concatenate([d_c2s_outer, d_s2c_non_floor])
    cand_outer_p95 = float(np.percentile(cand_outer_dists, 95))

    cad_opposite_above = opposite_cad_mask & (cad_eval_pts[:, 2] > scan_z_min + 2.0 * eff_scale)
    has_floor_cap = (
        (scan_floor_area_share >= 0.05)
        and (int(np.sum(scan_floor_pts_mask)) >= 20)
        and (int(np.sum(~scan_floor_pts_mask)) >= 50)
    )
    floor_s2c_median = float(np.median(d_s2c_eval[scan_floor_pts_mask])) if np.any(scan_floor_pts_mask) else 0.0
    cad_has_hollow_interior = (int(np.sum(cad_opposite_above)) >= 20) and (float(np.mean(cad_opposite_above)) >= 0.05)
    false_floor_detected = bool(
        has_floor_cap
        and (floor_s2c_median > 3.0)
        and cad_has_hollow_interior
        and (cand_outer_p95 <= 3.5 * tol_scale)
    )
    false_floor_excluded_points = int(np.sum(scan_floor_pts_mask)) if false_floor_detected else 0

    unobserved_interior_fraction = (
        float(np.mean(unobserved_interior_mask))
        if (not bool(scan.is_watertight) or false_floor_detected or bool(outer_skin_only))
        else 0.0
    )
    single_sided_scan_detected = (
        (not bool(scan.is_watertight))
        and (unobserved_interior_fraction >= 0.12)
        and (int(np.sum(aligned_cad_mask)) >= max(200, int(0.25 * len(cad_eval_pts))))
    )
    d_c2s_observed = d_c2s_outer
    obs_dists = np.concatenate([d_c2s_observed, d_s2c_eval])

    d_s2c_outer = d_s2c_non_floor if false_floor_detected else d_s2c_eval
    outer_skin_dists = np.concatenate([d_c2s_outer, d_s2c_outer])
    outer_skin_fidelity = {
        "outer_median_mm": round(float(np.median(outer_skin_dists)), 3),
        "outer_p95_mm": round(float(np.percentile(outer_skin_dists, 95)), 3),
        "outer_within_1mm_pct": round(float(np.mean(outer_skin_dists <= 1.0) * 100.0), 1),
    }

    use_outer_cad = bool(outer_skin_only) or false_floor_detected or single_sided_scan_detected
    if use_outer_cad and np.any(matched_cad_mask):
        d_c2s_grade = d_c2s_eval[matched_cad_mask]
        cad_grade_pts = cad_eval_pts[matched_cad_mask]
        cad_grade_fidx = cad_eval_fidx[matched_cad_mask]
        cp_c2s_grade = cp_c2s_eval[matched_cad_mask]
        fi_c2s_grade = fi_c2s_eval[matched_cad_mask]
    else:
        d_c2s_grade = d_c2s_eval
        cad_grade_pts = cad_eval_pts
        cad_grade_fidx = cad_eval_fidx
        cp_c2s_grade = cp_c2s_eval
        fi_c2s_grade = fi_c2s_eval

    if false_floor_detected:
        scan_grade_mask = ~scan_floor_pts_mask
        d_s2c_grade = d_s2c_eval[scan_grade_mask]
        scan_grade_pts = scan_eval_pts[scan_grade_mask]
        scan_grade_fidx = scan_eval_fidx[scan_grade_mask]
        cp_s2c_grade = cp_s2c_eval[scan_grade_mask]
        fi_s2c_grade = fi_s2c_eval[scan_grade_mask]
    else:
        d_s2c_grade = d_s2c_eval
        scan_grade_pts = scan_eval_pts
        scan_grade_fidx = scan_eval_fidx
        cp_s2c_grade = cp_s2c_eval
        fi_s2c_grade = fi_s2c_eval

    dists = np.concatenate([d_c2s_grade, d_s2c_grade])

    mean_mm = float(np.mean(dists))
    median_mm = float(np.median(dists))
    rms_mm = float(np.sqrt(np.mean(dists * dists)))
    p95_mm = float(np.percentile(dists, 95))
    p99_mm = float(np.percentile(dists, 99))
    max_mm = float(np.max(dists))
    normalized_p95_pct = round(p95_mm / max(part_diag_mm, 1e-6) * 100.0, 3)

    within_025 = float(np.mean(dists <= 0.25) * 100.0)
    within_050 = float(np.mean(dists <= 0.50) * 100.0)
    within_100 = float(np.mean(dists <= 1.00) * 100.0)

    s2c_p95 = float(np.percentile(d_s2c_grade, 95))
    c2s_p95 = float(np.percentile(d_c2s_grade, 95))
    missing_or_extra_feature = bool(max_mm > 3.5 or p99_mm > 2.0)

    if (
        p95_mm <= 0.50 * tol_scale
        and p99_mm <= 1.25 * tol_scale
        and max_mm <= 2.50 * tol_scale
        and max(s2c_p95, c2s_p95) <= 0.75 * tol_scale
    ):
        grade = "PASS"
    elif (
        p95_mm <= 1.25 * tol_scale
        and p99_mm <= 2.50 * tol_scale
        and max_mm <= 5.00 * tol_scale
        and max(s2c_p95, c2s_p95) <= 1.75 * tol_scale
    ):
        grade = "WARN"
    else:
        grade = "FAIL"

    region_signed_summary, hotspots = _compute_signed_regions_and_hotspots(
        cad_grade_pts,
        cad_fn[cad_grade_fidx],
        cp_c2s_grade,
        d_c2s_grade,
        scan_fn[fi_c2s_grade],
        scan_grade_pts,
        scan_fn[scan_grade_fidx],
        cp_s2c_grade,
        d_s2c_grade,
        cad_fn[fi_s2c_grade],
        part_diag_mm,
        max_hotspots=5,
    )

    # Optional outside-edit-zones preservation metrics for surgical revision verification
    outside_edit_zones_p99_mm: Optional[float] = None
    outside_edit_zones_max_mm: Optional[float] = None
    outside_edit_zones_sample_count: Optional[int] = None
    if edit_zones is not None:
        parsed_zones: List[Tuple[np.ndarray, np.ndarray]] = []
        for z in edit_zones:
            box = _parse_aabb_box(z)
            if box is not None:
                parsed_zones.append(box)

        in_cad = np.zeros(len(cad_grade_pts), dtype=bool)
        in_scan = np.zeros(len(scan_grade_pts), dtype=bool)
        for lo, hi in parsed_zones:
            in_cad |= np.all((cad_grade_pts >= lo) & (cad_grade_pts <= hi), axis=1)
            in_scan |= np.all((scan_grade_pts >= lo) & (scan_grade_pts <= hi), axis=1)
        outside_d = np.concatenate([d_c2s_grade[~in_cad], d_s2c_grade[~in_scan]])
        outside_edit_zones_sample_count = int(len(outside_d))
        if len(outside_d) > 0:
            outside_edit_zones_p99_mm = round(float(np.percentile(outside_d, 99)), 3)
            outside_edit_zones_max_mm = round(float(np.max(outside_d)), 3)

    observed_surface_fidelity = {
        "single_sided_scan_detected": bool(single_sided_scan_detected),
        "unobserved_interior_fraction": round(float(unobserved_interior_fraction), 4),
        "observed_cad_to_scan_median_mm": round(float(np.median(d_c2s_observed)), 3),
        "observed_cad_to_scan_p95_mm": round(float(np.percentile(d_c2s_observed, 95)), 3),
        "observed_median_mm": round(float(np.median(obs_dists)), 3),
        "observed_p95_mm": round(float(np.percentile(obs_dists, 95)), 3),
        "observed_p99_mm": round(float(np.percentile(obs_dists, 99)), 3),
        "observed_max_mm": round(float(np.max(obs_dists)), 3),
    }

    view_alignment: Optional[Dict[str, Any]] = None
    try:
        view_alignment = compute_cad_view_alignment(scan_path, cad_path)
    except Exception:
        view_alignment = None

    seam_weighted: Optional[Dict[str, Any]] = None
    seam_vconf = _load_seam_confidence(scan_path, len(scan.vertices))
    if seam_vconf is not None:
        face_conf = seam_vconf[np.asarray(scan.faces, dtype=np.int64)].mean(axis=1)
        w_s2c = np.clip(face_conf[scan_grade_fidx], 0.05, 1.0)
        # Keep d_c2s unweighted (weight=1.0) so genuine missing CAD features are NEVER hidden
        w_all = np.concatenate([np.ones(len(d_c2s_grade), dtype=np.float64), w_s2c])
        seam_weighted = {
            "confidence_file": "stitch_seam_confidence.bin",
            "low_confidence_fraction": round(float(np.mean(seam_vconf < 0.5)), 4),
            "scan_to_cad_median_mm": round(_weighted_quantile(d_s2c_grade, w_s2c, 0.50), 3),
            "scan_to_cad_p95_mm": round(_weighted_quantile(d_s2c_grade, w_s2c, 0.95), 3),
            "median_mm": round(_weighted_quantile(dists, w_all, 0.50), 3),
            "p95_mm": round(_weighted_quantile(dists, w_all, 0.95), 3),
        }

    return {
        "scan_path": str(Path(scan_path).expanduser().resolve()),
        "cad_path": str(Path(cad_path).expanduser().resolve()),
        "icp_aligned": icp_applied,
        "expected_scale": round(eff_scale, 6),
        "sample_count": n,
        "part_diag_mm": round(part_diag_mm, 3),
        "normalized_p95_pct": normalized_p95_pct,
        "effective_tol_scale": round(tol_scale, 4),
        "outer_skin_only": bool(outer_skin_only),
        "open_bottom_scan_detected": scan_has_open_bottom,
        "open_bottom_excluded_points": open_bottom_excluded,
        "false_floor_detected": bool(false_floor_detected),
        "false_floor_excluded_points": int(false_floor_excluded_points),
        "confidence_masked_points": int(confidence_excluded_points),
        "confidence_excluded_points": int(confidence_excluded_points),
        "raw_unmasked_metrics": raw_unmasked_metrics,
        "outer_skin_fidelity": outer_skin_fidelity,
        "single_sided_scan_detected": bool(single_sided_scan_detected),
        "unobserved_interior_fraction": round(float(unobserved_interior_fraction), 4),
        "observed_surface_fidelity": observed_surface_fidelity,
        "region_signed_summary": region_signed_summary,
        "hotspots": hotspots,
        "grade": grade,
        "missing_or_extra_feature_detected": missing_or_extra_feature,
        "mean_mm": round(mean_mm, 3),
        "median_mm": round(median_mm, 3),
        "rms_mm": round(rms_mm, 3),
        "p95_mm": round(p95_mm, 3),
        "p99_mm": round(p99_mm, 3),
        "max_mm": round(max_mm, 3),
        "cad_to_scan_median_mm": round(float(np.median(d_c2s_grade)), 3),
        "cad_to_scan_p95_mm": round(float(c2s_p95), 3),
        "scan_to_cad_median_mm": round(float(np.median(d_s2c_grade)), 3),
        "scan_to_cad_p95_mm": round(float(s2c_p95), 3),
        "within_025mm_pct": round(within_025, 1),
        "within_050mm_pct": round(within_050, 1),
        "within_100mm_pct": round(within_100, 1),
        "outside_edit_zones_p99_mm": outside_edit_zones_p99_mm,
        "outside_edit_zones_max_mm": outside_edit_zones_max_mm,
        "outside_edit_zones_sample_count": outside_edit_zones_sample_count,
        "cad_to_scan_transform": [[round(float(v), 6) for v in row] for row in tf_used.tolist()],
        "view_alignment": view_alignment,
        "seam_weighted": seam_weighted,
    }


# ---------------------------------------------------------------------------
# 5. qa_printability
# ---------------------------------------------------------------------------
def _min_footprint_width_2d(xy_points: np.ndarray) -> float:
    """Return the shorter edge of the 2D minimum rotated bounding rectangle (mm)."""
    if len(xy_points) < 2:
        return 0.0
    try:
        from shapely.geometry import MultiPoint

        geom = MultiPoint(xy_points).minimum_rotated_rectangle
        if geom.geom_type == "Polygon":
            coords = np.asarray(geom.exterior.coords, dtype=np.float64)
            edge_lens = np.linalg.norm(np.diff(coords[:4], axis=0), axis=1)
            return float(np.min(edge_lens)) if len(edge_lens) > 0 else 0.0
        if geom.geom_type in ("LineString", "Point"):
            return 0.0
    except Exception:
        pass
    # Deterministic PCA fallback when shapely is unavailable
    centered = xy_points - np.mean(xy_points, axis=0, keepdims=True)
    try:
        _, _, vt = np.linalg.svd(centered, full_matrices=False)
        proj = centered @ vt.T
        spans = np.ptp(proj, axis=0)
        return float(np.min(spans))
    except np.linalg.LinAlgError:
        spans = np.ptp(xy_points, axis=0)
        return float(np.min(spans))


def qa_printability(
    mesh_path: str,
    printer_id: Optional[str] = None,
    min_wall_mm: float = 1.6,
) -> Dict[str, Any]:
    """Run printability QA: watertightness, non-manifold edges, bed fit, overhangs >45 deg, and stability-ranked orientation."""
    mesh = _load_trimesh(mesh_path)
    watertight = bool(mesh.is_watertight)
    winding = bool(mesh.is_winding_consistent)

    # Non-manifold / boundary edge count (every manifold closed edge is shared by exactly 2 faces)
    edges_sorted = np.sort(mesh.edges, axis=1)
    _, counts = np.unique(edges_sorted, axis=0, return_counts=True)
    non_manifold_edges = int(np.sum(counts != 2))

    # Evaluate all 6 cardinal orientations with overhang + bed-contact stability ratio
    total_area = max(float(mesh.area), 1e-6)
    normals = _outward_face_normals(mesh)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    z_min = float(mesh.bounds[0][2])
    z_max = float(mesh.bounds[1][2])
    max_stability_ratio = 5.0

    cardinal_specs: List[Tuple[str, int, float]] = [
        ("upright_+Z", 2, 1.0),
        ("flipped_-Z", 2, -1.0),
        ("side_+X", 0, 1.0),
        ("side_-X", 0, -1.0),
        ("side_+Y", 1, 1.0),
        ("side_-Y", 1, -1.0),
    ]

    orientation_candidates: List[Dict[str, Any]] = []
    overhang_upright = 0.0
    for orient_name, up_axis, sign in cardinal_specs:
        v_coord = verts[:, up_axis] * sign
        v_min = float(np.min(v_coord))
        v_max = float(np.max(v_coord))
        height_mm = max(v_max - v_min, 0.0)

        coord = centers[:, up_axis] * sign
        nz = normals[:, up_axis] * sign

        overhang_mask = (nz < -0.7071) & (coord > v_min + 0.5)
        overhang_pct = round(float(np.sum(areas[overhang_mask])) / total_area * 100.0, 2)
        if orient_name == "upright_+Z":
            overhang_upright = overhang_pct

        # Bed contact: faces within 0.5 mm of lowest coordinate with normal · (-up) >= 0.85
        bed_mask = (coord <= v_min + 0.5) & ((-nz) >= 0.85)
        bed_contact_area = float(np.sum(areas[bed_mask]))
        bed_face_idx = np.flatnonzero(bed_mask)
        uv_axes = [ax for ax in (0, 1, 2) if ax != up_axis]
        if len(bed_face_idx) > 0:
            bed_verts_2d = verts[np.unique(faces[bed_face_idx].reshape(-1))][:, uv_axes]
            min_width = _min_footprint_width_2d(bed_verts_2d)
        else:
            min_width = 0.0

        stability_ratio = float(height_mm / max(min_width, 1e-3))
        stable = bool(stability_ratio <= max_stability_ratio and bed_contact_area > 1e-6)
        orientation_candidates.append(
            {
                "orientation": orient_name,
                "overhang_gt45_pct": overhang_pct,
                "bed_contact_area_mm2": round(bed_contact_area, 2),
                "bed_contact_min_width_mm": round(min_width, 3),
                "height_mm": round(height_mm, 2),
                "stability_ratio": round(stability_ratio, 3),
                "stable": stable,
            }
        )

    orientation_candidates.sort(
        key=lambda c: (
            not c["stable"],
            float(c["overhang_gt45_pct"]),
            -float(c["bed_contact_area_mm2"]),
        )
    )
    for rank_idx, cand in enumerate(orientation_candidates, start=1):
        cand["rank"] = rank_idx

    best_cand = orientation_candidates[0]
    best_orient = str(best_cand["orientation"])
    best_overhang = float(best_cand["overhang_gt45_pct"])

    ext_list = [round(float(v), 2) for v in mesh.extents]
    printer_fit = check_part_fit(ext_list, printer_id=printer_id)
    # For curved/L-shaped parts whose AABB overflows diagonally, check exact convex-hull vertex projections!
    if not printer_fit["fits"] and len(mesh.vertices) >= 4:
        try:
            hull_verts = np.asarray(mesh.convex_hull.vertices, dtype=np.float64)
            bx, by, bz = (float(v) for v in printer_fit["build_volume_mm"])
            best_pose: Optional[Tuple[float, str, int, float, float, float]] = None
            # Prefer upright XY first; also evaluate on-side poses if upright doesn't fit
            for pose_name, cols in (("upright", (0, 1, 2)), ("on-side (XZ)", (0, 2, 1)), ("on-end (YZ)", (1, 2, 0))):
                z_span = float(hull_verts[:, cols[2]].max() - hull_verts[:, cols[2]].min())
                if z_span > bz:
                    continue
                xy = hull_verts[:, [cols[0], cols[1]]]
                for deg in range(0, 91, 2):
                    rad = math.radians(deg)
                    c, s = math.cos(rad), math.sin(rad)
                    rx = xy[:, 0] * c - xy[:, 1] * s
                    ry = xy[:, 0] * s + xy[:, 1] * c
                    sx = float(rx.max() - rx.min())
                    sy = float(ry.max() - ry.min())
                    mg = min(bx - sx, by - sy, bz - z_span)
                    if mg >= 0.0:
                        if best_pose is None or (pose_name == "upright" and best_pose[1] != "upright") or (
                            pose_name == best_pose[1] and mg > best_pose[0]
                        ):
                            best_pose = (mg, pose_name, deg, sx, sy, z_span)
                if best_pose is not None and best_pose[1] == "upright":
                    break
            if best_pose is not None:
                mg, pose_name, deg, sx, sy, z_span = best_pose
                is_flat = deg in (0, 90)
                pose_note = "" if pose_name == "upright" else f" laid {pose_name}"
                printer_fit = {
                    **printer_fit,
                    "fits": True,
                    "fits_flat": is_flat,
                    "fits_diagonal": not is_flat,
                    "recommended_rotation_deg": int(deg),
                    "recommended_pose": pose_name,
                    "rotated_footprint_mm": [round(sx, 1), round(sy, 1), round(z_span, 1)],
                    "margin_mm": round(mg, 1),
                    "overflow_mm": 0.0,
                    "recommendation": (
                        f"Fits diagonally on {printer_fit['printer_name']} ({int(bx)}×{int(by)}×{int(bz)} mm)"
                        f"{pose_note} at {deg}° XY rotation (true mesh footprint {sx:.1f}×{sy:.1f}×{z_span:.1f} mm, "
                        f"+{mg:.1f} mm margin)."
                    ),
                }
        except Exception:
            pass
    wall = _estimate_wall_thickness(mesh, max_samples=1200)

    warnings: List[str] = []
    if not watertight:
        warnings.append("Mesh is not watertight (open shell or holes) — repair or rebuild as closed solid before slicing.")
    if non_manifold_edges > 0:
        warnings.append(f"Found {non_manifold_edges} boundary/non-manifold edges.")
    if not printer_fit["fits"]:
        warnings.append(f"Multi-part print: {printer_fit['recommendation']}")
    if overhang_upright > 15.0:
        warnings.append(
            f"Upright orientation has {overhang_upright:.1f}% overhangs >45° (consider '{best_orient}' with {best_overhang:.1f}% or tree supports)."
        )
    if wall.get("estimated") and wall.get("p10_mm") is not None and float(wall["p10_mm"]) < float(min_wall_mm):
        warnings.append(
            f"Thin walls detected (P10 {wall['p10_mm']} mm < target {min_wall_mm:.1f} mm) — reinforce for FDM strength."
        )

    # Exceeding one build plate is informational (parts can be split in a slicer or scaled down), never a QA failure.
    fits_build_plate = bool(printer_fit["fits"])
    printable = watertight and non_manifold_edges == 0
    return {
        "mesh_path": str(Path(mesh_path).expanduser().resolve()),
        "printable": printable,
        "fits_build_plate": fits_build_plate,
        "requires_multi_part_split": not fits_build_plate,
        "watertight": watertight,
        "winding_consistent": winding,
        "non_manifold_edges": non_manifold_edges,
        "extents_mm": {"x": ext_list[0], "y": ext_list[1], "z": ext_list[2]},
        "z_bounds_mm": [round(z_min, 2), round(z_max, 2)],
        "overhang_gt45_pct": overhang_upright,
        "recommended_orientation": best_orient,
        "recommended_orientation_overhang_pct": best_overhang,
        "recommended_orientation_stability_ratio": best_cand["stability_ratio"],
        "recommended_orientation_bed_contact_mm2": best_cand["bed_contact_area_mm2"],
        "orientation_candidates": orientation_candidates,
        "wall_thickness_mm": wall,
        "min_wall_target_mm": float(min_wall_mm),
        "printer_fit": printer_fit,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 6. render_comparison_views
# ---------------------------------------------------------------------------
def _collect_projected_tris(
    mesh: trimesh.Trimesh,
    view_rot: np.ndarray,
    base_rgb: Tuple[int, int, int],
    global_center: np.ndarray,
    max_faces: int = 40000,
    *,
    cached_faces: Optional[np.ndarray] = None,
    cached_verts_centered: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (tris_3d, shade, rgb_per_tri) for clean painter-sorted rendering without Swiss-cheese holes."""
    if cached_faces is not None:
        faces = cached_faces
    else:
        faces = np.asarray(mesh.faces)
        if len(faces) > max_faces:
            areas = np.asarray(mesh.area_faces, dtype=np.float64)
            top_idx = np.argpartition(areas, -max_faces)[-max_faces:]
            faces = faces[top_idx]
    verts_c = cached_verts_centered if cached_verts_centered is not None else (np.asarray(mesh.vertices, dtype=np.float64) - global_center)
    verts = verts_c @ view_rot.T

    tris = verts[faces]  # (F, 3, 3)
    v0 = tris[:, 0, :]
    v1 = tris[:, 1, :]
    v2 = tris[:, 2, :]
    fn = np.cross(v1 - v0, v2 - v0)
    fn_len = np.linalg.norm(fn, axis=1, keepdims=True)
    valid = fn_len[:, 0] > 1e-12
    tris = tris[valid]
    fn = fn[valid] / fn_len[valid]

    light = np.array([0.35, 0.45, 0.82], dtype=np.float64)
    light /= np.linalg.norm(light)
    shade = np.clip(0.34 + 0.66 * np.abs(fn @ light), 0.25, 1.0)
    rgb = np.broadcast_to(np.asarray(base_rgb, dtype=np.float64), (len(tris), 3))
    return tris, shade, rgb


def _project_and_draw_meshes(
    draw: ImageDraw.ImageDraw,
    mesh_specs: List[Tuple[trimesh.Trimesh, Tuple[int, int, int]]],
    view_rot: np.ndarray,
    box: Tuple[int, int, int, int],
    global_center: np.ndarray,
    global_scale: float,
    max_faces: int = 40000,
    *,
    canvas_rgb: Optional[np.ndarray] = None,
    precomputed_specs: Optional[List[Tuple[np.ndarray, np.ndarray, Tuple[int, int, int]]]] = None,
) -> None:
    x0, y0, x1, y1 = box
    w = x1 - x0
    h = y1 - y0
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5

    all_tris: List[np.ndarray] = []
    all_shade: List[np.ndarray] = []
    all_rgb: List[np.ndarray] = []
    all_z_bias: List[np.ndarray] = []
    per_mesh_cap = max(8000, max_faces // max(1, len(mesh_specs)))
    for mesh_idx, (mesh, rgb) in enumerate(mesh_specs):
        if precomputed_specs is not None:
            c_faces, c_verts, _ = precomputed_specs[mesh_idx]
            t, s, c = _collect_projected_tris(
                mesh, view_rot, rgb, global_center, max_faces=per_mesh_cap,
                cached_faces=c_faces, cached_verts_centered=c_verts,
            )
        else:
            t, s, c = _collect_projected_tris(mesh, view_rot, rgb, global_center, max_faces=per_mesh_cap)
        if len(t):
            all_tris.append(t)
            all_shade.append(s)
            all_rgb.append(c)
            # Slight depth tie-break bias in favor of the overlay CAD mesh (mesh_idx > 0) so coplanar
            # matching faces render cleanly as Amber CAD while protruding scan differences still show in Cyan.
            bias = (1e-3 * global_scale * mesh_idx) if len(mesh_specs) > 1 else 0.0
            all_z_bias.append(np.full(len(t), bias, dtype=np.float64))

    if not all_tris:
        return
    tris = np.concatenate(all_tris, axis=0)
    shade = np.concatenate(all_shade, axis=0)
    rgb = np.concatenate(all_rgb, axis=0)
    z_bias = np.concatenate(all_z_bias, axis=0)

    # Back-to-front painter's sort across all meshes together so scan/CAD overlaps sort accurately by depth
    z_avg = tris[:, :, 2].mean(axis=1) + z_bias
    order = np.argsort(z_avg)

    px_scale = min(w, h) * 0.80 / max(global_scale, 1e-3)
    tris_o = tris[order]
    cols_o = (rgb[order] * shade[order, None]).astype(np.uint8)
    pts_x = np.rint(cx + tris_o[:, :, 0] * px_scale).astype(np.int32)
    pts_y = np.rint(cy - tris_o[:, :, 1] * px_scale).astype(np.int32)
    pts_i32 = np.stack([pts_x, pts_y], axis=-1)

    if canvas_rgb is not None and cv2 is not None:
        fill = cv2.fillConvexPoly
        col_list = cols_o.tolist()
        for idx in range(len(pts_i32)):
            c = col_list[idx]
            fill(canvas_rgb, pts_i32[idx], (c[0], c[1], c[2]))
        return

    pts_list = pts_i32.tolist()
    col_list = cols_o.tolist()
    for idx in range(len(pts_list)):
        p = pts_list[idx]
        c = col_list[idx]
        draw.polygon([(p[0][0], p[0][1]), (p[1][0], p[1][1]), (p[2][0], p[2][1])], fill=(c[0], c[1], c[2]))


def render_comparison_views(
    scan_path: str,
    cad_path: Optional[str] = None,
    out_png: Optional[str] = None,
    expected_scale: float = 1.0,
    write_camera_sidecar: bool = True,
) -> Dict[str, Any]:
    """Render a crisp 4-view (Top, Front, Right, Isometric) shaded PNG for visual QA & AI self-review."""
    eff_scale = float(expected_scale)
    if not math.isfinite(eff_scale) or eff_scale < 0.05 or eff_scale > 20.0:
        raise ValueError(f"expected_scale must be between 0.05 and 20.0 (got {expected_scale})")
    scan = _load_trimesh(scan_path)
    if cad_path and abs(eff_scale - 1.0) > 1e-4:
        scan = _uniform_scale_mesh_copy(scan, eff_scale)
    cad = _load_trimesh(cad_path) if cad_path else None

    # Visually align CAD to Scan if provided and offset/rotated so overlays match in all 4 views
    cad_tf_used = np.eye(4, dtype=np.float64)
    if cad is not None:
        try:
            rng = np.random.default_rng(42)
            s_pts, s_fidx = _fast_sample_surface(scan, min(3000, max(500, len(scan.faces))), rng)
            c_pts, c_fidx = _fast_sample_surface(cad, min(3000, max(500, len(cad.faces))), rng)
            extra_rots: List[np.ndarray] = []
            try:
                from backend.cad_detail_vision import compute_canonical_build_transform

                canon_tf, canon_yaw = compute_canonical_build_transform(scan)
                if abs(canon_yaw) > 0.5:
                    extra_rots.append(np.asarray(canon_tf[:3, :3], dtype=np.float64).T)
            except Exception:
                pass
            tf, _ = _trimmed_svd_icp(
                c_pts,
                s_pts,
                extra_rotations=extra_rots,
                src_normals=np.asarray(cad.face_normals, dtype=np.float64)[c_fidx],
                dst_normals=np.asarray(scan.face_normals, dtype=np.float64)[s_fidx],
            )
            cad = cad.copy()
            cad.apply_transform(tf)
            cad_tf_used = tf
        except Exception:
            pass

    if out_png:
        raw_out = Path(out_png).expanduser()
        if raw_out.is_symlink():
            raise ValueError(f"Refusing to overwrite symlinked output PNG: {raw_out.name}")
        png_path = raw_out.resolve()
    else:
        raw_default = Path(scan_path).expanduser().resolve().parent / "comparison_views.png"
        if raw_default.is_symlink():
            raise ValueError(f"Refusing to overwrite symlinked output PNG: {raw_default.name}")
        png_path = raw_default
    png_path.parent.mkdir(parents=True, exist_ok=True)

    width, height = 1200, 900
    img = Image.new("RGB", (width, height), (15, 23, 42))
    draw = ImageDraw.Draw(img)

    # Header bar
    draw.rectangle([0, 0, width, 44], fill=(30, 41, 59))
    ext = scan.extents
    primary_label = "CAD" if (cad is None and Path(scan_path).name.startswith("rebuilt_cad")) else "Scan"
    title = (
        f"OrbitScan 4-View Visual QA  |  {primary_label}: {Path(scan_path).name} "
        f"({ext[0]:.1f} x {ext[1]:.1f} x {ext[2]:.1f} mm)"
    )
    if cad is not None:
        cext = cad.extents
        scale_note = f" (at {eff_scale * 100:.0f}% scale)" if abs(eff_scale - 1.0) > 1e-4 else ""
        title += f"  vs  CAD: {Path(cad_path or '').name} ({cext[0]:.1f} x {cext[1]:.1f} x {cext[2]:.1f} mm){scale_note}  [Cyan=Scan, Amber=CAD]"
    draw.text((16, 14), title, fill=(226, 232, 240))

    # Shared bounding sphere across scan (+ optional CAD)
    all_bounds = [scan.bounds]
    if cad is not None:
        all_bounds.append(cad.bounds)
    bmin = np.min([b[0] for b in all_bounds], axis=0)
    bmax = np.max([b[1] for b in all_bounds], axis=0)
    g_center = (bmin + bmax) * 0.5
    g_scale = float(np.linalg.norm(bmax - bmin))

    # 4 orthographic view rotation matrices (rows: screen right, screen up, toward viewer)
    # Constructed with right-handed Z-up basis matching meshkit.render_judge._camera_basis(eye, target)
    iso_az = math.radians(38.0)
    iso_el = math.radians(28.0)
    iso_toward = np.array([
        math.cos(iso_el) * math.sin(iso_az),
        -math.cos(iso_el) * math.cos(iso_az),
        math.sin(iso_el),
    ], dtype=np.float64)
    iso_toward /= np.linalg.norm(iso_toward)
    iso_fwd = -iso_toward
    iso_right = np.cross(iso_fwd, np.array([0.0, 0.0, 1.0], dtype=np.float64))
    iso_right /= np.linalg.norm(iso_right)
    iso_up = np.cross(iso_right, iso_fwd)
    iso_up /= np.linalg.norm(iso_up)
    iso_rot = np.vstack([iso_right, iso_up, iso_toward])

    views = [
        ("Top (XY)", np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]), (12, 54, 594, 468)),
        ("Front (XZ)", np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]]), (606, 54, 1188, 468)),
        ("Right (YZ)", np.array([[0.0, 1.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]]), (12, 480, 594, 888)),
        ("Isometric 3D", iso_rot, (606, 480, 1188, 888)),
    ]

    mesh_specs: List[Tuple[trimesh.Trimesh, Tuple[int, int, int]]] = [(scan, (56, 189, 248))]
    if cad is not None:
        mesh_specs.append((cad, (251, 146, 60)))

    # Pre-downsample faces & center vertices ONCE across all 4 orthographic views
    per_mesh_cap = max(8000, 40000 // max(1, len(mesh_specs)))
    precomputed: List[Tuple[np.ndarray, np.ndarray, Tuple[int, int, int]]] = []
    for mesh, rgb in mesh_specs:
        faces = np.asarray(mesh.faces)
        if len(faces) > per_mesh_cap:
            areas = np.asarray(mesh.area_faces, dtype=np.float64)
            top_idx = np.argpartition(areas, -per_mesh_cap)[-per_mesh_cap:]
            faces = faces[top_idx]
        verts_c = np.asarray(mesh.vertices, dtype=np.float64) - g_center
        precomputed.append((faces, verts_c, rgb))

    for _, _, box in views:
        draw.rectangle(box, fill=(19, 28, 46), outline=(51, 65, 85), width=2)

    if cv2 is not None:
        canvas_rgb = np.array(img, dtype=np.uint8)
        for _, rot, box in views:
            inner = (box[0] + 12, box[1] + 28, box[2] - 12, box[3] - 12)
            _project_and_draw_meshes(
                draw, mesh_specs, rot, inner, g_center, g_scale,
                canvas_rgb=canvas_rgb, precomputed_specs=precomputed,
            )
        img = Image.fromarray(canvas_rgb)
        draw = ImageDraw.Draw(img)
        for label, _, box in views:
            draw.text((box[0] + 12, box[1] + 10), label, fill=(148, 163, 184))
    else:
        for label, rot, box in views:
            draw.text((box[0] + 12, box[1] + 10), label, fill=(148, 163, 184))
            inner = (box[0] + 12, box[1] + 28, box[2] - 12, box[3] - 12)
            _project_and_draw_meshes(draw, mesh_specs, rot, inner, g_center, g_scale, precomputed_specs=precomputed)

    img.save(png_path, format="PNG", compress_level=1)

    camera_sidecar_path: Optional[str] = None
    if write_camera_sidecar and abs(eff_scale - 1.0) <= 1e-4:
        try:
            from meshkit.sheet_camera import sidecar_path as _sidecar_path
            from meshkit.sheet_camera import write_sidecar as _write_sheet_sidecar
        except ImportError:
            _mk_src = Path(__file__).resolve().parent.parent / "tools" / "meshkit" / "src"
            if _mk_src.is_dir() and str(_mk_src) not in sys.path:
                sys.path.insert(0, str(_mk_src))
            from meshkit.sheet_camera import sidecar_path as _sidecar_path
            from meshkit.sheet_camera import write_sidecar as _write_sheet_sidecar

        sc_p = _sidecar_path(png_path)
        if sc_p.is_symlink():
            raise ValueError(f"Refusing to overwrite symlinked camera sidecar: {sc_p.name}")

        try:
            meshes_map: Dict[str, Any] = {}
            shows: List[str] = []
            raw_sp = Path(scan_path).expanduser()
            if not raw_sp.is_symlink():
                sp_res = raw_sp.resolve()
                if sp_res.is_file():
                    meshes_map["scan"] = str(sp_res)
                    shows.append("scan")
            if cad_path and np.allclose(cad_tf_used, np.eye(4, dtype=np.float64), atol=1e-2):
                raw_cp = Path(cad_path).expanduser()
                if not raw_cp.is_symlink():
                    cp_res = raw_cp.resolve()
                    if cp_res.is_file():
                        meshes_map["cad"] = str(cp_res)
                        shows.append("cad")

            if meshes_map:
                cam_dist = max(g_scale, 1.0) * 3.0
                sidecar_panels: List[Dict[str, Any]] = []
                for label, rot, box in views:
                    inner = (box[0] + 12, box[1] + 28, box[2] - 12, box[3] - 12)
                    iw = max(1, inner[2] - inner[0])
                    ih = max(1, inner[3] - inner[1])
                    px_scale = min(iw, ih) * 0.80 / max(g_scale, 1e-3)
                    ortho_scale = float(max(iw, ih) / max(px_scale, 1e-9))
                    eye = g_center + cam_dist * np.asarray(rot[2], dtype=np.float64)
                    sidecar_panels.append({
                        "name": label,
                        "box": [int(inner[0]), int(inner[1]), int(inner[2]), int(inner[3])],
                        "eye": eye.tolist(),
                        "target": g_center.tolist(),
                        "ortho_scale": ortho_scale,
                        "shows": list(shows),
                    })
                written = _write_sheet_sidecar(png_path, (width, height), meshes_map, sidecar_panels)
                if written is not None:
                    camera_sidecar_path = str(written)
        except Exception:
            camera_sidecar_path = None

    return {
        "png_path": str(png_path),
        "camera_sidecar_path": camera_sidecar_path,
        "width": width,
        "height": height,
        "has_cad_overlay": cad is not None,
        "views": [v[0] for v in views],
    }


# ---------------------------------------------------------------------------
# 7. External MCP Agent Job Coordination (R3 Item 3)
# ---------------------------------------------------------------------------
def _mcp_scans_dir() -> Path:
    env_dir = os.environ.get("ORBITSCAN_SCANS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    cad_agent_mod = sys.modules.get("backend.cad_agent")
    if cad_agent_mod is not None and hasattr(cad_agent_mod, "SCANS_DIR"):
        return Path(cad_agent_mod.SCANS_DIR)
    return Path(__file__).resolve().parent.parent / "scans"


def _mcp_bridge_path() -> Path:
    return _mcp_scans_dir() / "_mcp_agent_bridge.json"


def _record_mcp_heartbeat(agent_name: str, client_version: str = "", method: str = "heartbeat") -> Dict[str, Any]:
    import time as _time
    from datetime import datetime as _dt

    scans_dir = _mcp_scans_dir()
    scans_dir.mkdir(parents=True, exist_ok=True)
    bridge_path = _mcp_bridge_path()
    now_epoch = _time.time()
    now_iso = _dt.now().isoformat(timespec="seconds")
    clean_name = str(agent_name or "external-mcp-agent").strip()[:120] or "external-mcp-agent"
    data: Dict[str, Any] = {"agents": {}}
    if bridge_path.is_file():
        try:
            loaded = json.loads(bridge_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("agents"), dict):
                data = loaded
        except Exception:
            pass
    data["agents"][clean_name] = {
        "name": clean_name,
        "version": str(client_version or "")[:64],
        "last_seen_epoch": now_epoch,
        "last_seen_at": now_iso,
        "last_method": method,
        "pid": os.getpid(),
    }
    data["last_agent"] = clean_name
    data["last_seen_epoch"] = now_epoch
    data["last_seen_at"] = now_iso
    tmp = bridge_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(bridge_path)
    return data["agents"][clean_name]


def _locate_cad_job_state(job_id: str) -> Tuple[Path, Path, Dict[str, Any]]:
    clean = "".join(ch for ch in str(job_id or "").strip() if ch.isalnum() or ch in ("-", "_"))
    if not clean or clean != str(job_id or "").strip():
        raise ValueError("Invalid job_id")
    scans_dir = _mcp_scans_dir()
    if scans_dir.is_dir():
        for st_file in scans_dir.glob(f"*/cad_job/{clean}/job_state.json"):
            if st_file.is_file() and not st_file.is_symlink():
                job = json.loads(st_file.read_text(encoding="utf-8"))
                return st_file.parent.parent.parent, st_file.parent, job
    raise FileNotFoundError(f"CAD job '{clean}' not found under {scans_dir}")


def _write_cad_job_state(job_dir: Path, job: Dict[str, Any]) -> None:
    st_path = job_dir / "job_state.json"
    tmp = st_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=2, default=str), encoding="utf-8")
    tmp.replace(st_path)


def heartbeat_mcp_agent(agent_name: str = "external-mcp-agent", client_version: str = "") -> Dict[str, Any]:
    """Register a live MCP agent heartbeat so OrbitScan Studio knows an external agent is connected."""
    rec = _record_mcp_heartbeat(agent_name, client_version=client_version, method="heartbeat_mcp_agent")
    return {"ok": True, "agent": rec}


def list_pending_cad_jobs() -> Dict[str, Any]:
    """List OrbitScan Mesh-to-CAD jobs waiting for an external MCP agent to claim and rebuild."""
    _record_mcp_heartbeat("external-mcp-agent", method="list_pending_cad_jobs")
    scans_dir = _mcp_scans_dir()
    pending: List[Dict[str, Any]] = []
    if scans_dir.is_dir():
        for st_file in sorted(scans_dir.glob("*/cad_job/*/job_state.json"), reverse=True):
            if st_file.is_symlink() or not st_file.is_file():
                continue
            try:
                job = json.loads(st_file.read_text(encoding="utf-8"))
            except Exception:
                continue
            status = str(job.get("status") or "").lower()
            if status in ("waiting_for_agent", "handoff_ready", "queued", "running"):
                sdir = st_file.parent.parent.parent
                out_dir = sdir / "output"
                pending.append({
                    "job_id": job.get("id") or st_file.parent.name,
                    "scan_id": job.get("scan_id") or sdir.name,
                    "part_name": job.get("part_name"),
                    "status": status,
                    "stage": job.get("stage"),
                    "cad_adapter": job.get("cad_adapter"),
                    "material": job.get("material"),
                    "job_dir": str(st_file.parent),
                    "handoff_md_path": str(out_dir / "agent_handoff.md"),
                    "analysis_json_path": str(out_dir / "mesh_analysis.json"),
                    "revision_count": int(job.get("revision_count") or 0),
                    "pending_revision_file": job.get("pending_revision_file"),
                    "pending_revision_image": job.get("pending_revision_image"),
                    "created_at": job.get("created_at"),
                })
    return {"ok": True, "count": len(pending), "jobs": pending}


def claim_cad_job(job_id: str, agent_name: str = "external-mcp-agent") -> Dict[str, Any]:
    """Claim a pending OrbitScan CAD job so OrbitScan Studio shows live progress from this agent."""
    import time as _time
    from datetime import datetime as _dt

    _record_mcp_heartbeat(agent_name, method="claim_cad_job")
    sdir, job_dir, job = _locate_cad_job_state(job_id)
    now_iso = _dt.now().isoformat(timespec="seconds")
    job["status"] = "running"
    job["waiting_for_agent"] = False
    job["stage"] = "generating_cad"
    job["progress"] = max(float(job.get("progress") or 0.2), 0.35)
    job["claimed_by"] = str(agent_name or "external-mcp-agent")[:120]
    job["started_epoch"] = _time.time()
    job["last_activity_at"] = now_iso
    job["last_activity_epoch"] = _time.time()
    job["latest_activity"] = f"Claimed by MCP agent '{job['claimed_by']}'"
    job.setdefault("log", []).append(f"[MCP Agent: {job['claimed_by']}] Claimed job {job_id} and started CAD rebuild.")
    _write_cad_job_state(job_dir, job)
    return {
        "ok": True,
        "job_id": job_id,
        "scan_id": sdir.name,
        "job_dir": str(job_dir),
        "handoff_md_path": str(sdir / "output" / "agent_handoff.md"),
        "analysis_json_path": str(sdir / "output" / "mesh_analysis.json"),
        "target_stl_path": str(job_dir / "rebuilt_cad_mm.stl"),
        "revision_count": int(job.get("revision_count") or 0),
        "pending_revision_file": str(job_dir / job["pending_revision_file"]) if job.get("pending_revision_file") else None,
        "pending_revision_image": str(job_dir / job["pending_revision_image"]) if job.get("pending_revision_image") else None,
    }


def report_cad_progress(
    job_id: str,
    message: str,
    stage: str = "",
    progress: Optional[float] = None,
    agent_name: str = "external-mcp-agent",
) -> Dict[str, Any]:
    """Report live progress from an external MCP agent back into OrbitScan Studio's UI."""
    import time as _time
    from datetime import datetime as _dt

    _record_mcp_heartbeat(agent_name, method="report_cad_progress")
    _, job_dir, job = _locate_cad_job_state(job_id)
    if job.get("cancel_requested") or str(job.get("status") or "").lower() == "cancelled":
        raise RuntimeError(f"CAD Agent job '{job_id}' was cancelled by user.")
    now_iso = _dt.now().isoformat(timespec="seconds")
    clean_msg = str(message or "").strip()[:1500]
    if stage:
        job["stage"] = str(stage).strip()[:64]
    if progress is not None:
        job["progress"] = max(0.0, min(0.95, float(progress)))
    job["status"] = "running"
    job["waiting_for_agent"] = False
    job["last_activity_at"] = now_iso
    job["last_activity_epoch"] = _time.time()
    if clean_msg:
        first_line = clean_msg.splitlines()[0].strip()[:220]
        job["latest_activity"] = first_line
        job["latest_reply"] = clean_msg
        job.setdefault("log", []).append(f"[MCP Agent] {clean_msg}")
    _write_cad_job_state(job_dir, job)
    return {"ok": True, "job_id": job_id, "stage": job.get("stage"), "progress": job.get("progress")}


def submit_cad_result(
    job_id: str,
    stl_path: str,
    summary: str = "",
    step_path: str = "",
    threemf_path: str = "",
    agent_name: str = "external-mcp-agent",
) -> Dict[str, Any]:
    """Submit rebuilt CAD files for a claimed OrbitScan job; runs deterministic ICP deviation + printability QA."""
    import shutil as _shutil
    import time as _time
    from datetime import datetime as _dt

    _record_mcp_heartbeat(agent_name, method="submit_cad_result")
    sdir, job_dir, job = _locate_cad_job_state(job_id)
    if job.get("cancel_requested") or str(job.get("status") or "").lower() == "cancelled":
        raise RuntimeError(f"CAD Agent job '{job_id}' was cancelled by user.")
    src_stl = Path(stl_path).expanduser().resolve()
    if not src_stl.is_file() or src_stl.stat().st_size == 0:
        raise FileNotFoundError(f"Submitted STL file not found or empty: {stl_path}")

    dst_stl = (job_dir / "rebuilt_cad_mm.stl").resolve()
    if src_stl != dst_stl:
        _shutil.copy2(src_stl, dst_stl)
    if step_path:
        src_step = Path(step_path).expanduser().resolve()
        if src_step.is_file() and src_step.stat().st_size > 0 and src_step != (job_dir / "rebuilt_cad_mm.step").resolve():
            _shutil.copy2(src_step, job_dir / "rebuilt_cad_mm.step")
    if threemf_path:
        src_3mf = Path(threemf_path).expanduser().resolve()
        if src_3mf.is_file() and src_3mf.stat().st_size > 0 and src_3mf != (job_dir / "rebuilt_cad_mm.3mf").resolve():
            _shutil.copy2(src_3mf, job_dir / "rebuilt_cad_mm.3mf")

    # Resolve original scan mesh for ICP comparison
    out_dir = sdir / "output"
    eval_scan: Optional[Path] = None
    for cand in (
        job_dir / "work" / "scan_canonical.stl",
        job_dir / "work" / "scan_clean.stl",
        out_dir / "edited_part_mm.stl",
        out_dir / "stitched_full_360_mm.stl",
        out_dir / "calibrated_part_mm.stl",
        out_dir / "print_ready_cad_mm.stl",
    ):
        if cand.is_file() and cand.stat().st_size > 0:
            eval_scan = cand
            break
    if eval_scan is None:
        raise FileNotFoundError(f"Could not locate reference scan mesh for session '{sdir.name}'")

    output_scale = float(job.get("output_scale") or 1.0)
    if abs(output_scale - 1.0) > 1e-4:
        deviation = compare_cad_to_scan(str(eval_scan), str(dst_stl), expected_scale=output_scale)
        cad_qa = qa_printability(str(dst_stl))
        cmp_png = job_dir / "cad_vs_scan_views.png"
        render_comparison_views(str(eval_scan), str(dst_stl), str(cmp_png), expected_scale=output_scale)
    else:
        deviation = compare_cad_to_scan(str(eval_scan), str(dst_stl))
        cad_qa = qa_printability(str(dst_stl))
        cmp_png = job_dir / "cad_vs_scan_views.png"
        render_comparison_views(str(eval_scan), str(dst_stl), str(cmp_png))
    cad_only_png = job_dir / "rebuilt_cad_mm_views.png"
    render_comparison_views(str(dst_stl), None, str(cad_only_png))

    try:
        from backend.cad_agent.runners import _compute_per_face_bundle, _prepare_scaled_eval_scan

        pf_eval_scan = (
            _prepare_scaled_eval_scan(eval_scan, job_dir, output_scale)
            if abs(output_scale - 1.0) > 1e-4
            else eval_scan
        )
        per_face_mm, per_face_details = _compute_per_face_bundle(
            pf_eval_scan,
            dst_stl,
            cad_to_scan_transform=deviation.get("cad_to_scan_transform") if isinstance(deviation, dict) else None,
            open_bottom_scan=bool(deviation.get("open_bottom_scan_detected")) if isinstance(deviation, dict) else False,
        )
        if per_face_mm is not None and isinstance(deviation, dict):
            deviation["per_face_mm"] = per_face_mm
            job["per_face_mm"] = per_face_mm
        if per_face_details and isinstance(deviation, dict):
            deviation["per_face_details"] = per_face_details
            job["per_face_details"] = per_face_details
    except Exception:
        pass

    grade_upper = str(deviation.get("grade") or "").upper()
    is_user_revision = int(job.get("revision_count") or 0) > 0
    if is_user_revision:
        passed_qa = bool(cad_qa.get("printable", True)) and bool(cad_qa.get("watertight", True))
    else:
        passed_qa = grade_upper != "FAIL" and bool(cad_qa.get("printable", True))
    promoted_extra: List[str] = []
    if passed_qa:
        import threading as _threading

        raw_out_dir = sdir / "output"
        if raw_out_dir.is_symlink():
            raise ValueError("Refusing symlink for session output directory.")
        out_dir.mkdir(parents=True, exist_ok=True)
        raw_out_stl = out_dir / "rebuilt_cad_mm.stl"
        if raw_out_stl.is_symlink():
            raise ValueError("Refusing symlink for rebuilt_cad_mm.stl.")
        tmp_stl = out_dir / f".rebuilt_cad_mm.{os.getpid()}.{_threading.get_ident()}.{_time.time_ns()}.tmp.stl"
        if tmp_stl.is_symlink():
            raise ValueError("Refusing symlink for temp rebuilt_cad_mm.stl.")
        try:
            _shutil.copy2(dst_stl, tmp_stl)
            os.replace(tmp_stl, raw_out_stl)
        except Exception:
            try:
                tmp_stl.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        for extra_name in ("rebuilt_cad_mm.step", "rebuilt_cad_mm.3mf", "preview.stl"):
            ep = job_dir / extra_name
            raw_dst = out_dir / extra_name
            if raw_dst.is_symlink():
                raise ValueError(f"Refusing symlink for promoted CAD deliverable: {extra_name}")
            if ep.is_file() and not ep.is_symlink() and ep.stat().st_size > 0:
                tmp_ep = out_dir / f".{extra_name}.{os.getpid()}.{_threading.get_ident()}.{_time.time_ns()}.tmp"
                if tmp_ep.is_symlink():
                    raise ValueError(f"Refusing symlink for temp deliverable: {extra_name}")
                try:
                    _shutil.copy2(ep, tmp_ep)
                    os.replace(tmp_ep, raw_dst)
                except Exception:
                    try:
                        tmp_ep.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
                promoted_extra.append(extra_name)
            elif raw_dst.is_file():
                # Clear stale sibling deliverables left over from an earlier CAD job
                raw_dst.unlink(missing_ok=True)
        try:
            out_cmp_png = out_dir / "comparison_views.png"
            out_scan_only = out_dir / "scan_only_views.png"
            if out_cmp_png.is_file() and not out_cmp_png.is_symlink() and not out_scan_only.exists():
                _shutil.copy2(out_cmp_png, out_scan_only)
            if cmp_png.is_file() and not cmp_png.is_symlink():
                _shutil.copy2(cmp_png, out_cmp_png)
                _shutil.copy2(cmp_png, out_dir / "cad_vs_scan_views.png")
            if cad_only_png.is_file() and not cad_only_png.is_symlink():
                _shutil.copy2(cad_only_png, out_dir / "rebuilt_cad_mm_views.png")
        except Exception:
            pass

    now_iso = _dt.now().isoformat(timespec="seconds")
    job["deviation"] = deviation
    job["printability"] = cad_qa
    job["promoted"] = passed_qa
    job["waiting_for_agent"] = False
    job["pending_revision_prompt"] = None
    job["pending_revision_file"] = None
    job["pending_revision_image"] = None
    job["rebuilt_stl_url"] = f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.stl"
    job["stage"] = "done"
    job["progress"] = 1.0
    job["status"] = "completed"
    job["last_activity_at"] = now_iso
    job["last_activity_epoch"] = _time.time()
    if summary:
        job["latest_reply"] = str(summary).strip()[:4000]
        (job_dir / "ai_response.md").write_text(str(summary), encoding="utf-8")
    # Refresh artifact list
    known = {a.get("name") for a in job.get("artifacts", []) if isinstance(a, dict)}
    for fp in sorted(job_dir.iterdir()):
        if fp.is_file() and not fp.is_symlink() and fp.name not in known and fp.name != "job_state.json":
            job.setdefault("artifacts", []).append({
                "name": fp.name,
                "url": f"/api/cad-agent/jobs/{job_id}/artifacts/{fp.name}",
            })
            known.add(fp.name)
    if passed_qa:
        job["latest_activity"] = f"Completed via MCP agent '{agent_name}' (Grade={grade_upper})"
        job.setdefault("log", []).append(
            f"[MCP Agent: {agent_name}] Submitted verified CAD! Grade={grade_upper}, P95={deviation.get('p95_mm')} mm, Printable={cad_qa.get('printable')}."
        )
    else:
        job["latest_activity"] = f"Submitted CAD held by QA gate (Grade={grade_upper}, Printable={cad_qa.get('printable')})"
        job.setdefault("log", []).append(
            f"[MCP Agent: {agent_name}] QA GATE HELD: Grade={grade_upper}, Printable={cad_qa.get('printable')}, P95={deviation.get('p95_mm')} mm — not promoted."
        )
    _write_cad_job_state(job_dir, job)

    # Update session.json only when passed_qa (never wipe prior accepted CAD on failed retry!)
    meta_path = sdir / "session.json"
    if meta_path.is_file():
        try:
            sdata = json.loads(meta_path.read_text(encoding="utf-8"))
            attempt_rec = {
                "job_id": job_id,
                "part_name": job.get("part_name") or sdir.name,
                "cad_adapter": job.get("cad_adapter") or "solidcraft",
                "stl_filename": "rebuilt_cad_mm.stl" if passed_qa else None,
                "stl_url": (
                    f"/api/sessions/{sdir.name}/artifacts/rebuilt_cad_mm.stl"
                    if passed_qa
                    else f"/api/cad-agent/jobs/{job_id}/artifacts/rebuilt_cad_mm.stl"
                ),
                "promoted": passed_qa,
                "grade": grade_upper,
                "dimensions_mm": cad_qa.get("extents_mm"),
                "watertight": cad_qa.get("watertight"),
                "printable": cad_qa.get("printable"),
                "deviation": deviation,
                "revision_count": int(job.get("revision_count") or 0),
                "promoted_files": promoted_extra,
                "completed_at": now_iso,
            }
            sdata["last_cad_attempt"] = attempt_rec
            if passed_qa or not (isinstance(sdata.get("cad_rebuild"), dict) and sdata["cad_rebuild"].get("promoted")):
                sdata["cad_rebuild"] = attempt_rec
            tmp_meta = meta_path.with_suffix(".tmp")
            tmp_meta.write_text(json.dumps(sdata, indent=2), encoding="utf-8")
            tmp_meta.replace(meta_path)
        except Exception:
            pass

    return {
        "ok": True,
        "job_id": job_id,
        "promoted": passed_qa,
        "grade": grade_upper,
        "deviation": deviation,
        "printability": cad_qa,
    }


# ---------------------------------------------------------------------------
# 8. Active Vision Loopback MCP Tools (Track AV-3)
# ---------------------------------------------------------------------------
_ACTIVE_VISION_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ACTIVE_VISION_SESSION_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,95}\Z")
_ACTIVE_VISION_MAX_HTTP_BYTES = 1 * 1024 * 1024  # 1 MiB
_ACTIVE_VISION_MAX_ERROR_BYTES = 64 * 1024  # 64 KiB
_ACTIVE_VISION_MAX_JSON_BYTES = 1 * 1024 * 1024  # 1 MiB
_ACTIVE_VISION_DEFAULT_TIMEOUT_S = 30.0
_ACTIVE_VISION_NBV_TIMEOUT_S = 180.0


class _ActiveVisionNoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP redirects so loopback requests can never be redirected off-host."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            "HTTP redirects are disabled for Active Vision loopback requests",
            headers,
            fp,
        )


def _validate_active_vision_session_id(session_id: Any) -> str:
    """Strictly validate an Active Vision session_id (no traversal, slashes, whitespace, or control chars)."""
    if not isinstance(session_id, str) or not _ACTIVE_VISION_SESSION_ID_RE.fullmatch(session_id):
        raise ValueError(
            "Invalid session_id: must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$ with no slashes or path traversal"
        )
    return session_id


_DOTENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DOTENV_MAX_BYTES = 256 * 1024


def _read_repo_dotenv_key(key: str, *, env_path: Optional[Path] = None) -> str:
    """Silently read one key from the repo `.env` strictly in memory (never mutates `os.environ`).

    When `env_path` is omitted, skips auto-loading under pytest so unit tests are
    never polluted by a developer's local `.env` file.
    """
    if not _DOTENV_KEY_RE.match(key):
        return ""
    if env_path is None:
        if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules:
            return ""
        target = Path(__file__).resolve().parent.parent / ".env"
    else:
        target = Path(env_path)
    try:
        if target.is_symlink():
            return ""
        parent = target.parent
        if parent != target and str(parent) not in ("/tmp", "/var") and parent.is_symlink():
            return ""
        if not target.is_file() or target.stat().st_size > _DOTENV_MAX_BYTES:
            return ""
        raw_text = target.read_text(encoding="utf-8")
    except OSError:
        return ""

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") and len(line) > 7:
            line = line[7:].strip()
        if "=" not in line:
            continue
        k, raw_val = line.split("=", 1)
        if k.strip() != key:
            continue
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            quote = val[0]
            inner = val[1:-1]
            if quote == '"':
                inner = (
                    inner.replace("\\n", "\n")
                    .replace("\\r", "\r")
                    .replace('\\"', '"')
                    .replace("\\\\", "\\")
                )
            val = inner
        elif " #" in val:
            val = val.split(" #", 1)[0].strip()
        return val.strip()
    return ""


def _validate_loopback_studio_url(raw_url: Optional[str] = None) -> Tuple[str, str]:
    """Validate OrbitScan Studio base URL is strictly loopback http(s) with zero SSRF vectors.

    Returns ``(clean_base_url, scheme)``.
    """
    if raw_url is None:
        url = os.environ.get("ORBITSCAN_STUDIO_URL", "").strip()
        if not url:
            url = _read_repo_dotenv_key("ORBITSCAN_STUDIO_URL")
        if not url:
            url = "https://127.0.0.1:8443"
    else:
        url = str(raw_url).strip()
        if not url:
            raise ValueError("ORBITSCAN_STUDIO_URL must not be empty")

    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in url):
        raise ValueError("ORBITSCAN_STUDIO_URL must not contain whitespace or control characters")

    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError(
            f"ORBITSCAN_STUDIO_URL scheme '{scheme or 'none'}' is forbidden; only http:// and https:// are allowed"
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError("ORBITSCAN_STUDIO_URL must not contain userinfo credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("ORBITSCAN_STUDIO_URL must not contain query parameters or fragments")
    if parsed.path not in ("", "/"):
        raise ValueError("ORBITSCAN_STUDIO_URL must be a base origin without a sub-path")

    host = (parsed.hostname or "").strip().lower()
    if host not in _ACTIVE_VISION_LOOPBACK_HOSTS:
        raise ValueError(
            f"ORBITSCAN_STUDIO_URL host '{host or 'empty'}' is forbidden; "
            "only loopback hosts (127.0.0.1, localhost, ::1) are allowed"
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in ORBITSCAN_STUDIO_URL: {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("ORBITSCAN_STUDIO_URL port out of range")

    host_part = f"[{host}]" if ":" in host else host
    clean_base = f"{scheme}://{host_part}{f':{port}' if port is not None else ''}"
    return clean_base, scheme


def _scrub_secret_value(obj: Any, secret: str) -> Any:
    """Recursively redact `secret` from error payloads so `ORBITSCAN_API_TOKEN` can never leak."""
    if not secret:
        return obj
    if isinstance(obj, str):
        return obj.replace(secret, "[REDACTED]")
    if isinstance(obj, dict):
        return {k: _scrub_secret_value(v, secret) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_secret_value(v, secret) for v in obj]
    return obj


def _active_vision_http_request(
    method: str,
    api_path: str,
    *,
    payload: Optional[Dict[str, Any]] = None,
    timeout_s: float = _ACTIVE_VISION_DEFAULT_TIMEOUT_S,
) -> Dict[str, Any]:
    """Perform a strictly loopback-only HTTP(S) JSON request to OrbitScan Studio."""
    base_url, scheme = _validate_loopback_studio_url()
    if not api_path.startswith("/api/sessions/") or ".." in api_path or any(ch.isspace() for ch in api_path):
        raise ValueError("Invalid Active Vision API path")

    full_url = f"{base_url}{api_path}"
    headers: Dict[str, str] = {"Accept": "application/json"}
    body_bytes: Optional[bytes] = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    token = os.environ.get("ORBITSCAN_API_TOKEN", "").strip() or _read_repo_dotenv_key("ORBITSCAN_API_TOKEN")
    if token:
        headers["X-OrbitScan-Token"] = token

    req = urllib.request.Request(full_url, data=body_bytes, headers=headers, method=method.upper())

    handlers: List[Any] = [urllib.request.ProxyHandler({}), _ActiveVisionNoRedirectHandler()]
    if scheme == "https":
        # Self-signed local dev certs are permitted strictly on verified loopback hosts only.
        handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    opener = urllib.request.build_opener(*handlers)

    try:
        with opener.open(req, timeout=timeout_s) as resp:
            raw = resp.read(_ACTIVE_VISION_MAX_HTTP_BYTES + 1)
            if len(raw) > _ACTIVE_VISION_MAX_HTTP_BYTES:
                return {"ok": False, "error": "Studio response exceeded maximum allowed size"}
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                return {"ok": True}
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return {"ok": False, "error": "Studio returned non-JSON response"}
            if isinstance(parsed, dict):
                return _scrub_secret_value(parsed, token)
            return _scrub_secret_value({"ok": True, "result": parsed}, token)
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        raw_err = b""
        try:
            raw_err = exc.read(_ACTIVE_VISION_MAX_ERROR_BYTES)
        except Exception:
            pass
        detail: Any = None
        err_text = raw_err.decode("utf-8", errors="replace").strip()
        if err_text:
            try:
                parsed_err = json.loads(err_text)
                if isinstance(parsed_err, dict):
                    detail = parsed_err.get("detail") or parsed_err.get("error") or parsed_err.get("message") or parsed_err
                else:
                    detail = parsed_err
            except json.JSONDecodeError:
                detail = err_text[:500]
        if detail is None:
            detail = f"HTTP {code}: {exc.reason or 'Request failed'}"
        safe_detail = _scrub_secret_value(detail, token)
        safe_error = (
            safe_detail
            if isinstance(safe_detail, str)
            else _scrub_secret_value(f"HTTP {code}: {json.dumps(safe_detail, default=str)[:500]}", token)
        )
        return {
            "ok": False,
            "status_code": code,
            "error": safe_error,
            "detail": safe_detail,
        }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        safe_msg = _scrub_secret_value(f"Loopback Studio request failed: {reason}", token)
        return {"ok": False, "error": safe_msg}


def _require_finite_float(val: Any, name: str, *, min_val: Optional[float] = None, max_val: Optional[float] = None) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    out = float(val)
    if not math.isfinite(out):
        raise ValueError(f"{name} must be a finite number")
    if min_val is not None and out < min_val:
        raise ValueError(f"{name} must be >= {min_val}")
    if max_val is not None and out > max_val:
        raise ValueError(f"{name} must be <= {max_val}")
    return out


def _require_int_in_range(val: Any, name: str, *, min_val: int, max_val: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name} must be an integer between {min_val} and {max_val}")
    if val < min_val or val > max_val:
        raise ValueError(f"{name} must be an integer between {min_val} and {max_val}")
    return val


def _require_vec3(val: Any, name: str) -> List[float]:
    if not isinstance(val, (list, tuple)) or len(val) != 3:
        raise ValueError(f"{name} must be a 3-element [x, y, z] list of finite numbers")
    return [_require_finite_float(item, f"{name}[{idx}]") for idx, item in enumerate(val)]


def _check_no_symlink_local_path(raw_path: Any, *, field_name: str, must_exist: bool) -> Path:
    """Reject symlinks (on target or immediate parent) before resolving a local file path."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError(f"{field_name} must be a non-empty path string")
    clean = raw_path.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
        raise ValueError(f"{field_name} must not contain control characters")
    p = Path(clean).expanduser()
    if p.is_symlink():
        raise ValueError(f"Refusing symlinked {field_name}: {clean}")
    if p.parent != p and str(p.parent) not in ("/tmp", "/var") and p.parent.is_symlink():
        raise ValueError(f"Refusing symlinked parent directory for {field_name}: {clean}")
    resolved = p.resolve()
    if resolved.is_symlink():
        raise ValueError(f"Refusing symlinked {field_name}: {clean}")
    if must_exist:
        if not resolved.is_file():
            raise FileNotFoundError(f"{field_name} not found: {resolved}")
    else:
        if resolved.is_dir():
            raise ValueError(f"{field_name} must be a file path, not a directory")
    return resolved


def _load_capped_json_file(path: Path, *, field_name: str) -> Any:
    st = path.stat()
    if st.st_size > _ACTIVE_VISION_MAX_JSON_BYTES:
        raise ValueError(
            f"{field_name} exceeds maximum allowed JSON size ({_ACTIVE_VISION_MAX_JSON_BYTES // 1024} KB)"
        )
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {field_name}: {exc}") from exc


def active_vision_status(session_id: str) -> Dict[str, Any]:
    """Query Active Vision arming state, shot budget, calibration, and rig readiness for a session."""
    sid = _validate_active_vision_session_id(session_id)
    return _active_vision_http_request("GET", f"/api/sessions/{sid}/active-vision/status")


_ACTIVE_VISION_ALLOWED_LED_MASKS = frozenset({0, 1, 2, 4, 8})


def _require_one_hot_led_mask(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in _ACTIVE_VISION_ALLOWED_LED_MASKS:
        raise ValueError("led_mask must be one-hot in {0, 1, 2, 4, 8}")
    return value


def plan_nbv_views(
    session_id: str,
    max_views: int = 12,
    min_views_threshold: int = 2,
    prefer_closeup_zoom: float = 1.5,
    enable_torch_below_deg: float = 45.0,
) -> Dict[str, Any]:
    """Plan Next-Best-View (NBV) infill capture poses for under-observed regions of a scanned session."""
    sid = _validate_active_vision_session_id(session_id)
    payload: Dict[str, Any] = {
        "max_views": _require_int_in_range(max_views, "max_views", min_val=1, max_val=24),
        "min_views_threshold": _require_int_in_range(min_views_threshold, "min_views_threshold", min_val=1, max_val=20),
        "prefer_closeup_zoom": _require_finite_float(
            prefer_closeup_zoom, "prefer_closeup_zoom", min_val=0.5, max_val=8.0
        ),
        "enable_torch_below_deg": _require_finite_float(
            enable_torch_below_deg, "enable_torch_below_deg", min_val=0.0, max_val=90.0
        ),
    }
    return _active_vision_http_request("POST", f"/api/sessions/{sid}/active-vision/plan-nbv", payload=payload)


def capture_active_closeup(
    session_id: str,
    turntable_deg: Optional[float] = None,
    arm_deg: Optional[float] = None,
    target_xyz_mm: Optional[List[float]] = None,
    normal_xyz: Optional[List[float]] = None,
    feature_span_mm: Optional[float] = None,
    zoom_factor: Optional[float] = None,
    torch: Optional[bool] = None,
    led_mask: int = 0,
    focus_mode: str = "auto",
    focus_position: Optional[float] = None,
    ev_bias: float = 0.0,
    purpose: str = "cad_inspect",
) -> Dict[str, Any]:
    """Capture a targeted close-up photo from the armed Active Vision rig for CAD inspection."""
    sid = _validate_active_vision_session_id(session_id)
    clean_focus = str(focus_mode or "auto").strip()
    if not clean_focus or len(clean_focus) > 32:
        raise ValueError("focus_mode must be a non-empty string (<= 32 chars)")
    clean_purpose = str(purpose or "cad_inspect").strip()[:64] or "cad_inspect"

    payload: Dict[str, Any] = {
        "led_mask": _require_one_hot_led_mask(led_mask),
        "focus_mode": clean_focus,
        "ev_bias": _require_finite_float(ev_bias, "ev_bias", min_val=-2.0, max_val=2.0),
        "purpose": clean_purpose,
    }
    if zoom_factor is not None:
        payload["zoom_factor"] = _require_finite_float(zoom_factor, "zoom_factor", min_val=0.5, max_val=8.0)
    if torch is not None:
        if not isinstance(torch, bool):
            raise ValueError("torch must be a boolean")
        payload["torch"] = torch
    if turntable_deg is not None:
        payload["turntable_deg"] = _require_finite_float(turntable_deg, "turntable_deg", min_val=-720.0, max_val=720.0)
    if arm_deg is not None:
        payload["arm_deg"] = _require_finite_float(arm_deg, "arm_deg", min_val=15.0, max_val=65.0)
    if target_xyz_mm is not None:
        payload["target_xyz_mm"] = _require_vec3(target_xyz_mm, "target_xyz_mm")
    if normal_xyz is not None:
        payload["normal_xyz"] = _require_vec3(normal_xyz, "normal_xyz")
    if feature_span_mm is not None:
        payload["feature_span_mm"] = _require_finite_float(
            feature_span_mm, "feature_span_mm", min_val=0.1, max_val=2000.0
        )
    if focus_position is not None:
        payload["focus_position"] = _require_finite_float(focus_position, "focus_position", min_val=0.0, max_val=1.0)

    return _active_vision_http_request("POST", f"/api/sessions/{sid}/active-vision/capture", payload=payload)


def execute_nbv_infill(
    session_id: str,
    max_views: int = 12,
    views: Optional[List[Dict[str, Any]]] = None,
    settle_ms: int = 400,
) -> Dict[str, Any]:
    """Execute a Next-Best-View infill capture sequence on the armed Active Vision rig."""
    sid = _validate_active_vision_session_id(session_id)
    payload: Dict[str, Any] = {
        "max_views": _require_int_in_range(max_views, "max_views", min_val=1, max_val=24),
        "settle_ms": _require_int_in_range(settle_ms, "settle_ms", min_val=0, max_val=3000),
    }
    if views is not None:
        if not isinstance(views, list) or len(views) > 24 or not all(isinstance(v, dict) for v in views):
            raise ValueError("views must be a list of at most 24 pose objects")
        payload["views"] = views
    return _active_vision_http_request(
        "POST",
        f"/api/sessions/{sid}/active-vision/execute-nbv",
        payload=payload,
        timeout_s=_ACTIVE_VISION_NBV_TIMEOUT_S,
    )


_FLIP_VALID_NEXT_ACTIONS = frozenset({"closeup_photos", "pass2_scan", "either"})


def _clean_flip_str(raw: Any, name: str, *, max_len: int, required: bool = False) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"{name} must be a string")
    cleaned = "".join(ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127).strip()[:max_len]
    if required and not cleaned:
        raise ValueError(f"{name} must be a non-empty string")
    return cleaned


def request_part_flip(
    session_id: str,
    reason: str,
    target_orientation: str = "Flip the part upside down (180°) so the occluded underside faces upward",
    missing_features: Optional[List[str]] = None,
    next_action: str = "either",
) -> Dict[str, Any]:
    """Request that the user physically flip the part over and send an immediate notification."""
    sid = _validate_active_vision_session_id(session_id)
    clean_reason = _clean_flip_str(reason, "reason", max_len=500, required=True)
    clean_orient = _clean_flip_str(target_orientation, "target_orientation", max_len=200) or (
        "Flip the part upside down (180°) so the occluded underside faces upward"
    )
    clean_features: List[str] = []
    if missing_features is not None:
        if not isinstance(missing_features, list) or len(missing_features) > 12:
            raise ValueError("missing_features must be a list of at most 12 strings")
        for idx, item in enumerate(missing_features):
            c_item = _clean_flip_str(item, f"missing_features[{idx}]", max_len=120)
            if c_item:
                clean_features.append(c_item)
    clean_next = str(next_action or "either").strip().lower()
    if clean_next not in _FLIP_VALID_NEXT_ACTIONS:
        raise ValueError("next_action must be one of: closeup_photos, pass2_scan, either")

    payload: Dict[str, Any] = {
        "reason": clean_reason,
        "target_orientation": clean_orient,
        "missing_features": clean_features,
        "next_action": clean_next,
    }
    return _active_vision_http_request(
        "POST",
        f"/api/sessions/{sid}/active-vision/request-flip",
        payload=payload,
    )


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _require_prescan_zoom(value: Any, name: str = "zoom_factor") -> float:
    return round(_require_finite_float(value, name, min_val=0.5, max_val=8.0), 2)


def _trim_prescan_mcp_response(res: Any) -> Any:
    """Trim chat_events / pending_scan_payload from MCP responses to keep context lean."""
    if not isinstance(res, dict):
        return res
    ps = res.get("prescan_setup")
    if not isinstance(ps, dict):
        return res
    ps_copy = dict(ps)
    ps_copy["chat_event_count"] = len(ps_copy.get("chat_events") or [])
    ps_copy.pop("chat_events", None)
    ps_copy.pop("pending_scan_payload", None)
    out = dict(res)
    out["prescan_setup"] = ps_copy
    return out


def prescan_setup_status(session_id: str) -> Dict[str, Any]:
    """Query AI-Assisted Pre-Scan Setup status, camera capabilities, probes, and calibration lock."""
    sid = _validate_active_vision_session_id(session_id)
    return _trim_prescan_mcp_response(_active_vision_http_request("GET", f"/api/sessions/{sid}/prescan-setup/status"))


def probe_prescan_view(
    session_id: str,
    turntable_deg: Optional[float] = None,
    arm_deg: Optional[float] = None,
    zoom_factor: Optional[float] = None,
    focus_mode: Optional[str] = None,
    focus_position: Optional[float] = None,
    torch: Optional[bool] = None,
    ev_bias: Optional[float] = None,
    keep_optics: Optional[bool] = None,
    include_cv_metrics: bool = True,
    include_image_data: bool = True,
) -> Dict[str, Any]:
    """Capture a pre-scan probe view with fine continuous zoom control (0.50..8.00, 0.01 precision)."""
    sid = _validate_active_vision_session_id(session_id)
    payload: Dict[str, Any] = {
        "include_cv_metrics": _require_bool(include_cv_metrics, "include_cv_metrics"),
    }
    if turntable_deg is not None:
        payload["turntable_deg"] = _require_finite_float(turntable_deg, "turntable_deg", min_val=-720.0, max_val=720.0)
    if arm_deg is not None:
        payload["arm_deg"] = _require_finite_float(arm_deg, "arm_deg", min_val=15.0, max_val=65.0)
    if zoom_factor is not None:
        payload["zoom_factor"] = _require_prescan_zoom(zoom_factor, "zoom_factor")
    if focus_mode is not None:
        clean_focus = _clean_flip_str(focus_mode, "focus_mode", max_len=32, required=True)
        payload["focus_mode"] = clean_focus
    if focus_position is not None:
        payload["focus_position"] = _require_finite_float(focus_position, "focus_position", min_val=0.0, max_val=1.0)
    if torch is not None:
        payload["torch"] = _require_bool(torch, "torch")
    if ev_bias is not None:
        payload["ev_bias"] = _require_finite_float(ev_bias, "ev_bias", min_val=-2.0, max_val=2.0)
    if keep_optics is not None:
        payload["keep_optics"] = _require_bool(keep_optics, "keep_optics")

    res = _active_vision_http_request(
        "POST",
        f"/api/sessions/{sid}/prescan-setup/probe",
        payload=payload,
    )
    want_img = _require_bool(include_image_data, "include_image_data")
    if want_img and isinstance(res, dict) and isinstance(res.get("probe"), dict):
        saved_rel = str(res["probe"].get("saved_path") or "").strip()
        if saved_rel:
            sdir = _mcp_scans_dir() / sid
            raw_cand = sdir / saved_rel
            if raw_cand.is_symlink():
                raise ValueError("Refusing symlinked probe image path")
            if raw_cand.exists():
                import base64 as _b64
                import io as _io
                from PIL import Image, ImageOps

                safe_path = _reject_symlink_chain_within(sdir, raw_cand, "prescan probe image")
                if safe_path.is_file():
                    with Image.open(safe_path) as im:
                        rgb = ImageOps.exif_transpose(im).convert("RGB")
                        if max(rgb.size) > 1024:
                            rgb.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
                        buf = _io.BytesIO()
                        rgb.save(buf, format="JPEG", quality=82, optimize=True)
                    res["_mcp_image_content"] = {
                        "data": _b64.b64encode(buf.getvalue()).decode("ascii"),
                        "mimeType": "image/jpeg",
                    }
    return _trim_prescan_mcp_response(res)


def run_prescan_optics_analysis(
    session_id: str,
    probe_ids: Optional[List[str]] = None,
    camera_capabilities: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run deterministic pre-scan framing, zoom, focus, torch, and calibration analysis over probe views."""
    sid = _validate_active_vision_session_id(session_id)
    payload: Dict[str, Any] = {}
    if probe_ids is not None:
        if not isinstance(probe_ids, list) or len(probe_ids) > 64:
            raise ValueError("probe_ids must be a list of at most 64 strings")
        clean_ids: List[str] = []
        for idx, item in enumerate(probe_ids):
            clean_ids.append(_clean_flip_str(item, f"probe_ids[{idx}]", max_len=128, required=True))
        payload["probe_ids"] = clean_ids
    if camera_capabilities is not None:
        if not isinstance(camera_capabilities, dict):
            raise ValueError("camera_capabilities must be a JSON object")
        payload["camera_capabilities"] = camera_capabilities

    return _trim_prescan_mcp_response(
        _active_vision_http_request(
            "POST",
            f"/api/sessions/{sid}/prescan-setup/analyze",
            payload=payload,
        )
    )


def request_part_removal_calibration(
    session_id: str,
    reason: str,
    allow_override: bool = True,
    planned_optics: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Request that the user remove the part for empty-platter calibration (user-overridable by default)."""
    sid = _validate_active_vision_session_id(session_id)
    clean_reason = _clean_flip_str(reason, "reason", max_len=500, required=True)
    payload: Dict[str, Any] = {
        "reason": clean_reason,
        "allow_override": _require_bool(allow_override, "allow_override"),
    }
    if planned_optics is not None:
        if not isinstance(planned_optics, dict):
            raise ValueError("planned_optics must be a JSON object")
        payload["planned_optics"] = dict(planned_optics)
    return _trim_prescan_mcp_response(
        _active_vision_http_request(
            "POST",
            f"/api/sessions/{sid}/prescan-setup/request-calibration",
            payload=payload,
        )
    )


def apply_prescan_optics(
    session_id: str,
    zoom_factor: float,
    focus_mode: str = "auto",
    focus_position: Optional[float] = None,
    focus_bracket_count: int = 1,
    focus_bracket_positions: Optional[List[float]] = None,
    torch: bool = False,
    auto_torch: bool = False,
    ev_bias: float = 0.0,
    capture_profile: Optional[str] = None,
    calibration_overridden: bool = False,
    notes: str = "",
    start_queued_scan: bool = False,
) -> Dict[str, Any]:
    """Apply continuous fine zoom (0.50..8.00, 0.01 precision), focus, torch, and EV optics to the session."""
    sid = _validate_active_vision_session_id(session_id)
    clean_focus = _clean_flip_str(focus_mode, "focus_mode", max_len=32, required=True)
    fb_count = _require_int_in_range(focus_bracket_count, "focus_bracket_count", min_val=1, max_val=5)
    clean_notes = _clean_flip_str(notes, "notes", max_len=500, required=False)

    payload: Dict[str, Any] = {
        "zoom_factor": _require_prescan_zoom(zoom_factor, "zoom_factor"),
        "focus_mode": clean_focus,
        "focus_bracket_count": fb_count,
        "torch": _require_bool(torch, "torch"),
        "auto_torch": _require_bool(auto_torch, "auto_torch"),
        "ev_bias": _require_finite_float(ev_bias, "ev_bias", min_val=-2.0, max_val=2.0),
        "calibration_overridden": _require_bool(calibration_overridden, "calibration_overridden"),
        "notes": clean_notes,
        "start_queued_scan": _require_bool(start_queued_scan, "start_queued_scan"),
    }
    if focus_position is not None:
        payload["focus_position"] = _require_finite_float(focus_position, "focus_position", min_val=0.0, max_val=1.0)
    if focus_bracket_positions is not None:
        if not isinstance(focus_bracket_positions, list) or len(focus_bracket_positions) > 5:
            raise ValueError("focus_bracket_positions must be a list of up to 5 focus positions in [0.0, 1.0]")
        if fb_count > 1 and len(focus_bracket_positions) < 2:
            raise ValueError("focus_bracket_positions must contain 2 to 5 positions when focus_bracket_count > 1")
        payload["focus_bracket_positions"] = [
            round(_require_finite_float(pos, f"focus_bracket_positions[{idx}]", min_val=0.0, max_val=1.0), 4)
            for idx, pos in enumerate(focus_bracket_positions)
        ]
    if capture_profile is not None:
        payload["capture_profile"] = _clean_flip_str(capture_profile, "capture_profile", max_len=64, required=True)

    return _trim_prescan_mcp_response(
        _active_vision_http_request(
            "POST",
            f"/api/sessions/{sid}/prescan-setup/apply",
            payload=payload,
        )
    )


def overlay_cad_on_closeup(
    cad_mesh_path: str,
    photo_path: str,
    out_png_path: str,
    turntable_deg: Optional[float] = None,
    arm_deg: Optional[float] = None,
    zoom_factor: float = 1.0,
    rig_calibration_path: Optional[str] = None,
    canonical_transform_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Project a CAD mesh wireframe onto an Active Vision close-up photo for sub-mm visual verification."""
    cad_p = _check_no_symlink_local_path(cad_mesh_path, field_name="cad_mesh_path", must_exist=True)
    photo_p = _check_no_symlink_local_path(photo_path, field_name="photo_path", must_exist=True)
    out_p = _check_no_symlink_local_path(out_png_path, field_name="out_png_path", must_exist=False)

    tt = _require_finite_float(turntable_deg, "turntable_deg", min_val=-720.0, max_val=720.0) if turntable_deg is not None else None
    arm = _require_finite_float(arm_deg, "arm_deg", min_val=15.0, max_val=65.0) if arm_deg is not None else None
    zf = _require_finite_float(zoom_factor, "zoom_factor", min_val=0.5, max_val=8.0)

    rig_cal: Optional[Dict[str, Any]] = None
    if rig_calibration_path is not None and str(rig_calibration_path).strip():
        cal_p = _check_no_symlink_local_path(
            rig_calibration_path, field_name="rig_calibration_path", must_exist=True
        )
        loaded_cal = _load_capped_json_file(cal_p, field_name="rig_calibration_path")
        if not isinstance(loaded_cal, dict):
            raise ValueError("rig_calibration_path must contain a JSON object")
        rig_cal = loaded_cal

    canonical_mat: Any = None
    if canonical_transform_path is not None and str(canonical_transform_path).strip():
        tf_p = _check_no_symlink_local_path(
            canonical_transform_path, field_name="canonical_transform_path", must_exist=True
        )
        loaded_tf = _load_capped_json_file(tf_p, field_name="canonical_transform_path")
        if isinstance(loaded_tf, dict):
            for key in ("canonical_to_mat_4x4", "matrix", "transform_4x4"):
                if key in loaded_tf:
                    loaded_tf = loaded_tf[key]
                    break
        if not isinstance(loaded_tf, list):
            raise ValueError("canonical_transform_path must contain a 4x4 matrix JSON array or transform object")
        canonical_mat = loaded_tf

    try:
        av_mod = importlib.import_module("backend.active_vision")
        proj_fn = getattr(av_mod, "project_cad_wireframe_on_photo", None)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Active Vision projection helper unavailable (backend.active_vision not available): {exc}",
        }
    if not callable(proj_fn):
        return {
            "ok": False,
            "error": "Active Vision projection helper 'project_cad_wireframe_on_photo' not found in backend.active_vision",
        }

    res = proj_fn(
        str(cad_p),
        str(photo_p),
        str(out_p),
        rig_calibration=rig_cal,
        turntable_deg=tt,
        arm_deg=arm,
        zoom_factor=zf,
        canonical_to_mat_4x4=canonical_mat,
    )
    if isinstance(res, dict):
        return res
    return {"ok": True, "out_png_path": str(out_p), "result": res}


def _import_meshkit_module(mod_name: str) -> Any:
    """Lazy-import a `meshkit.*` module, falling back to `tools/meshkit/src` on `sys.path`."""
    try:
        return importlib.import_module(mod_name)
    except ImportError:
        mk_src = Path(__file__).resolve().parent.parent / "tools" / "meshkit" / "src"
        mk_src_str = str(mk_src)
        if mk_src.is_dir() and mk_src_str not in sys.path:
            sys.path.insert(0, mk_src_str)
        return importlib.import_module(mod_name)


def scan_part_frame(
    mesh_path: str,
    out_path: Optional[str] = None,
    confidence_json_path: Optional[str] = None,
    upper_z_fraction: float = 0.65,
    samples: int = 25000,
) -> Dict[str, Any]:
    """Recover canonical CAD part frame (+Z upright, X=0 bilateral symmetry) with optional confidence masking."""
    _reject_symlink_and_ancestors(Path(mesh_path).expanduser(), field_name="mesh_path")
    if out_path is not None:
        _reject_symlink_and_ancestors(Path(out_path).expanduser(), field_name="out_path")
    if confidence_json_path is not None:
        _reject_symlink_and_ancestors(Path(confidence_json_path).expanduser(), field_name="confidence_json_path")
    mod = _import_meshkit_module("meshkit.part_frame")
    return mod.find_part_frame(
        mesh_path,
        out_path=out_path,
        confidence_json=confidence_json_path,
        upper_z_fraction=upper_z_fraction,
        samples=samples,
    )


def project_3d_grid(
    mesh_path: str,
    out_png: str,
    session_dir: Optional[str] = None,
    photo_entries: Optional[List[Dict[str, Any]]] = None,
    canonical_transform_4x4: Optional[Any] = None,
    grid_step_mm: float = 10.0,
    plane: str = "xy",
    plane_offset_mm: float = 0.0,
    points_3d: Optional[List[Any]] = None,
    max_views: int = 4,
) -> Dict[str, Any]:
    """Render a labeled millimeter coordinate grid and optional named 3D probe points onto calibrated photos."""
    _reject_symlink_and_ancestors(Path(mesh_path).expanduser(), field_name="mesh_path")
    _reject_symlink_and_ancestors(Path(out_png).expanduser(), field_name="out_png")
    if session_dir is not None:
        _reject_symlink_and_ancestors(Path(session_dir).expanduser(), field_name="session_dir")
    mod = _import_meshkit_module("meshkit.photo_grid")
    return mod.project_3d_grid_on_photos(
        mesh_path,
        out_png,
        session_dir=session_dir,
        photo_entries=photo_entries,
        canonical_transform_4x4=canonical_transform_4x4,
        grid_step_mm=grid_step_mm,
        plane=plane,
        plane_offset_mm=plane_offset_mm,
        points_3d=points_3d,
        max_views=max_views,
    )


def triangulate_photo_feature(
    observations: List[Dict[str, Any]],
    canonical_transform_4x4: Optional[Any] = None,
) -> Dict[str, Any]:
    """Triangulate a 3D feature point from >= 2 calibrated photo observations via DLT + LM refinement."""
    mod = _import_meshkit_module("meshkit.photo_grid")
    return mod.triangulate_photo_feature(
        observations,
        canonical_transform_4x4=canonical_transform_4x4,
    )


# ---------------------------------------------------------------------------
# 10. On-Demand Scan & Reference Photo Fetch Tools (Always-Available MCP)
# ---------------------------------------------------------------------------
_SCAN_PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"})
_SCAN_PHOTO_SOURCES = frozenset({"scan_frames", "reference_photos", "active_closeups"})
_SCAN_PHOTO_MAX_JSON_BYTES = 16 * 1024 * 1024
_SCAN_PHOTO_MAX_IMAGE_BYTES = 80 * 1024 * 1024


def _reject_symlink_chain_within(base_dir: Path, target: Path, label: str) -> Path:
    """Resolve `target` strictly inside `base_dir` while rejecting symlinks on target and non-root ancestors."""
    if base_dir.is_symlink():
        raise ValueError(f"Refusing symlinked directory for {label}")
    resolved_base = base_dir.resolve()
    raw_path = target.expanduser()
    if raw_path.is_symlink():
        raise ValueError(f"Refusing symlinked {label}: {raw_path.name}")
    # Check relative parts inside base_dir when target is already under raw base_dir
    for anc in (raw_path, *raw_path.parents):
        if anc == base_dir or anc == resolved_base:
            break
        if anc.is_absolute() and len(anc.parts) <= 2:
            break
        if anc.is_symlink():
            raise ValueError(f"Refusing symlinked path segment for {label}: {anc.name}")
    resolved = raw_path.resolve()
    if not resolved.is_relative_to(resolved_base):
        raise ValueError(f"Refusing path outside allowed session directory for {label}")
    return resolved


def _resolve_photo_session_dir(session_id: str) -> Tuple[str, Path]:
    sid = _validate_active_vision_session_id(session_id)
    scans_dir = _mcp_scans_dir()
    if scans_dir.is_symlink():
        raise ValueError("Refusing symlinked scans directory")
    sdir_raw = scans_dir / sid
    if sdir_raw.is_symlink():
        raise ValueError(f"Refusing symlinked session directory: {sid}")
    sdir = _reject_symlink_chain_within(scans_dir, sdir_raw, "session")
    if not sdir.is_dir():
        raise FileNotFoundError(f"Scan session not found: {sid}")
    return sid, sdir


def _load_session_meta_for_photos(sdir: Path) -> Dict[str, Any]:
    meta_raw = sdir / "session.json"
    if not meta_raw.exists():
        return {}
    meta_path = _reject_symlink_chain_within(sdir, meta_raw, "session.json")
    if not meta_path.is_file():
        return {}
    if meta_path.stat().st_size > _SCAN_PHOTO_MAX_JSON_BYTES:
        raise ValueError("session.json exceeds maximum allowed size (16 MiB)")
    loaded = json.loads(meta_path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _angular_diff_deg(a: float, b: float) -> float:
    return abs(((float(a) - float(b) + 180.0) % 360.0) - 180.0)


def _collect_session_photo_catalog(sdir: Path, meta: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Enumerate scan frames (in capture order), reference photos, and Active Vision close-ups safely."""
    frames_dir = sdir / "frames"
    scan_frames: List[Dict[str, Any]] = []
    meta_frames = meta.get("frames")
    if isinstance(meta_frames, list) and meta_frames:
        for idx, rec in enumerate(meta_frames):
            if not isinstance(rec, dict):
                continue
            fname = str(rec.get("filename") or "").strip()
            if not fname:
                continue
            clean_name = Path(fname).name
            if clean_name != fname:
                continue
            fp = frames_dir / clean_name
            exists = False
            size_bytes = 0
            if not frames_dir.is_symlink() and not fp.is_symlink():
                try:
                    safe_fp = _reject_symlink_chain_within(sdir, fp, "scan frame")
                    if safe_fp.is_file():
                        exists = True
                        size_bytes = int(safe_fp.stat().st_size)
                except ValueError:
                    exists = False
            rp = rec.get("rig_pose") if isinstance(rec.get("rig_pose"), dict) else {}
            an = rec.get("analysis") if isinstance(rec.get("analysis"), dict) else {}
            pose = an.get("pose") if isinstance(an.get("pose"), dict) else {}
            qual = an.get("quality") if isinstance(an.get("quality"), dict) else {}
            tt_deg = rp.get("turntable_deg")
            arm_deg = rp.get("arm_deg")
            az_deg = pose.get("azimuth_deg") if pose.get("azimuth_deg") is not None else tt_deg
            el_deg = pose.get("elevation_deg") if pose.get("elevation_deg") is not None else arm_deg
            scan_frames.append({
                "source": "scan_frames",
                "photo_number": len(scan_frames) + 1,
                "frame_index": idx,
                "frame_id": str(rec.get("id") or f"f_{idx + 1}"),
                "filename": clean_name,
                "scan_pass": 2 if int(rec.get("scan_pass") or 1) == 2 else 1,
                "ring": rp.get("ring"),
                "turntable_deg": round(float(tt_deg), 2) if isinstance(tt_deg, (int, float)) else None,
                "arm_deg": round(float(arm_deg), 2) if isinstance(arm_deg, (int, float)) else None,
                "azimuth_deg": round(float(az_deg), 2) if isinstance(az_deg, (int, float)) else None,
                "elevation_deg": round(float(el_deg), 2) if isinstance(el_deg, (int, float)) else None,
                "verdict": str(an.get("verdict") or "unknown"),
                "sharpness": round(float(qual["sharpness_global"]), 1) if isinstance(qual.get("sharpness_global"), (int, float)) else None,
                "markers_locked": int(pose["detected_markers"]) if isinstance(pose.get("detected_markers"), (int, float)) else None,
                "size_bytes": size_bytes,
                "exists": exists,
            })
    elif frames_dir.is_dir() and not frames_dir.is_symlink():
        for p in sorted(frames_dir.iterdir(), key=lambda x: x.name):
            if p.is_symlink() or not p.is_file() or p.suffix.lower() not in _SCAN_PHOTO_EXTS:
                continue
            scan_frames.append({
                "source": "scan_frames",
                "photo_number": len(scan_frames) + 1,
                "frame_index": len(scan_frames),
                "frame_id": p.stem,
                "filename": p.name,
                "scan_pass": 1,
                "ring": None,
                "turntable_deg": None,
                "arm_deg": None,
                "azimuth_deg": None,
                "elevation_deg": None,
                "verdict": "unknown",
                "sharpness": None,
                "markers_locked": None,
                "size_bytes": int(p.stat().st_size),
                "exists": True,
            })

    ref_dir = sdir / "reference_photos"
    reference_photos: List[Dict[str, Any]] = []
    if ref_dir.is_dir() and not ref_dir.is_symlink():
        for p in sorted(ref_dir.iterdir(), key=lambda x: x.name):
            if p.is_symlink() or not p.is_file() or p.suffix.lower() not in _SCAN_PHOTO_EXTS:
                continue
            if p.name.startswith(".") or p.name.endswith("_sheet.png"):
                continue
            reference_photos.append({
                "source": "reference_photos",
                "photo_number": len(reference_photos) + 1,
                "frame_index": len(reference_photos),
                "frame_id": p.stem,
                "filename": p.name,
                "size_bytes": int(p.stat().st_size),
                "exists": True,
            })

    cu_dir = sdir / "cad_job" / "active_closeups"
    active_closeups: List[Dict[str, Any]] = []
    if (sdir / "cad_job").is_dir() and not (sdir / "cad_job").is_symlink() and cu_dir.is_dir() and not cu_dir.is_symlink():
        for p in sorted(cu_dir.iterdir(), key=lambda x: x.name):
            if p.is_symlink() or not p.is_file() or p.suffix.lower() not in _SCAN_PHOTO_EXTS:
                continue
            cu_meta: Dict[str, Any] = {}
            sidecar = cu_dir / f"{p.stem}_meta.json"
            if sidecar.is_file() and not sidecar.is_symlink() and sidecar.stat().st_size <= _SCAN_PHOTO_MAX_JSON_BYTES:
                try:
                    loaded_sc = json.loads(sidecar.read_text(encoding="utf-8"))
                    if isinstance(loaded_sc, dict):
                        cu_meta = loaded_sc
                except Exception:
                    cu_meta = {}
            pose_sc = cu_meta.get("pose") if isinstance(cu_meta.get("pose"), dict) else {}
            optics_sc = cu_meta.get("optics") if isinstance(cu_meta.get("optics"), dict) else {}
            active_closeups.append({
                "source": "active_closeups",
                "photo_number": len(active_closeups) + 1,
                "frame_index": len(active_closeups),
                "frame_id": p.stem,
                "filename": p.name,
                "target_xyz_mm": cu_meta.get("target_xyz_mm"),
                "purpose": cu_meta.get("purpose"),
                "turntable_deg": pose_sc.get("turntable_deg", cu_meta.get("turntable_deg")),
                "arm_deg": pose_sc.get("arm_deg", cu_meta.get("arm_deg")),
                "zoom_factor": optics_sc.get("zoom_factor", cu_meta.get("zoom_factor")),
                "torch": optics_sc.get("torch", cu_meta.get("torch")),
                "size_bytes": int(p.stat().st_size),
                "exists": True,
            })

    return {
        "scan_frames": scan_frames,
        "reference_photos": reference_photos,
        "active_closeups": active_closeups,
    }


def list_scan_photos(
    session_id: str,
    source: str = "all",
    scan_pass: Optional[int] = None,
    min_elevation_deg: Optional[float] = None,
    max_elevation_deg: Optional[float] = None,
    target_azimuth_deg: Optional[float] = None,
    azimuth_tolerance_deg: float = 30.0,
    verdict: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    """List captured scan photos, uploaded reference photos, and Active Vision close-ups for a session."""
    sid, sdir = _resolve_photo_session_dir(session_id)
    src = str(source or "all").strip().lower()
    if src not in ("all", *_SCAN_PHOTO_SOURCES):
        raise ValueError("source must be one of: all, scan_frames, reference_photos, active_closeups")
    if scan_pass is not None and scan_pass not in (1, 2):
        raise ValueError("scan_pass must be 1 or 2")
    verdict_norm = str(verdict).strip().lower() if verdict is not None else None
    if verdict_norm is not None and verdict_norm not in ("pass", "warn", "reject"):
        raise ValueError("verdict must be one of: pass, warn, reject")
    lim = max(1, min(500, int(limit)))
    off = max(0, int(offset))
    az_tol = max(0.0, min(180.0, float(azimuth_tolerance_deg)))

    meta = _load_session_meta_for_photos(sdir)
    catalog = _collect_session_photo_catalog(sdir, meta)

    combined: List[Dict[str, Any]] = []
    keys = list(_SCAN_PHOTO_SOURCES) if src == "all" else [src]
    for k in keys:
        for item in catalog[k]:
            if k == "scan_frames":
                if scan_pass is not None and item.get("scan_pass") != scan_pass:
                    continue
                if verdict_norm is not None and str(item.get("verdict") or "").lower() != verdict_norm:
                    continue
                el_val = item.get("elevation_deg")
                if min_elevation_deg is not None and (el_val is None or float(el_val) < float(min_elevation_deg)):
                    continue
                if max_elevation_deg is not None and (el_val is None or float(el_val) > float(max_elevation_deg)):
                    continue
                if target_azimuth_deg is not None:
                    az_val = item.get("azimuth_deg")
                    if az_val is None or _angular_diff_deg(float(az_val), float(target_azimuth_deg)) > az_tol:
                        continue
            combined.append(item)

    sliced = combined[off : off + lim]
    return {
        "session_id": sid,
        "source": src,
        "total_scan_frames": len(catalog["scan_frames"]),
        "total_reference_photos": len(catalog["reference_photos"]),
        "total_active_closeups": len(catalog["active_closeups"]),
        "total_matched": len(combined),
        "returned_count": len(sliced),
        "offset": off,
        "photos": sliced,
    }


def _open_scan_image_for_export(sdir: Path, source: str, filename: str) -> Tuple[Path, Image.Image]:
    """Open a session photo safely (preferring converted JPEG/PNG in `recon_input/` for HEIC)."""
    from PIL import ImageOps

    subdir_map = {
        "scan_frames": sdir / "frames",
        "reference_photos": sdir / "reference_photos",
        "active_closeups": sdir / "cad_job" / "active_closeups",
    }
    base_dir = subdir_map[source]
    orig_path = _reject_symlink_chain_within(sdir, base_dir / filename, source)
    if not orig_path.is_file():
        raise FileNotFoundError(f"Photo file not found: {filename}")
    if orig_path.stat().st_size > _SCAN_PHOTO_MAX_IMAGE_BYTES:
        raise ValueError(f"Photo file exceeds size limit ({_SCAN_PHOTO_MAX_IMAGE_BYTES // (1024 * 1024)} MB)")

    read_path = orig_path
    if source == "scan_frames" and orig_path.suffix.lower() in (".heic", ".heif"):
        recon_in = sdir / "recon_input"
        if recon_in.is_dir() and not recon_in.is_symlink():
            stem = orig_path.stem
            for ext in (".jpg", ".jpeg", ".png"):
                cand = recon_in / f"{stem}{ext}"
                if cand.is_file() and not cand.is_symlink():
                    try:
                        read_path = _reject_symlink_chain_within(sdir, cand, "recon_input photo")
                        break
                    except ValueError:
                        continue
        if read_path.suffix.lower() in (".heic", ".heif"):
            try:
                import pillow_heif

                pillow_heif.register_heif_opener()
            except Exception as exc:
                raise RuntimeError(f"HEIC decoder unavailable for {filename}: {exc}") from exc

    with Image.open(read_path) as im:
        upright = ImageOps.exif_transpose(im)
        rgb = upright.convert("RGB")
        rgb.load()
    return orig_path, rgb


def fetch_scan_photo(
    session_id: str,
    source: str = "scan_frames",
    photo_number: Optional[int] = None,
    frame_index: Optional[int] = None,
    frame_id: Optional[str] = None,
    filename: Optional[str] = None,
    target_azimuth_deg: Optional[float] = None,
    target_elevation_deg: Optional[float] = None,
    scan_pass: Optional[int] = None,
    max_dim: int = 1600,
    out_path: Optional[str] = None,
    include_image_data: bool = True,
) -> Dict[str, Any]:
    """Fetch any scan frame, reference photo, or Active Vision close-up as a resized upright JPEG."""
    import base64 as _b64
    import io as _io
    import time as _time

    sid, sdir = _resolve_photo_session_dir(session_id)
    src = str(source or "scan_frames").strip().lower()
    if src not in _SCAN_PHOTO_SOURCES:
        raise ValueError("source must be one of: scan_frames, reference_photos, active_closeups")
    if scan_pass is not None and scan_pass not in (1, 2):
        raise ValueError("scan_pass must be 1 or 2")
    eff_max_dim = max(256, min(3200, int(max_dim)))

    meta = _load_session_meta_for_photos(sdir)
    catalog = _collect_session_photo_catalog(sdir, meta)
    items = catalog[src]
    if not items:
        raise FileNotFoundError(f"No photos found in '{src}' for session {sid}")

    chosen: Optional[Dict[str, Any]] = None
    if filename is not None and str(filename).strip():
        want_name = Path(str(filename).strip()).name
        if want_name != str(filename).strip():
            raise ValueError("filename must be a basename without directory separators")
        chosen = next((it for it in items if it["filename"] == want_name), None)
        if chosen is None:
            raise FileNotFoundError(f"Photo filename '{want_name}' not found in '{src}'")
    elif frame_id is not None and str(frame_id).strip():
        want_id = str(frame_id).strip()
        chosen = next((it for it in items if str(it.get("frame_id") or "") == want_id), None)
        if chosen is None:
            raise FileNotFoundError(f"Photo frame_id '{want_id}' not found in '{src}'")
    elif photo_number is not None:
        num = int(photo_number)
        if num == -1:
            chosen = items[-1]
        elif 1 <= num <= len(items):
            chosen = items[num - 1]
        else:
            raise ValueError(f"photo_number {num} out of range (1..{len(items)}, or -1 for last)")
    elif frame_index is not None:
        idx = int(frame_index)
        if idx == -1:
            chosen = items[-1]
        elif 0 <= idx < len(items):
            chosen = items[idx]
        else:
            raise ValueError(f"frame_index {idx} out of range (0..{len(items) - 1}, or -1 for last)")
    elif target_azimuth_deg is not None or target_elevation_deg is not None:
        pool = [
            it for it in items
            if (scan_pass is None or it.get("scan_pass", 1) == scan_pass) and it.get("exists", True)
        ]
        if not pool:
            raise FileNotFoundError(f"No matching photos available for requested pass in '{src}'")

        def _pose_dist(it: Dict[str, Any]) -> float:
            d = 0.0
            if target_azimuth_deg is not None:
                az = it.get("azimuth_deg")
                d += _angular_diff_deg(float(az), float(target_azimuth_deg)) if az is not None else 180.0
            if target_elevation_deg is not None:
                el = it.get("elevation_deg")
                d += abs(float(el) - float(target_elevation_deg)) * 1.5 if el is not None else 90.0
            return d

        chosen = min(pool, key=_pose_dist)
    else:
        raise ValueError("Specify photo_number, frame_index, frame_id, filename, or target_azimuth_deg/target_elevation_deg")

    orig_path, rgb = _open_scan_image_for_export(sdir, src, str(chosen["filename"]))
    orig_w, orig_h = rgb.size
    if max(orig_w, orig_h) > eff_max_dim:
        rgb.thumbnail((eff_max_dim, eff_max_dim), Image.Resampling.LANCZOS)
    out_w, out_h = rgb.size

    buf = _io.BytesIO()
    # Save upright RGB JPEG without EXIF/GPS metadata
    rgb.save(buf, format="JPEG", quality=90, optimize=True)
    jpeg_bytes = buf.getvalue()

    if out_path is not None and str(out_path).strip():
        dest_raw = Path(str(out_path).strip())
        if not dest_raw.is_absolute():
            dest_raw = sdir / dest_raw
        dest = _reject_symlink_chain_within(sdir, dest_raw, "out_path")
    else:
        fetch_dir_raw = sdir / "cad_job" / "fetched_photos"
        fetch_dir = _reject_symlink_chain_within(sdir, fetch_dir_raw, "fetched_photos")
        fetch_dir.mkdir(parents=True, exist_ok=True)
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(chosen["filename"])).stem).strip("._") or "photo"
        dest_name = f"{src}_{int(chosen['photo_number']):03d}_{safe_stem}.jpg"
        dest = _reject_symlink_chain_within(fetch_dir, fetch_dir / dest_name, "fetched photo")

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_name(f".{dest.name}.{os.getpid()}.{_time.monotonic_ns()}.tmp")
    if tmp_path.is_symlink():
        raise ValueError("Refusing symlinked temp output path")
    tmp_path.write_bytes(jpeg_bytes)
    os.replace(tmp_path, dest)

    result: Dict[str, Any] = {
        "session_id": sid,
        "source": src,
        "photo": {k: v for k, v in chosen.items() if k != "exists"},
        "orig_filename": orig_path.name,
        "saved_path": str(dest),
        "mime_type": "image/jpeg",
        "width": out_w,
        "height": out_h,
        "orig_width": orig_w,
        "orig_height": orig_h,
        "size_bytes": len(jpeg_bytes),
    }
    if include_image_data:
        result["_mcp_image_content"] = {
            "data": _b64.b64encode(jpeg_bytes).decode("ascii"),
            "mimeType": "image/jpeg",
        }
    return result


# ---------------------------------------------------------------------------
# Tool Registry & Multi-Provider Schemas
# ---------------------------------------------------------------------------
TOOL_FUNCTIONS: Dict[str, Callable[..., Dict[str, Any]]] = {
    "inspect_scan_mesh": inspect_scan_mesh,
    "slice_cross_sections": slice_cross_sections,
    "raycast_surface_profile": raycast_surface_profile,
    "detect_primitive_features": detect_primitive_features,
    "compare_cad_to_scan": compare_cad_to_scan,
    "qa_printability": qa_printability,
    "render_comparison_views": render_comparison_views,
    "heartbeat_mcp_agent": heartbeat_mcp_agent,
    "list_pending_cad_jobs": list_pending_cad_jobs,
    "claim_cad_job": claim_cad_job,
    "report_cad_progress": report_cad_progress,
    "submit_cad_result": submit_cad_result,
    "active_vision_status": active_vision_status,
    "plan_nbv_views": plan_nbv_views,
    "capture_active_closeup": capture_active_closeup,
    "execute_nbv_infill": execute_nbv_infill,
    "overlay_cad_on_closeup": overlay_cad_on_closeup,
    "request_part_flip": request_part_flip,
    "scan_part_frame": scan_part_frame,
    "project_3d_grid": project_3d_grid,
    "triangulate_photo_feature": triangulate_photo_feature,
    "list_scan_photos": list_scan_photos,
    "fetch_scan_photo": fetch_scan_photo,
    "prescan_setup_status": prescan_setup_status,
    "probe_prescan_view": probe_prescan_view,
    "run_prescan_optics_analysis": run_prescan_optics_analysis,
    "request_part_removal_calibration": request_part_removal_calibration,
    "apply_prescan_optics": apply_prescan_optics,
}

MCP_TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "inspect_scan_mesh",
        "description": "Inspect a 3D scan or CAD mesh: watertightness, X/Y/Z millimeter extents, volume, centroid, principal axes, triangle/vertex counts, and scale sanity.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mesh_path": {"type": "string", "description": "Path to .stl, .obj, .ply, or .3mf mesh file."},
            },
            "required": ["mesh_path"],
        },
    },
    {
        "name": "slice_cross_sections",
        "description": "Slice planar 2D cross-sections along X, Y, or Z to measure exact contour bounds, RDP-simplified 2D polygons, wall thickness, non-circular slots, areas, perimeters, and circular bore/boss diameters in mm.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mesh_path": {"type": "string", "description": "Path to mesh file."},
                "axis": {"type": "string", "enum": ["x", "y", "z"], "default": "z"},
                "positions_mm": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Optional explicit slice coordinates along the chosen axis (mm).",
                },
                "num_slices": {"type": "integer", "minimum": 1, "maximum": 25, "default": 5},
                "include_polygons": {"type": "boolean", "default": True},
                "max_polygon_vertices": {"type": "integer", "minimum": 3, "maximum": 128, "default": 24},
            },
            "required": ["mesh_path"],
        },
    },
    {
        "name": "raycast_surface_profile",
        "description": "Cast orthographic rays along X, Y, or Z across a profile line (or single UV point) to sample exact surface heights, step depths, and wall spans in mm.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mesh_path": {"type": "string", "description": "Path to mesh file."},
                "axis": {"type": "string", "enum": ["x", "y", "z"], "default": "z"},
                "u_mm": {"type": "number", "description": "Optional fixed coordinate along first perpendicular axis (mm)."},
                "v_mm": {"type": "number", "description": "Optional fixed coordinate along second perpendicular axis (mm)."},
                "num_samples": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
            },
            "required": ["mesh_path"],
        },
    },
    {
        "name": "detect_primitive_features",
        "description": "Detect dominant planar faces/normals, wall-thickness estimate, circular hole/boss candidates, and X/Y mirror symmetry scores.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mesh_path": {"type": "string", "description": "Path to mesh file."},
            },
            "required": ["mesh_path"],
        },
    },
    {
        "name": "compare_cad_to_scan",
        "description": "Align a rebuilt CAD mesh to the original 3D scan (trimmed SVD ICP) and compute surface deviation statistics (mean, median, P95, P99, max mm, % within 0.25/0.50/1.00 mm) and PASS/WARN/FAIL grade.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scan_path": {"type": "string", "description": "Path to reference scan mesh."},
                "cad_path": {"type": "string", "description": "Path to rebuilt CAD mesh (.stl/.obj)."},
                "align_icp": {"type": "boolean", "default": True},
                "sample_count": {"type": "integer", "minimum": 500, "maximum": 50000, "default": 15000},
                "expected_scale": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 20.0,
                    "default": 1.0,
                    "description": "Uniform output scale factor requested for the CAD part (e.g. 0.5 for 50% size).",
                },
                "edit_zones": {
                    "type": "array",
                    "description": "Optional 3D bounding boxes [{'min_xyz': [x,y,z], 'max_xyz': [x,y,z]}] to measure outside-zone preservation.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "min_xyz": {"type": "array", "items": {"type": "number"}},
                            "max_xyz": {"type": "array", "items": {"type": "number"}},
                        },
                    },
                },
                "confidence_json_path": {
                    "type": "string",
                    "description": "Optional path to scan_confidence.json containing ignore_boxes or untrusted_zones bounding boxes to exclude from graded metrics.",
                },
                "exclude_boxes": {
                    "type": "array",
                    "description": "Optional 3D bounding boxes ([xmin,ymin,zmin,xmax,ymax,zmax] or {'min_xyz':[x,y,z],'max_xyz':[x,y,z]}) to exclude from graded metrics.",
                    "items": {
                        "oneOf": [
                            {"type": "array", "items": {"type": "number"}, "minItems": 6, "maxItems": 6},
                            {
                                "type": "object",
                                "properties": {
                                    "min_xyz": {"type": "array", "items": {"type": "number"}},
                                    "max_xyz": {"type": "array", "items": {"type": "number"}},
                                },
                            },
                        ],
                    },
                },
                "outer_skin_only": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true, filter CAD-to-scan grading to outward-normal-aligned outer skin faces and exclude interior recessed cavity walls.",
                },
            },
            "required": ["scan_path", "cad_path"],
        },
    },
    {
        "name": "qa_printability",
        "description": "Evaluate 3D printability: watertightness, non-manifold edges, bed fit against the selected OrbitScan printer profile (flat & 45 deg diagonal), overhangs >45 deg, wall thickness, and recommended orientation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mesh_path": {"type": "string", "description": "Path to mesh file."},
                "printer_id": {"type": "string", "description": "Optional printer profile ID (defaults to persisted OrbitScan default printer)."},
                "min_wall_mm": {"type": "number", "default": 1.6},
            },
            "required": ["mesh_path"],
        },
    },
    {
        "name": "render_comparison_views",
        "description": "Render a 4-view orthographic + isometric shaded PNG (Top, Front, Right, Isometric) for visual QA and multimodal AI self-critique.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "scan_path": {"type": "string", "description": "Path to scan mesh."},
                "cad_path": {"type": "string", "description": "Optional path to rebuilt CAD mesh overlay."},
                "out_png": {"type": "string", "description": "Optional output PNG path."},
            },
            "required": ["scan_path"],
        },
    },
    {
        "name": "heartbeat_mcp_agent",
        "description": "Register a live heartbeat from an external MCP agent (Claude Code, OpenCode, Cursor, Codex, etc.) so OrbitScan Studio shows Connected status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_name": {"type": "string", "default": "external-mcp-agent"},
                "client_version": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "list_pending_cad_jobs",
        "description": "List OrbitScan Studio Mesh-to-CAD jobs waiting for an external MCP agent to claim and rebuild.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "claim_cad_job",
        "description": "Claim a pending OrbitScan CAD job and mark it running in OrbitScan Studio's live UI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "OrbitScan CAD job ID from list_pending_cad_jobs."},
                "agent_name": {"type": "string", "default": "external-mcp-agent"},
            },
            "required": ["job_id"],
        },
    },
    {
        "name": "report_cad_progress",
        "description": "Stream a live progress message, stage, and fraction (0..0.95) to OrbitScan Studio's CAD job UI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "message": {"type": "string"},
                "stage": {"type": "string", "default": ""},
                "progress": {"type": "number"},
                "agent_name": {"type": "string", "default": "external-mcp-agent"},
            },
            "required": ["job_id", "message"],
        },
    },
    {
        "name": "submit_cad_result",
        "description": "Submit a rebuilt CAD STL (and optional STEP/3MF) for an OrbitScan CAD job; runs ICP deviation + printability QA and promotes passing CAD into the session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "stl_path": {"type": "string", "description": "Path to rebuilt watertight millimeter STL."},
                "summary": {"type": "string", "default": ""},
                "step_path": {"type": "string", "default": ""},
                "threemf_path": {"type": "string", "default": ""},
                "agent_name": {"type": "string", "default": "external-mcp-agent"},
            },
            "required": ["job_id", "stl_path"],
        },
    },
    {
        "name": "active_vision_status",
        "description": "Query Active Vision arming status, shot budget, rig readiness, and calibration availability for a scan session via loopback OrbitScan Studio.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "plan_nbv_views",
        "description": "Plan Next-Best-View (NBV) infill capture poses for under-observed regions of a scanned session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "max_views": {"type": "integer", "minimum": 1, "maximum": 24, "default": 12},
                "min_views_threshold": {"type": "integer", "minimum": 1, "maximum": 20, "default": 2},
                "prefer_closeup_zoom": {"type": "number", "minimum": 0.5, "maximum": 8.0, "default": 1.5},
                "enable_torch_below_deg": {"type": "number", "minimum": 0.0, "maximum": 90.0, "default": 45.0},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "capture_active_closeup",
        "description": "Capture a high-detail targeted close-up photo (with optical zoom and optional torch) from the armed Active Vision rig to inspect tough-to-see shapes, holes, mounts, bosses, cavities, undercuts, and fine CAD features (requires ORBITSCAN_ALLOW_AI_RIG_CONTROL=1 and an armed session).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "turntable_deg": {"type": "number", "description": "Optional explicit turntable angle in degrees."},
                "arm_deg": {
                    "type": "number",
                    "minimum": 15.0,
                    "maximum": 65.0,
                    "description": "Optional explicit elevation arm angle in degrees (15..65).",
                },
                "target_xyz_mm": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 3,
                    "maxItems": 3,
                    "description": "Optional 3D target point [x, y, z] in mm to aim at.",
                },
                "normal_xyz": {
                    "type": "array",
                    "items": {"type": "number"},
                    "minItems": 3,
                    "maxItems": 3,
                    "description": "Optional unit surface normal [nx, ny, nz] at the target feature.",
                },
                "feature_span_mm": {"type": "number", "minimum": 0.1, "description": "Optional feature width/span in mm for framing zoom."},
                "zoom_factor": {
                    "type": "number",
                    "minimum": 0.5,
                    "maximum": 8.0,
                    "description": "Optional zoom factor (0.5..8.0; omit to use server-computed framing zoom).",
                },
                "torch": {
                    "type": "boolean",
                    "description": "Optional camera torch override (omit to use server torch_recommended).",
                },
                "led_mask": {"type": "integer", "enum": [0, 1, 2, 4, 8], "default": 0},
                "focus_mode": {"type": "string", "default": "auto"},
                "focus_position": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "ev_bias": {"type": "number", "minimum": -2.0, "maximum": 2.0, "default": 0.0},
                "purpose": {"type": "string", "default": "cad_inspect"},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "execute_nbv_infill",
        "description": "Execute a Next-Best-View (NBV) infill capture sequence on the armed Active Vision rig.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "max_views": {"type": "integer", "minimum": 1, "maximum": 24, "default": 12},
                "views": {
                    "type": "array",
                    "items": {"type": "object"},
                    "maxItems": 24,
                    "description": "Optional explicit list of planned NBV view pose dicts.",
                },
                "settle_ms": {"type": "integer", "minimum": 0, "maximum": 3000, "default": 400},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "overlay_cad_on_closeup",
        "description": "Project a CAD mesh wireframe onto an Active Vision close-up photo to visually verify feature alignment.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cad_mesh_path": {"type": "string", "description": "Path to rebuilt CAD mesh (.stl/.obj)."},
                "photo_path": {"type": "string", "description": "Path to captured close-up photo (.jpg/.png)."},
                "out_png_path": {"type": "string", "description": "Output path for wireframe overlay PNG."},
                "turntable_deg": {"type": "number", "description": "Optional turntable angle in degrees."},
                "arm_deg": {
                    "type": "number",
                    "minimum": 15.0,
                    "maximum": 65.0,
                    "description": "Optional elevation arm angle in degrees (15..65).",
                },
                "zoom_factor": {"type": "number", "minimum": 0.5, "maximum": 8.0, "default": 1.0},
                "rig_calibration_path": {"type": "string", "description": "Optional path to rig calibration JSON."},
                "canonical_transform_path": {"type": "string", "description": "Optional path to 4x4 canonical-to-mat transform JSON."},
            },
            "required": ["cad_mesh_path", "photo_path", "out_png_path"],
        },
    },
    {
        "name": "request_part_flip",
        "description": (
            "Directly request that the user physically flip the part over on the platter, sending an immediate "
            "notification (macOS alert, phone push, and Studio banner). Prefer calling this over guessing any "
            "occluded underside, hollow interior, wall thickness, internal rib/boss/clip, recessed mount, or "
            "false-floor scan artifact. Check active_vision_status for part_flip_request.status == 'flipped' afterward."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "reason": {"type": "string", "description": "Why the part needs to be flipped (max 500 chars)."},
                "target_orientation": {
                    "type": "string",
                    "default": "Flip the part upside down (180°) so the occluded underside faces upward",
                    "description": "How the user should reorient the part on the platter.",
                },
                "missing_features": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 12,
                    "description": "Specific occluded features or faces that need to be seen.",
                },
                "next_action": {
                    "type": "string",
                    "enum": ["closeup_photos", "pass2_scan", "either"],
                    "default": "either",
                    "description": "What you intend to do once the user flips the part.",
                },
            },
            "required": ["session_id", "reason"],
        },
    },
    {
        "name": "scan_part_frame",
        "description": "Recover canonical CAD part frame (+Z upright, X=0 bilateral symmetry plane) with optional scan_confidence.json masking.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mesh_path": {"type": "string", "description": "Path to scan mesh (.stl/.obj/.ply/.3mf)."},
                "out_path": {"type": "string", "description": "Optional output path for the leveled/oriented mesh."},
                "confidence_json_path": {"type": "string", "description": "Optional path to scan_confidence.json with untrusted ignore boxes."},
                "upper_z_fraction": {"type": "number", "minimum": 0.05, "maximum": 1.0, "default": 0.65},
                "samples": {"type": "integer", "minimum": 500, "maximum": 200000, "default": 25000},
            },
            "required": ["mesh_path"],
        },
    },
    {
        "name": "project_3d_grid",
        "description": "Render a labeled millimeter coordinate grid and optional named 3D probe points onto calibrated session photos.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mesh_path": {"type": "string", "description": "Path to mesh (.stl/.obj/.ply/.3mf) for grid bounds."},
                "out_png": {"type": "string", "description": "Output PNG path for the grid overlay sheet."},
                "session_dir": {"type": "string", "description": "Optional OrbitScan session directory with session.json."},
                "photo_entries": {"type": "array", "items": {"type": "object"}, "description": "Optional explicit calibrated photo view dicts."},
                "canonical_transform_4x4": {"description": "Optional 4x4 matrix or transform dict (canonical_transform_4x4 / scan_raw_to_canonical_4x4 / canonical_to_scan_raw_4x4)."},
                "grid_step_mm": {"type": "number", "minimum": 0.5, "default": 10.0},
                "plane": {"type": "string", "enum": ["xy", "xz", "yz"], "default": "xy"},
                "plane_offset_mm": {"type": "number", "default": 0.0},
                "points_3d": {"type": "array", "items": {"type": "object"}, "description": "Optional named 3D probe points [{'label': str, 'xyz_mm': [x,y,z]}]."},
                "max_views": {"type": "integer", "minimum": 1, "maximum": 12, "default": 4},
            },
            "required": ["mesh_path", "out_png"],
        },
    },
    {
        "name": "triangulate_photo_feature",
        "description": "Triangulate a 3D feature point from >= 2 calibrated photo observations using DLT + nonlinear least-squares refinement.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observations": {
                    "type": "array",
                    "minItems": 2,
                    "items": {"type": "object"},
                    "description": "Calibrated observations with K, R/t (or T_world_to_cam), uv_px, and optional dist_coeffs.",
                },
                "canonical_transform_4x4": {"description": "Optional 4x4 matrix or transform dict to map triangulated point into canonical CAD frame."},
            },
            "required": ["observations"],
        },
    },
    {
        "name": "list_scan_photos",
        "description": "List all captured scan frames (with 1-based photo_number, pose, pass, verdict), uploaded reference photos, and Active Vision close-ups for a session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan session ID."},
                "source": {"type": "string", "enum": ["all", "scan_frames", "reference_photos", "active_closeups"], "default": "all"},
                "scan_pass": {"type": "integer", "enum": [1, 2], "description": "Optional filter by scan pass (1 or 2)."},
                "min_elevation_deg": {"type": "number"},
                "max_elevation_deg": {"type": "number"},
                "target_azimuth_deg": {"type": "number"},
                "azimuth_tolerance_deg": {"type": "number", "default": 30.0},
                "verdict": {"type": "string", "enum": ["pass", "warn", "reject"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "fetch_scan_photo",
        "description": "Fetch any scan frame, reference photo, or Active Vision close-up by 1-based photo_number (1=first, -1=last), frame_index, frame_id, filename, or nearest azimuth/elevation; writes an upright EXIF-stripped JPEG inside the session folder and returns it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan session ID."},
                "source": {"type": "string", "enum": ["scan_frames", "reference_photos", "active_closeups"], "default": "scan_frames"},
                "photo_number": {"type": "integer", "description": "1-based photo index (1 = first photo, -1 = last photo)."},
                "frame_index": {"type": "integer", "description": "0-based frame index alias."},
                "frame_id": {"type": "string", "description": "Exact frame/photo ID from list_scan_photos."},
                "filename": {"type": "string", "description": "Exact photo filename (basename only)."},
                "target_azimuth_deg": {"type": "number", "description": "Pick nearest scan frame to this azimuth angle (deg)."},
                "target_elevation_deg": {"type": "number", "description": "Pick nearest scan frame to this elevation angle (deg)."},
                "scan_pass": {"type": "integer", "enum": [1, 2]},
                "max_dim": {"type": "integer", "minimum": 256, "maximum": 3200, "default": 1600},
                "out_path": {"type": "string", "description": "Optional output JPEG path strictly inside the session folder."},
                "include_image_data": {"type": "boolean", "default": True},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "prescan_setup_status",
        "description": "Query AI-Assisted Pre-Scan Setup status, phone camera capabilities, captured probes, calibration lock, and active setup plan for a scan session via loopback OrbitScan Studio.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "probe_prescan_view",
        "description": (
            "Capture a pre-scan probe view at a chosen turntable/arm pose and optics setting to inspect framing, "
            "sharpness, exposure/glare, and ArUco visibility. Supports fine continuous zoom control at 0.01 "
            "precision across 0.50..8.00 (e.g. 1.35, 1.75, 2.40 — NOT restricted to coarse 0.5/1/2/4 stops)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "turntable_deg": {"type": "number", "minimum": -720.0, "maximum": 720.0, "description": "Optional turntable angle in degrees."},
                "arm_deg": {"type": "number", "minimum": 15.0, "maximum": 65.0, "description": "Optional elevation arm angle in degrees (15..65)."},
                "zoom_factor": {
                    "type": "number",
                    "minimum": 0.5,
                    "maximum": 8.0,
                    "description": "Fine continuous optical/digital zoom factor in [0.50, 8.00] at 0.01 precision (e.g. 1.35, 1.75, 2.40 — never snapped to 0.5/1/2/4 stops).",
                },
                "focus_mode": {"type": "string", "description": "Optional focus mode (e.g. 'auto' or 'manual')."},
                "focus_position": {"type": "number", "minimum": 0.0, "maximum": 1.0, "description": "Optional normalized lens focus position (0.0..1.0)."},
                "torch": {"type": "boolean", "description": "Optional camera torch on/off override."},
                "ev_bias": {"type": "number", "minimum": -2.0, "maximum": 2.0, "description": "Optional exposure bias in EV (-2.0..2.0)."},
                "keep_optics": {"type": "boolean", "description": "If true, retain probe optics on the camera instead of resetting after the shot."},
                "include_cv_metrics": {"type": "boolean", "default": True, "description": "Optional deterministic CV metrics alongside the probe image (default true)."},
                "include_image_data": {"type": "boolean", "default": True, "description": "Attach resized probe JPEG as an MCP image content block for direct visual inspection (default true)."},
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "run_prescan_optics_analysis",
        "description": "OPTIONAL deterministic CV/optics helper tool the AI agent may call whenever it wants quantitative OpenCV bounding-box, margin, sharpness, glare, zoom, focus, torch, and calibration metrics to complement its visual inspection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "probe_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 64,
                    "description": "Optional subset of probe IDs to analyze (omit to analyze all session probes).",
                },
                "camera_capabilities": {
                    "type": "object",
                    "description": "Optional normalized phone camera capabilities dict (available_zooms, min_zoom, max_zoom, supports_manual_focus, supports_torch, focal_lengths_mm).",
                },
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "request_part_removal_calibration",
        "description": "Ask the user to temporarily remove the part from the platter so OrbitScan can lock an empty-platter metric calibration before a zoomed-in scan (user-overridable when allow_override=true). Optionally pass planned_optics to lock the agent's chosen settings for after calibration or override.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "reason": {"type": "string", "description": "Why empty-platter calibration is recommended (max 500 chars)."},
                "allow_override": {
                    "type": "boolean",
                    "default": True,
                    "description": "Allow the user to skip/override calibration and proceed anyway.",
                },
                "planned_optics": {
                    "type": "object",
                    "description": "Optional finalized optics plan (zoom_factor, focus_mode, focus_position, focus_bracket_count, focus_bracket_positions, torch, auto_torch, ev_bias, capture_profile, notes) to persist for post-calibration or override launch.",
                },
            },
            "required": ["session_id", "reason"],
        },
    },
    {
        "name": "apply_prescan_optics",
        "description": (
            "Apply the finalized pre-scan optics plan (zoom, focus mode/position/bracketing, torch, EV bias, "
            "capture profile) to the scan session and optionally start a queued Auto-Scan. Supports fine "
            "continuous zoom control at 0.01 precision across 0.50..8.00 (e.g. 1.35, 1.75, 2.40 — NOT restricted "
            "to coarse 0.5/1/2/4 stops)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "OrbitScan scan session ID."},
                "zoom_factor": {
                    "type": "number",
                    "minimum": 0.5,
                    "maximum": 8.0,
                    "description": "Fine continuous zoom factor in [0.50, 8.00] at 0.01 precision (e.g. 1.35, 1.75, 2.40 — never snapped to 0.5/1/2/4 stops).",
                },
                "focus_mode": {"type": "string", "default": "auto", "description": "Focus mode ('auto' or 'manual')."},
                "focus_position": {"type": "number", "minimum": 0.0, "maximum": 1.0, "description": "Optional manual lens focus position (0.0..1.0)."},
                "focus_bracket_count": {"type": "integer", "minimum": 1, "maximum": 5, "default": 1, "description": "Number of focus bracket planes (1..5)."},
                "focus_bracket_positions": {
                    "type": "array",
                    "items": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "maxItems": 5,
                    "description": "Optional normalized focus bracket positions in [0.0, 1.0].",
                },
                "torch": {"type": "boolean", "default": False, "description": "Enable continuous camera torch fill."},
                "auto_torch": {"type": "boolean", "default": False, "description": "Enable elevation-gated automatic torch."},
                "ev_bias": {"type": "number", "minimum": -2.0, "maximum": 2.0, "default": 0.0, "description": "Exposure bias in EV (-2.0..2.0)."},
                "capture_profile": {"type": "string", "description": "Optional capture profile ('standard_rear_1x' or 'close_2x_telephoto')."},
                "calibration_overridden": {"type": "boolean", "default": False, "description": "True if user explicitly overrode empty-platter calibration."},
                "notes": {"type": "string", "default": "", "description": "Optional human-readable setup summary notes (max 500 chars)."},
                "start_queued_scan": {"type": "boolean", "default": False, "description": "If true, immediately start the queued Auto-Scan after applying optics."},
            },
            "required": ["session_id", "zoom_factor"],
        },
    },
]


def export_tool_schemas(fmt: str = "mcp") -> List[Dict[str, Any]]:
    """Export tool definitions in MCP, OpenAI, Anthropic, or Gemini schema formats."""
    f = str(fmt or "mcp").strip().lower()
    if f == "mcp":
        return list(MCP_TOOLS_SPEC)
    if f == "openai":
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["inputSchema"],
                },
            }
            for t in MCP_TOOLS_SPEC
        ]
    if f == "anthropic":
        return [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["inputSchema"],
            }
            for t in MCP_TOOLS_SPEC
        ]
    if f == "gemini":
        return [
            {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["inputSchema"],
            }
            for t in MCP_TOOLS_SPEC
        ]
    raise ValueError(f"Unsupported tool schema format: {fmt}")


_MCP_TRACE_SECRET_KEY_RE = re.compile(r"(?:key|token|secret|password|passwd|code|auth|header|cred)", re.I)
_MCP_TRACE_HOME_RE = re.compile(r"/(?:Users|home)/[^/\s\"']+/")
_MCP_TRACE_SCAN_PATH_RE = re.compile(r"/scans/([A-Za-z0-9][A-Za-z0-9._-]{0,127})(?:/|$)")
_MCP_TRACE_MAX_DETAIL_CHARS = 800
_MCP_TRACE_IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp")


def _mcp_trace_redact_text(text: str, *, sdir: Optional[Path] = None, max_len: int = 240) -> str:
    clean = str(text or "").replace("\x00", "").strip()
    if sdir is not None:
        for prefix in (str(sdir), str(sdir.resolve())):
            if prefix and prefix in clean:
                clean = clean.replace(prefix.rstrip("/") + "/", "")
    clean = _MCP_TRACE_HOME_RE.sub("~/", clean)
    if len(clean) > max_len:
        clean = clean[: max_len - 1] + "…"
    return clean


def _mcp_trace_sanitize_obj(obj: Any, *, sdir: Optional[Path] = None, depth: int = 0) -> Any:
    if depth > 3:
        return "…"
    if obj is None or isinstance(obj, (bool, int)):
        return obj
    if isinstance(obj, float):
        return round(obj, 4) if math.isfinite(obj) else str(obj)
    if isinstance(obj, str):
        return _mcp_trace_redact_text(obj, sdir=sdir, max_len=160)
    if isinstance(obj, (list, tuple)):
        return [_mcp_trace_sanitize_obj(x, sdir=sdir, depth=depth + 1) for x in obj[:8]]
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            sk = str(k)
            if sk == "_mcp_image_content" or _MCP_TRACE_SECRET_KEY_RE.search(sk):
                continue
            if len(out) >= 12:
                break
            out[sk] = _mcp_trace_sanitize_obj(v, sdir=sdir, depth=depth + 1)
        return out
    return _mcp_trace_redact_text(str(obj), sdir=sdir, max_len=120)


def _mcp_trace_compact_json(obj: Any) -> Any:
    try:
        raw = json.dumps(obj, default=str)
        if len(raw) <= _MCP_TRACE_MAX_DETAIL_CHARS:
            return obj
        return {"preview": raw[: _MCP_TRACE_MAX_DETAIL_CHARS - 1] + "…"}
    except Exception:
        return {"preview": str(obj)[:200]}


def _mcp_trace_resolve_session(args: Dict[str, Any]) -> Tuple[Optional[str], Optional[Path]]:
    raw_sid = args.get("session_id") or args.get("scan_id")
    scans_dir = _mcp_scans_dir()
    if isinstance(raw_sid, str) and raw_sid.strip():
        try:
            sid = _validate_active_vision_session_id(raw_sid)
            sdir = scans_dir / sid
            if not scans_dir.is_symlink() and not sdir.is_symlink() and sdir.is_dir():
                return sid, sdir
        except Exception:
            pass
    for val in args.values():
        if not isinstance(val, str):
            continue
        m = _MCP_TRACE_SCAN_PATH_RE.search(val.replace("\\", "/"))
        if m:
            try:
                sid = _validate_active_vision_session_id(m.group(1))
                sdir = scans_dir / sid
                if not scans_dir.is_symlink() and not sdir.is_symlink() and sdir.is_dir():
                    return sid, sdir
            except Exception:
                continue
    return None, None


def _mcp_trace_summarize_args(tool_name: str, args: Dict[str, Any], sdir: Optional[Path]) -> str:
    parts: List[str] = []
    if tool_name == "fetch_scan_photo":
        if args.get("photo_number") is not None:
            parts.append(f"photo #{args['photo_number']}")
        elif args.get("filename"):
            parts.append(Path(str(args["filename"])).name)
        elif args.get("target_azimuth_deg") is not None or args.get("target_elevation_deg") is not None:
            az = args.get("target_azimuth_deg")
            el = args.get("target_elevation_deg")
            parts.append(f"az {az}° el {el}°")
        if args.get("source") and args.get("source") != "scan_frames":
            parts.append(str(args["source"]))
    elif tool_name == "capture_active_closeup":
        if args.get("arm_deg") is not None:
            parts.append(f"arm {args['arm_deg']}°")
        if args.get("turntable_deg") is not None:
            parts.append(f"pan {args['turntable_deg']}°")
        if args.get("target_xyz_mm") is not None:
            parts.append(f"target {args['target_xyz_mm']}")
        if args.get("zoom_factor") is not None:
            parts.append(f"{args['zoom_factor']}×")
        if args.get("torch"):
            parts.append("torch")
    elif tool_name == "request_part_flip":
        if args.get("reason"):
            parts.append(_mcp_trace_redact_text(str(args["reason"]), sdir=sdir, max_len=70))
    elif tool_name in ("probe_prescan_view", "apply_prescan_optics"):
        if args.get("arm_deg") is not None:
            parts.append(f"arm {args['arm_deg']}°")
        if args.get("turntable_deg") is not None:
            parts.append(f"pan {args['turntable_deg']}°")
        if args.get("zoom_factor") is not None:
            parts.append(f"{args['zoom_factor']}×")
        if args.get("focus_mode"):
            parts.append(f"focus={args['focus_mode']}")
        if args.get("torch"):
            parts.append("torch")
    elif tool_name == "request_part_removal_calibration":
        if args.get("reason"):
            parts.append(_mcp_trace_redact_text(str(args["reason"]), sdir=sdir, max_len=70))
    else:
        for k in ("mesh_path", "cad_mesh_path", "axis", "source", "scan_pass", "verdict", "max_views", "job_id"):
            if args.get(k) is not None and args.get(k) != "":
                val = args[k]
                if k.endswith("_path"):
                    val = Path(str(val)).name
                parts.append(f"{k.replace('_path', '')}={_mcp_trace_redact_text(str(val), sdir=sdir, max_len=40)}")
            if len(parts) >= 4:
                break
    if not parts:
        for k, v in args.items():
            if k in ("session_id", "scan_id") or _MCP_TRACE_SECRET_KEY_RE.search(str(k)):
                continue
            parts.append(f"{k}={_mcp_trace_redact_text(str(v), sdir=sdir, max_len=32)}")
            if len(parts) >= 3:
                break
    return " · ".join(parts)


def _mcp_trace_summarize_result(tool_name: str, result: Any, *, ok: bool, error: Optional[str], sdir: Optional[Path]) -> str:
    if not ok:
        return f"Error: {_mcp_trace_redact_text(str(error or 'failed'), sdir=sdir, max_len=140)}"
    if not isinstance(result, dict):
        return _mcp_trace_redact_text(str(result), sdir=sdir, max_len=140)
    if tool_name == "inspect_scan_mesh":
        wt = "Watertight" if result.get("watertight") else "Open mesh"
        ext = result.get("extents_mm") or {}
        if isinstance(ext, dict) and all(isinstance(ext.get(ax), (int, float)) for ax in ("x", "y", "z")):
            return f"{wt} · {ext['x']:.1f}×{ext['y']:.1f}×{ext['z']:.1f} mm"
        return wt
    if tool_name == "compare_cad_to_scan":
        bits = []
        if isinstance(result.get("p95_mm"), (int, float)):
            bits.append(f"P95 {float(result['p95_mm']):.2f} mm")
        if result.get("grade"):
            bits.append(str(result["grade"]))
        return " · ".join(bits) or "Comparison complete"
    if tool_name == "qa_printability":
        bits = ["Printable" if result.get("printable") else "QA issues"]
        if result.get("watertight") is True:
            bits.append("watertight")
        elif result.get("watertight") is False:
            bits.append("open")
        return " · ".join(bits)
    if tool_name == "list_scan_photos":
        cnt = result.get("returned_count", result.get("total_matched"))
        return f"{cnt} photo{'s' if cnt != 1 else ''} matched"
    if tool_name == "fetch_scan_photo":
        fname = result.get("orig_filename") or Path(str(result.get("saved_path") or "")).name
        return f"Fetched {fname}" if fname else "Fetched photo"
    if tool_name == "capture_active_closeup":
        zf = (result.get("optics") or {}).get("zoom_factor") if isinstance(result.get("optics"), dict) else None
        return f"Captured {zf}× closeup" if zf else "Captured closeup"
    if tool_name == "request_part_flip":
        return "Flip requested · user notified"
    if tool_name == "probe_prescan_view":
        probe_obj = result.get("probe") if isinstance(result.get("probe"), dict) else {}
        optics_obj = probe_obj.get("optics") if isinstance(probe_obj.get("optics"), dict) else {}
        zf = result.get("zoom_factor") if result.get("zoom_factor") is not None else optics_obj.get("zoom_factor")
        return f"Probed {zf}× view" if zf is not None else "Probed view"
    if tool_name == "apply_prescan_optics":
        zf = result.get("zoom_factor")
        return f"Applied {zf}× optics" if zf is not None else "Applied pre-scan optics"
    if tool_name == "request_part_removal_calibration":
        return "Calibration requested"
    if result.get("ok") is True and result.get("message"):
        return _mcp_trace_redact_text(str(result["message"]), sdir=sdir, max_len=140)
    if result.get("grade"):
        return f"Grade {result['grade']}"
    if result.get("ok") is True:
        return "Completed"
    return "Done"


def _mcp_trace_extract_thumbnail_rel(result: Any, sdir: Optional[Path]) -> Optional[str]:
    if not isinstance(result, dict) or sdir is None:
        return None
    try:
        resolved_sdir = sdir.resolve()
    except OSError:
        return None
    candidates: List[Any] = [
        result.get(key)
        for key in ("jpg_saved_path", "saved_path", "out_png_path", "out_png", "comparison_png", "sheet_path")
    ]
    probe_obj = result.get("probe")
    if isinstance(probe_obj, dict):
        candidates.extend([
            probe_obj.get("preview_path"),
            probe_obj.get("jpg_saved_path"),
            probe_obj.get("saved_path"),
        ])
    for raw in candidates:
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = Path(raw.strip())
        if not p.is_absolute():
            p = sdir / p
        if p.suffix.lower() not in _MCP_TRACE_IMG_EXTS or p.is_symlink():
            continue
        try:
            rp = p.resolve()
            if rp.is_file() and rp.is_relative_to(resolved_sdir):
                return rp.relative_to(resolved_sdir).as_posix()
        except (OSError, ValueError):
            continue
    return None


def _record_mcp_trace_event(
    tool_name: str,
    args: Dict[str, Any],
    result: Any,
    *,
    ok: bool,
    duration_ms: int,
    error: Optional[str] = None,
) -> None:
    try:
        import time as _t
        import uuid as _u

        _, sdir = _mcp_trace_resolve_session(args)
        if sdir is None:
            return
        cad_job_dir = sdir / "cad_job"
        if sdir.is_symlink() or cad_job_dir.is_symlink():
            return
        cad_job_dir.mkdir(parents=True, exist_ok=True)
        trace_path = cad_job_dir / "_mcp_trace.jsonl"
        if trace_path.is_symlink():
            return
        entry = {
            "id": f"mcp_{int(_t.time() * 1000)}_{_u.uuid4().hex[:6]}",
            "ts": round(_t.time(), 3),
            "server": "OrbitScan MCP",
            "tool": str(tool_name),
            "args_summary": _mcp_trace_summarize_args(tool_name, args, sdir),
            "result_summary": _mcp_trace_summarize_result(tool_name, result, ok=ok, error=error, sdir=sdir),
            "args_detail": _mcp_trace_compact_json(_mcp_trace_sanitize_obj(args, sdir=sdir)),
            "result_detail": _mcp_trace_compact_json(
                {"error": _mcp_trace_redact_text(str(error or "failed"), sdir=sdir, max_len=300)}
                if not ok
                else _mcp_trace_sanitize_obj(result, sdir=sdir)
            ),
            "ok": bool(ok),
            "duration_ms": int(max(0, duration_ms)),
            "thumbnail_rel": _mcp_trace_extract_thumbnail_rel(result, sdir) if ok else None,
        }
        with trace_path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def dispatch_tool(name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    import time as _t

    clean_name = str(name or "").strip()
    fn = TOOL_FUNCTIONS.get(clean_name)
    if fn is None:
        raise ValueError(f"Unknown tool: {name}")
    kwargs = dict(arguments or {})
    t0 = _t.monotonic()
    try:
        res = fn(**kwargs)
    except Exception as exc:
        _record_mcp_trace_event(
            clean_name,
            kwargs,
            None,
            ok=False,
            duration_ms=int((_t.monotonic() - t0) * 1000),
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    _record_mcp_trace_event(
        clean_name,
        kwargs,
        res,
        ok=True,
        duration_ms=int((_t.monotonic() - t0) * 1000),
    )
    return res


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 MCP stdio server
# ---------------------------------------------------------------------------
def _handle_jsonrpc_message(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    req_id = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    # Notifications have no id (or use notifications/*) -> no response
    if req_id is None or method.startswith("notifications/"):
        return None

    try:
        if method == "initialize":
            client_info = params.get("clientInfo") if isinstance(params.get("clientInfo"), dict) else {}
            try:
                _record_mcp_heartbeat(
                    str(client_info.get("name") or "external-mcp-agent"),
                    client_version=str(client_info.get("version") or ""),
                    method="initialize",
                )
            except Exception:
                pass
            result: Any = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": MCP_TOOLS_SPEC}
        elif method == "tools/call":
            t_name = str(params.get("name") or "")
            t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                out = dispatch_tool(t_name, t_args)
                img_block = out.pop("_mcp_image_content", None) if isinstance(out, dict) else None
                content_blocks: List[Dict[str, Any]] = [
                    {"type": "text", "text": json.dumps(out, indent=2)}
                ]
                if isinstance(img_block, dict) and img_block.get("data"):
                    content_blocks.append({
                        "type": "image",
                        "data": str(img_block["data"]),
                        "mimeType": str(img_block.get("mimeType") or "image/jpeg"),
                    })
                result = {
                    "content": content_blocks,
                    "structuredContent": out,
                    "isError": False,
                }
            except Exception as exc:
                result = {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                    "isError": True,
                }
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    except Exception as exc:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32603, "message": str(exc)},
        }


def _write_stdio_response(stdout: Any, resp: Dict[str, Any], use_cl: bool) -> None:
    encoded = json.dumps(resp).encode("utf-8")
    if use_cl:
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stdout.write(header + encoded)
    else:
        stdout.write(encoded + b"\n")
    stdout.flush()


def run_mcp_stdio_server() -> None:
    """Run JSON-RPC 2.0 MCP server over stdin/stdout (supports newline JSON and Content-Length framing)."""
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        line = stdin.readline()
        if not line:
            break
        stripped = line.strip()
        if not stripped:
            continue

        use_cl = False
        if stripped.lower().startswith(b"content-length:"):
            use_cl = True
            try:
                length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                length = -1
            while True:
                hdr = stdin.readline()
                if not hdr or hdr.strip() == b"":
                    break
            if length < 0 or length > MAX_MESH_BYTES:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Invalid Content-Length header"},
                }
                _write_stdio_response(stdout, err_resp, use_cl=True)
                continue
            body_bytes = stdin.read(length)
            raw_text = body_bytes.decode("utf-8", errors="replace")
        else:
            raw_text = stripped.decode("utf-8", errors="replace")

        try:
            msg = json.loads(raw_text)
        except json.JSONDecodeError:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            _write_stdio_response(stdout, err_resp, use_cl=use_cl)
            continue

        if not isinstance(msg, dict):
            continue
        resp = _handle_jsonrpc_message(msg)
        if resp is not None:
            _write_stdio_response(stdout, resp, use_cl=use_cl)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="orbitscan-mcp",
        description="Universal OrbitScan Mesh Analysis MCP Server (stdio) & CLI.",
    )
    parser.add_argument("--cli", metavar="TOOL", help="Run a single mesh tool directly instead of stdio MCP.")
    parser.add_argument("--args", default="{}", help="JSON object of arguments for --cli.")
    parser.add_argument(
        "--export-schemas",
        choices=["mcp", "openai", "anthropic", "gemini"],
        help="Print JSON tool schemas in the chosen provider format and exit.",
    )
    ns = parser.parse_args(argv)

    if ns.export_schemas:
        print(json.dumps(export_tool_schemas(ns.export_schemas), indent=2))
        return 0

    if ns.cli:
        try:
            args_dict = json.loads(ns.args)
            if not isinstance(args_dict, dict):
                raise ValueError("--args must be a JSON object")
            res = dispatch_tool(ns.cli, args_dict)
            if isinstance(res, dict):
                res.pop("_mcp_image_content", None)
            print(json.dumps(res, indent=2))
            return 0
        except Exception as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 1

    run_mcp_stdio_server()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
