# SPDX-License-Identifier: AGPL-3.0-or-later
"""Real-scan verification & ground-truth CAD shape QA gate for OrbitScan Studio.

Complements synthetic Blender benchmarks with checks that catch real-world failure modes:
1. Smooth-part frame retention audit on a saved `session.json` (read-only; never mutates `scans/`).
2. Scale-normalized (uncalibrated) or rigid SE(3) (calibrated) comparison against a CAD
   ground-truth mesh (`.stl`/`.obj`/`.ply`/`.3mf`), plus optional 4-view `raycast` contact sheets.
"""

from __future__ import annotations

import itertools
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import trimesh
from scipy.spatial import cKDTree

from backend.server import _is_smooth_part_false_reject
from backend.vision_pipeline import filter_handheld_frame_outliers
from tools.hypermesh_benchmark.evaluator import (
    _exact_closest_to_mesh,
    compute_surface_fidelity_metrics,
)

_MAX_SESSION_JSON_BYTES = 32 * 1024 * 1024
_MAX_MESH_FILE_BYTES = 256 * 1024 * 1024
_DEFAULT_SAMPLE_COUNT = 25_000
_HYPOTHESIS_SAMPLE_COUNT = 2_000
_MAX_ICP_POINTS = 5_000
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _validate_regular_input_file(path: Path, *, max_bytes: int, label: str) -> Path:
    """Reject symlinks, directories, missing files, and oversized inputs."""
    p = Path(path)
    if p.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {p}")
    for parent in p.parents:
        if parent.is_symlink():
            # Allow macOS /var -> /private/var or /tmp -> /private/tmp top-level OS symlinks only.
            if str(parent) not in ("/var", "/tmp", "/etc"):
                raise ValueError(f"Refusing path under symlinked directory for {label}: {parent}")
    if not p.exists() or not p.is_file():
        raise ValueError(f"Missing or non-regular file for {label}: {p}")
    size = p.stat().st_size
    if size <= 0 or size > max_bytes:
        raise ValueError(f"Invalid size ({size} bytes; cap {max_bytes}) for {label}: {p}")
    return p


def _load_mesh_or_cad_body(
    path: Path,
    *,
    body_index: Optional[int] = None,
    label: str = "mesh",
) -> Tuple[trimesh.Trimesh, Optional[str]]:
    """Load a single mesh from `.stl`/`.obj`/`.ply`/`.3mf` safely."""
    safe_path = _validate_regular_input_file(path, max_bytes=_MAX_MESH_FILE_BYTES, label=label)
    loaded = trimesh.load(str(safe_path), force=None)
    if isinstance(loaded, trimesh.Trimesh):
        if len(loaded.faces) == 0 or len(loaded.vertices) == 0:
            raise ValueError(f"Empty mesh for {label}: {safe_path}")
        return loaded, safe_path.name

    if isinstance(loaded, trimesh.Scene):
        geoms: List[Tuple[str, trimesh.Trimesh]] = [
            (str(name), g)
            for name, g in loaded.geometry.items()
            if isinstance(g, trimesh.Trimesh) and len(g.faces) > 0 and len(g.vertices) > 0
        ]
        if not geoms:
            raise ValueError(f"No triangle geometries found in scene for {label}: {safe_path}")
        if body_index is not None:
            idx = int(body_index)
            if idx < 0 or idx >= len(geoms):
                raise ValueError(
                    f"gt_body_index {idx} out of range for {label} ({len(geoms)} bodies available)"
                )
            name, geom = geoms[idx]
            return geom.copy(), name
        # Default multi-body selector: body with largest minimum bounding extent (solid bucket/body over flat bezel/lid).
        name, geom = max(geoms, key=lambda item: float(np.min(item[1].extents)))
        return geom.copy(), name

    raise ValueError(f"Unsupported geometry type ({type(loaded).__name__}) for {label}: {safe_path}")


def audit_real_scan_session_retention(
    session_json_path: Path,
    *,
    min_retention_frac: float = 0.85,
) -> Dict[str, Any]:
    """Audit real-scan smooth-part frame rescue + outlier filtering on a saved `session.json`.

    Read-only: never modifies `session.json` or any sibling files.
    """
    if not (0.0 < float(min_retention_frac) <= 1.0):
        raise ValueError("min_retention_frac must be in (0, 1]")

    safe_path = _validate_regular_input_file(
        session_json_path,
        max_bytes=_MAX_SESSION_JSON_BYTES,
        label="session.json",
    )
    data = json.loads(safe_path.read_text(encoding="utf-8"))
    frames = data.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError(f"session.json contains no frames list: {safe_path}")

    frames_with_mat = sum(
        1
        for f in frames
        if isinstance(f, dict) and (f.get("analysis") or {}).get("pose", {}).get("detected_markers", 0) >= 2
    )
    handheld_mode = frames_with_mat < 3

    selected = [f for f in frames if isinstance(f, dict) and (f.get("analysis") or {}).get("verdict") != "reject"]
    rejected_total = sum(
        1 for f in frames if isinstance(f, dict) and (f.get("analysis") or {}).get("verdict") == "reject"
    )
    selected_ids = {str(f.get("id")) for f in selected if f.get("id") is not None}
    rescued_ids: set[str] = set()
    rescued_count = 0

    for f in frames:
        if not isinstance(f, dict):
            continue
        an = f.get("analysis") or {}
        if an.get("verdict") != "reject":
            continue
        q = an.get("quality") or {}
        has_edge = "sharpness_edge_p95" in q and q.get("sharpness_edge_p95") is not None
        if not has_edge and rejected_total < 0.25 * len(frames):
            continue
        if _is_smooth_part_false_reject(f):
            fid = str(f.get("id")) if f.get("id") is not None else ""
            if fid and fid in selected_ids:
                continue
            selected.append(f)
            if fid:
                selected_ids.add(fid)
                rescued_ids.add(fid)
            rescued_count += 1

    outlier_dropped = 0
    if handheld_mode and len(selected) > 12:
        selected, dropped_outliers = filter_handheld_frame_outliers(
            selected,
            min_keep=12,
            rescued_ids=rescued_ids,
        )
        outlier_dropped = len(dropped_outliers)

    total = len(frames)
    kept_count = len(selected)
    retention_frac = kept_count / float(max(1, total))
    passed = retention_frac >= float(min_retention_frac)
    failures: List[str] = []
    if not passed:
        failures.append(
            f"frame_retention {retention_frac:.3f} ({kept_count}/{total}) < min_retention_frac {min_retention_frac:.3f}"
        )

    return {
        "passed": passed,
        "total_frames": total,
        "initial_rejected": rejected_total,
        "rescued_smooth_frames": rescued_count,
        "outlier_dropped": outlier_dropped,
        "kept_frames": kept_count,
        "retention_frac": round(retention_frac, 4),
        "min_retention_frac": float(min_retention_frac),
        "handheld_mode": handheld_mode,
        "failures": failures,
    }


def _sorted_aspect_ratio(mesh: trimesh.Trimesh) -> np.ndarray:
    try:
        ext = np.sort(np.asarray(mesh.bounding_box_oriented.primitive.extents, dtype=np.float64))[::-1]
    except Exception:
        ext = np.sort(np.asarray(mesh.extents, dtype=np.float64))[::-1]
    if ext[0] <= 1e-9:
        return np.zeros(3, dtype=np.float64)
    return ext / ext[0]


def _principal_frame(pts: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    center = pts.mean(axis=0)
    centered = pts - center
    cov = (centered.T @ centered) / max(1, len(pts) - 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    basis = eigvecs[:, order]
    if np.linalg.det(basis) < 0.0:
        basis[:, 2] *= -1.0
    return center, basis


def _sample_surface(mesh: trimesh.Trimesh, count: int, seed: int) -> Tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    pts, fidx = trimesh.sample.sample_surface(mesh, count, seed=rng)
    return np.asarray(pts, dtype=np.float64), np.asarray(fidx, dtype=np.int64)


def _multi_start_align(
    src_pts: np.ndarray,
    dst_pts: np.ndarray,
    *,
    allow_scale: bool,
    seed: int,
) -> Tuple[np.ndarray, float, float]:
    """Run 48-hypothesis PCA permutation/sign search + ICP refinement from src onto dst."""
    src_c, src_b = _principal_frame(src_pts)
    dst_c, dst_b = _principal_frame(dst_pts)

    src_centered = src_pts - src_c
    dst_centered = dst_pts - dst_c

    if allow_scale:
        src_rms = float(np.sqrt(np.mean(np.sum(src_centered ** 2, axis=1))))
        dst_rms = float(np.sqrt(np.mean(np.sum(dst_centered ** 2, axis=1))))
        init_scale = (dst_rms / src_rms) if src_rms > 1e-9 else 1.0
    else:
        init_scale = 1.0

    rng = np.random.default_rng(seed)
    sub_n_src = min(_HYPOTHESIS_SAMPLE_COUNT, len(src_centered))
    sub_n_dst = min(_HYPOTHESIS_SAMPLE_COUNT, len(dst_centered))
    idx_s = rng.choice(len(src_centered), size=sub_n_src, replace=False)
    idx_d = rng.choice(len(dst_centered), size=sub_n_dst, replace=False)
    src_sub = src_centered[idx_s] * init_scale
    dst_sub = dst_centered[idx_d]
    dst_tree = cKDTree(dst_sub)

    best_score = math.inf
    best_R = np.eye(3, dtype=np.float64)

    for perm in itertools.permutations((0, 1, 2)):
        perm_b = dst_b[:, list(perm)]
        for signs in itertools.product((-1.0, 1.0), repeat=3):
            signed_dst = perm_b * np.asarray(signs, dtype=np.float64)
            R = signed_dst @ src_b.T
            if np.linalg.det(R) < 0.0:
                continue
            transformed = src_sub @ R.T
            dists, _ = dst_tree.query(transformed, k=1)
            score = float(np.median(dists))
            if score < best_score:
                best_score = score
                best_R = R

    # Build initial 4x4 transform mapping src world coords into dst world coords
    init_T = np.eye(4, dtype=np.float64)
    init_T[:3, :3] = best_R * init_scale
    init_T[:3, 3] = dst_c - init_scale * (best_R @ src_c)

    icp_n = min(_MAX_ICP_POINTS, len(src_pts))
    icp_idx = rng.choice(len(src_pts), size=icp_n, replace=False)
    src_icp = src_pts[icp_idx]
    try:
        mat, _transformed, _cost = trimesh.registration.icp(
            src_icp,
            dst_pts,
            initial=init_T,
            threshold=1e-4,
            max_iterations=40,
            reflection=False,
            scale=allow_scale,
        )
        T_final = np.asarray(mat, dtype=np.float64)
    except Exception:
        T_final = init_T

    lin = T_final[:3, :3]
    eff_scale = float(np.cbrt(max(1e-18, abs(np.linalg.det(lin)))))
    if not allow_scale:
        eff_scale = 1.0
    return T_final, eff_scale, best_score


def _exact_surface_rms_radius(mesh: trimesh.Trimesh) -> float:
    """Exact area-weighted surface RMS radius about the surface centroid (zero sampling noise)."""
    tris = np.asarray(mesh.triangles, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    total_area = float(np.sum(areas))
    if len(tris) == 0 or total_area <= 1e-12:
        return 0.0
    centroids = tris.mean(axis=1)
    mu = np.sum(centroids * areas[:, None], axis=0) / total_area
    d_cent = np.sum((centroids - mu) ** 2, axis=1)
    # Exact second-moment variance within each linear triangle: (1/12) * sum_j ||v_j - c||^2
    d_tri = np.sum((tris - centroids[:, None, :]) ** 2, axis=(1, 2)) / 12.0
    mean_sq = float(np.sum(areas * (d_cent + d_tri)) / total_area)
    return float(math.sqrt(max(0.0, mean_sq)))


def _component_count(mesh: trimesh.Trimesh) -> int:
    try:
        return len(mesh.split(only_watertight=False))
    except Exception:
        return 1


def _validate_non_flag_path(path: Path, *, label: str) -> Path:
    """Resolve `path` and reject leading '-' filenames/paths to prevent CLI flag injection."""
    raw = str(path).strip()
    p = Path(path)
    if not raw or raw.startswith("-") or p.name.startswith("-"):
        raise ValueError(f"Refusing leading '-' path for {label}: {path}")
    if p.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path}")
    resolved = p.resolve()
    if str(resolved).startswith("-") or resolved.name.startswith("-"):
        raise ValueError(f"Refusing leading '-' resolved path for {label}: {resolved}")
    return resolved


def _render_contact_sheet(mesh_path: Path, out_png: Path) -> Optional[str]:
    """Render a 4-view raycast inspection sheet via `bin/meshkit` if available."""
    safe_mesh = _validate_non_flag_path(mesh_path, label="mesh_path")
    safe_out = _validate_non_flag_path(out_png, label="out_png")
    safe_out.parent.mkdir(parents=True, exist_ok=True)
    meshkit_bin = _REPO_ROOT / "bin" / "meshkit"
    cmd: List[str]
    if meshkit_bin.is_file():
        cmd = [str(meshkit_bin), "render_sheet", str(safe_mesh), "--out-png", str(safe_out), "--views", "standard4", "--backend", "raycast"]
    else:
        cmd = [sys.executable, "-m", "meshkit", "render_sheet", str(safe_mesh), "--out-png", str(safe_out), "--views", "standard4", "--backend", "raycast"]
    try:
        res = subprocess.run(cmd, cwd=str(_REPO_ROOT), capture_output=True, text=True, timeout=120, shell=False, check=False)
        if res.returncode == 0 and safe_out.is_file():
            return str(safe_out)
    except Exception:
        pass
    return None


def evaluate_mesh_against_cad_ground_truth(
    recon_mesh_path: Path,
    gt_cad_path: Path,
    *,
    gt_body_index: Optional[int] = None,
    calibrated: bool = False,
    sample_count: int = _DEFAULT_SAMPLE_COUNT,
    render_out_dir: Optional[Path] = None,
    seed: int = 42,
) -> Dict[str, Any]:
    """Compare a reconstructed mesh against a real ground-truth CAD body (`.stl`/`.obj`/`.ply`/`.3mf`).

    - When `calibrated=False`: normalizes scale via multi-start PCA + scaled ICP and reports
      scale-normalized shape error (`normalized_median_mm`, `normalized_p95_mm`).
    - When `calibrated=True`: runs rigid SE(3) multi-start PCA + ICP (`scale=False`) and reports
      true millimeter error (`median_mm`, `p95_mm`, `scale_drift_pct`).
    """
    n_samples = max(256, min(100_000, int(sample_count)))
    recon_mesh, recon_name = _load_mesh_or_cad_body(recon_mesh_path, label="recon_mesh")
    gt_mesh, gt_name = _load_mesh_or_cad_body(gt_cad_path, body_index=gt_body_index, label="gt_cad")

    recon_wt = bool(recon_mesh.is_watertight)
    comp_count = _component_count(recon_mesh)

    recon_ratio = _sorted_aspect_ratio(recon_mesh)
    gt_ratio = _sorted_aspect_ratio(gt_mesh)
    aspect_l1 = float(np.sum(np.abs(recon_ratio - gt_ratio)))

    recon_pts, recon_fidx = _sample_surface(recon_mesh, n_samples, seed)
    gt_pts, gt_fidx = _sample_surface(gt_mesh, n_samples, seed + 1)

    T_final, eff_scale, _coarse_med = _multi_start_align(
        recon_pts,
        gt_pts,
        allow_scale=(not calibrated),
        seed=seed,
    )
    ones = np.ones((len(recon_pts), 1), dtype=np.float64)
    aligned_pts = (np.hstack([recon_pts, ones]) @ T_final.T)[:, :3]
    aligned_mesh = recon_mesh.copy()
    aligned_mesh.apply_transform(T_final)

    gt_tree = cKDTree(gt_pts)
    _, r_to_g, r_to_g_fi = _exact_closest_to_mesh(aligned_pts, gt_mesh, gt_pts, gt_fidx, gt_tree)
    r_tree = cKDTree(aligned_pts)
    _, g_to_r, _ = _exact_closest_to_mesh(gt_pts, aligned_mesh, aligned_pts, recon_fidx, r_tree)
    sym_dists = np.concatenate([r_to_g, g_to_r])

    med_err = float(np.median(sym_dists))
    p95_err = float(np.percentile(sym_dists, 95))

    # Exact analytical area-weighted surface RMS radius ratio (zero Monte Carlo sampling noise)
    r_rms = _exact_surface_rms_radius(recon_mesh)
    g_rms = _exact_surface_rms_radius(gt_mesh)
    scale_drift_pct = ((r_rms / g_rms) - 1.0) * 100.0 if g_rms > 1e-9 else 0.0
    strict_scale_err_pct = abs(scale_drift_pct)

    # Wave 3 anti-dimple & CAD-fidelity metrics
    feat_tol = 0.35 if calibrated else max(0.50, 0.006 * float(np.max(gt_mesh.extents)))
    fidelity = compute_surface_fidelity_metrics(
        aligned_mesh,
        gt_mesh,
        aligned_pts,
        recon_fidx,
        gt_pts,
        gt_fidx,
        r_tree,
        c2r_ref_fidx=r_to_g_fi,
        ref_tree=gt_tree,
        strict_scale_err_pct=strict_scale_err_pct,
        feature_tol_mm=feat_tol,
        seed=seed,
    )

    # Volume ratio (for uncalibrated scans, scale recon volume by eff_scale^3)
    volume_ratio: Optional[float] = None
    if recon_wt and bool(gt_mesh.is_watertight):
        try:
            r_vol = abs(float(recon_mesh.volume)) * (eff_scale ** 3)
            g_vol = abs(float(gt_mesh.volume))
            if g_vol > 1e-9:
                volume_ratio = r_vol / g_vol
        except Exception:
            volume_ratio = None

    failures: List[str] = []
    if not recon_wt:
        failures.append("mesh_not_watertight")
    if aspect_l1 > 0.25:
        failures.append(f"aspect_ratio_l1_err {aspect_l1:.3f} > 0.25")
    med_limit = 0.5 if calibrated else 3.5
    if med_err > med_limit:
        metric_name = "median_mm" if calibrated else "normalized_median_mm"
        failures.append(f"{metric_name} {med_err:.3f} > {med_limit:.3f}")
    if comp_count > 3:
        failures.append(f"component_count {comp_count} > 3")
    if volume_ratio is not None and not (0.55 <= volume_ratio <= 1.50):
        failures.append(f"volume_ratio {volume_ratio:.3f} outside [0.55, 1.50]")
    if calibrated and fidelity["strict_scale_err_pct"] > 0.5:
        failures.append(f"strict_scale_err_pct {fidelity['strict_scale_err_pct']:.3f}% > 0.500%")
    dimple_limit = 0.08 if calibrated else 0.12
    if fidelity["local_dimple_rms_mm"] > dimple_limit:
        failures.append(f"local_dimple_rms_mm {fidelity['local_dimple_rms_mm']:.4f} > {dimple_limit:.2f}")
    normal_limit = 18.0 if calibrated else 30.0
    if fidelity["normal_angle_p95_deg"] > normal_limit:
        failures.append(f"normal_angle_p95_deg {fidelity['normal_angle_p95_deg']:.2f} > {normal_limit:.1f}")
    if calibrated and fidelity["micro_feature_retention_pct"] < 80.0:
        failures.append(f"micro_feature_retention_pct {fidelity['micro_feature_retention_pct']:.2f}% < 80.0%")

    sheets: Dict[str, Optional[str]] = {}
    if render_out_dir is not None:
        out_dir = Path(render_out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        sheets["recon_sheet_png"] = _render_contact_sheet(Path(recon_mesh_path), out_dir / "recon_sheet.png")
        gt_render_src = Path(gt_cad_path)
        tmp_gt_stl: Optional[Path] = None
        if gt_render_src.suffix.lower() == ".3mf":
            tmp_gt_stl = out_dir / "gt_body_extracted.stl"
            gt_mesh.export(str(tmp_gt_stl))
            gt_render_src = tmp_gt_stl
        sheets["gt_sheet_png"] = _render_contact_sheet(gt_render_src, out_dir / "gt_sheet.png")

    result: Dict[str, Any] = {
        "passed": len(failures) == 0,
        "calibrated": bool(calibrated),
        "recon_name": recon_name,
        "gt_name": gt_name,
        "is_watertight": recon_wt,
        "component_count": comp_count,
        "recon_extents": [round(float(x), 3) for x in recon_mesh.extents],
        "gt_extents": [round(float(x), 3) for x in gt_mesh.extents],
        "recon_aspect_ratio_sorted": [round(float(x), 4) for x in recon_ratio],
        "gt_aspect_ratio_sorted": [round(float(x), 4) for x in gt_ratio],
        "aspect_ratio_l1_err": round(aspect_l1, 4),
        "applied_scale": round(eff_scale, 6),
        "volume_ratio": round(volume_ratio, 4) if volume_ratio is not None else None,
        "normal_angle_p95_deg": fidelity["normal_angle_p95_deg"],
        "local_dimple_rms_mm": fidelity["local_dimple_rms_mm"],
        "micro_feature_retention_pct": fidelity["micro_feature_retention_pct"],
        "strict_scale_err_pct": fidelity["strict_scale_err_pct"],
        "failures": failures,
    }
    if calibrated:
        result["median_mm"] = round(med_err, 4)
        result["p95_mm"] = round(p95_err, 4)
        result["scale_drift_pct"] = round(scale_drift_pct, 3)
    else:
        result["normalized_median_mm"] = round(med_err, 4)
        result["normalized_p95_mm"] = round(p95_err, 4)
    if sheets:
        result["renders"] = sheets
    return result
