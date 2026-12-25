# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical scan pre-pass for Mesh-to-CAD accuracy.

Normalizes raw 3D scans into a deterministic millimeter canonical build frame
(`scan_canonical.stl` + `canonical_transform.json`) with a 3-tier safety guard
so calibrated turntable/AutoRig scans and domed parts are never tilted onto a
false base, while tilted handheld scans with floor sheets are cleanly trimmed
and leveled.
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np
import trimesh


def _ensure_meshkit_importable() -> None:
    try:
        import meshkit  # noqa: F401
    except ImportError:
        meshkit_src = Path(__file__).resolve().parent.parent / "tools" / "meshkit" / "src"
        if meshkit_src.is_dir() and str(meshkit_src) not in sys.path:
            sys.path.insert(0, str(meshkit_src))


def _reject_symlink_path(path: Path, label: str = "path") -> None:
    """Refuse symlinked input/output paths before resolving them."""
    if path.is_symlink():
        raise ValueError(f"Refusing symlinked {label}: {path.name}")


def _ensure_within_dir(target: Path, root: Path, label: str = "path") -> Path:
    """Resolve `target` and verify it stays strictly within `root`."""
    _reject_symlink_path(target, label=label)
    root_res = root.resolve()
    target_res = target.resolve()
    try:
        target_res.relative_to(root_res)
    except ValueError as exc:
        raise ValueError(f"{label} escapes work_dir: {target.name}") from exc
    return target_res


def _is_tier1_calibrated(session_data: Optional[Dict[str, Any]]) -> bool:
    """Return True when session metrology proves a calibrated turntable/AutoRig scan."""
    if not isinstance(session_data, dict):
        return False
    metrology = session_data.get("metrology")
    if not isinstance(metrology, dict):
        return False
    if metrology.get("calibrated") is not True:
        return False
    method = str(metrology.get("calibration_method") or "").strip().lower()
    if method.startswith("uncalibrated") or "handheld" in method or "import" in method:
        return False
    return True


def _base_support_area_fraction(
    mesh: trimesh.Trimesh,
    *,
    used_bottom_normal_cos: float,
    bottom_band_mm: float = 30.0,
) -> float:
    """Fraction of total mesh area lying on downward-facing faces in the bottom Z band."""
    if len(mesh.faces) == 0:
        return 0.0
    total_area = float(mesh.area)
    if total_area <= 1e-12:
        return 0.0
    z_min = float(mesh.bounds[0, 2])
    z_height = float(mesh.extents[2])
    band = min(float(bottom_band_mm), max(2.0, 0.12 * z_height))
    centers = np.asarray(mesh.triangles_center, dtype=np.float64)
    normals = np.asarray(mesh.face_normals, dtype=np.float64)
    areas = np.asarray(mesh.area_faces, dtype=np.float64)
    cos_thr = max(0.0, min(1.0, float(used_bottom_normal_cos)))
    mask = (centers[:, 2] <= z_min + band) & (normals[:, 2] <= -cos_thr)
    if not np.any(mask):
        return 0.0
    return float(np.sum(areas[mask]) / total_area)


def _apply_safe_debris_and_trim(
    mesh_mm: trimesh.Trimesh,
    *,
    z_trim_mm: Optional[float],
    clean_scan_debris_fn: Any,
) -> tuple[trimesh.Trimesh, Dict[str, Any]]:
    """Run meshkit debris cleanup + optional floor Z-trim without dropping real multi-body parts."""
    try:
        return clean_scan_debris_fn(
            mesh_mm,
            keep_largest_only=False,
            min_area_fraction=0.02,
            auto_scale_to_mm=False,
            z_trim_mm=z_trim_mm,
            allow_large_drop=False,
        )
    except ValueError:
        # Fallback if multiple valid components would exceed MAX_DEBRIS_AREA_FRACTION:
        # preserve components and only apply floor Z-trim if valid.
        cleaned = mesh_mm.copy()
        trimmed_faces = 0
        if z_trim_mm is not None:
            keep_mask = cleaned.triangles_center[:, 2] >= float(z_trim_mm)
            if np.any(keep_mask) and int(np.sum(~keep_mask)) > 0:
                trimmed_faces = int(np.sum(~keep_mask))
                cleaned = cleaned.submesh([np.flatnonzero(keep_mask)], append=True, repair=False)
        return cleaned, {
            "scale_applied": 1.0,
            "removed_components": 0,
            "trimmed_floor_faces": trimmed_faces,
            "fallback_preserved_components": True,
        }


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
    _reject_symlink_path(tmp, label="temp json")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _atomic_export_stl(mesh: trimesh.Trimesh, path: Path) -> None:
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}.stl")
    _reject_symlink_path(tmp, label="temp stl")
    mesh.export(str(tmp), file_type="stl")
    os.replace(tmp, path)


def prepare_canonical_scan(
    raw_mesh_path: str | Path,
    work_dir: str | Path,
    *,
    session_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Produce `scan_canonical.stl` and `canonical_transform.json` with a 3-tier safety guard.

    Tiers:
    - Tier 1 (Calibrated turntable / AutoRig bypass): `session_data.metrology.calibrated is True`
      and `calibration_method` is not handheld/uncalibrated/imported. Skips floor trim and 3D
      pitch/roll leveling; runs debris cleanup (`min_area_fraction=0.02`) + pure Z-yaw & centering.
    - Tier 2 (Uncalibrated floor-sheet guard): runs `detect_scan_floor_artifacts` and trims below
      `recommended_trim_z_mm` ONLY when `has_floor_sheet is True` AND at least one secondary
      confirmation holds (`has_xy_overhang`, `upward_floor_area_fraction >= 0.03`, or
      `color_delta_rgb >= 45.0`).
    - Tier 3 (Uncalibrated 3D pitch/roll leveling guard): tests `level_and_orient_scan(...,
      align_symmetry_x=False)` and accepts pitch/roll tilt ONLY when ALL 4 guards pass:
      `used_bottom_normal_cos >= 0.55`, base support area fraction `>= 0.08`,
      `0.5 <= tilt_deg_removed <= 35.0`, and `residual_p95_mm <= 0.60`. Otherwise rejects tilt
      and applies pure Z-yaw + XY center + `Z_min = 0`.
    """
    _ensure_meshkit_importable()
    from meshkit.align_compare import (
        clean_scan_debris,
        detect_scan_floor_artifacts,
        level_and_orient_scan,
        normalize_scan_units,
    )
    from backend.cad_detail_vision import compute_canonical_build_transform

    raw_p = Path(raw_mesh_path).expanduser()
    _reject_symlink_path(raw_p, label="raw_mesh_path")
    raw_res = raw_p.resolve()
    if not raw_res.is_file():
        raise FileNotFoundError(f"Scan mesh not found: {raw_p.name}")

    work_p = Path(work_dir).expanduser()
    _reject_symlink_path(work_p, label="work_dir")
    work_p.mkdir(parents=True, exist_ok=True)
    work_res = work_p.resolve()

    canonical_stl = _ensure_within_dir(work_res / "scan_canonical.stl", work_res, label="scan_canonical.stl")
    transform_json = _ensure_within_dir(work_res / "canonical_transform.json", work_res, label="canonical_transform.json")

    mesh_mm, scale_to_mm, scale_reason = normalize_scan_units(raw_res, scale=None, auto=True)
    if len(mesh_mm.faces) == 0 or len(mesh_mm.vertices) == 0:
        raise ValueError(f"Scan mesh contains no geometry: {raw_p.name}")

    scale_tf = np.diag([float(scale_to_mm), float(scale_to_mm), float(scale_to_mm), 1.0])

    floor_trim_z_mm: Optional[float] = None
    floor_report: Optional[Dict[str, Any]] = None
    leveling_applied = False
    level_report: Optional[Dict[str, Any]] = None
    base_support_frac = 0.0
    tilt_deg_removed = 0.0

    if _is_tier1_calibrated(session_data):
        tier = "tier1_calibrated_bypass"
        cleaned, clean_report = _apply_safe_debris_and_trim(
            mesh_mm,
            z_trim_mm=None,
            clean_scan_debris_fn=clean_scan_debris,
        )
        t_canon, yaw_deg = compute_canonical_build_transform(cleaned)
        canonical_mesh = cleaned.copy()
        canonical_mesh.apply_transform(t_canon)
        t_total = t_canon @ scale_tf
    else:
        # Tier 2: Floor artifact detection with multi-signal guard
        try:
            floor_report = detect_scan_floor_artifacts(raw_res)
        except Exception:
            floor_report = detect_scan_floor_artifacts(mesh_mm)

        has_floor = bool(floor_report.get("has_floor_sheet"))
        has_overhang = bool(floor_report.get("has_xy_overhang"))
        upward_frac = float(floor_report.get("upward_floor_area_fraction") or 0.0)
        color_delta = floor_report.get("color_delta_rgb")
        color_ok = color_delta is not None and math.isfinite(float(color_delta)) and float(color_delta) >= 45.0
        try:
            comp_count = len(mesh_mm.split(only_watertight=False))
        except Exception:
            comp_count = 1
        is_single_watertight = bool(mesh_mm.is_watertight) and comp_count <= 1
        rec_trim = floor_report.get("recommended_trim_z_mm")
        if (
            has_floor
            and rec_trim is not None
            and math.isfinite(float(rec_trim))
            and (has_overhang or upward_frac >= 0.03 or color_ok)
            and (color_ok or not is_single_watertight)
        ):
            floor_trim_z_mm = float(rec_trim)

        cleaned, clean_report = _apply_safe_debris_and_trim(
            mesh_mm,
            z_trim_mm=floor_trim_z_mm,
            clean_scan_debris_fn=clean_scan_debris,
        )
        if (
            floor_trim_z_mm is not None
            and not color_ok
            and int(clean_report.get("orig_components") or 1) <= 1
            and float(clean_report.get("trimmed_floor_area_fraction") or 0.0) > 0.45
        ):
            floor_trim_z_mm = None
            cleaned, clean_report = _apply_safe_debris_and_trim(
                mesh_mm,
                z_trim_mm=None,
                clean_scan_debris_fn=clean_scan_debris,
            )

        # Tier 3: Guarded 3D pitch/roll leveling
        accept_level = False
        leveled_mesh: Optional[trimesh.Trimesh] = None
        t_lvl = np.eye(4, dtype=np.float64)
        try:
            leveled_cand, t_lvl_cand, lvl_rep = level_and_orient_scan(
                cleaned.copy(),
                align_symmetry_x=False,
                set_z_zero=True,
            )
            level_report = lvl_rep
            used_cos = float(lvl_rep.get("used_bottom_normal_cos") or 0.0)
            tilt_deg_removed = float(lvl_rep.get("tilt_deg_removed") or 0.0)
            res_p95 = float(lvl_rep.get("residual_p95_mm") if lvl_rep.get("residual_p95_mm") is not None else float("inf"))
            base_support_frac = _base_support_area_fraction(
                leveled_cand,
                used_bottom_normal_cos=used_cos,
            )
            if (
                used_cos >= 0.55
                and base_support_frac >= 0.08
                and 0.5 <= tilt_deg_removed <= 35.0
                and res_p95 <= 0.60
            ):
                accept_level = True
                leveled_mesh = leveled_cand
                t_lvl = np.asarray(t_lvl_cand, dtype=np.float64)
        except Exception as exc:
            level_report = {"skipped_error": str(exc)}

        if accept_level and leveled_mesh is not None:
            leveling_applied = True
            tier = "tier3_leveled"
            t_canon, yaw_deg = compute_canonical_build_transform(leveled_mesh)
            canonical_mesh = leveled_mesh.copy()
            canonical_mesh.apply_transform(t_canon)
            t_total = t_canon @ t_lvl @ scale_tf
        else:
            leveling_applied = False
            tier = "tier2_floor_trimmed_z_yaw_only" if floor_trim_z_mm is not None else "tier3_level_rejected_z_yaw_only"
            t_canon, yaw_deg = compute_canonical_build_transform(cleaned)
            canonical_mesh = cleaned.copy()
            canonical_mesh.apply_transform(t_canon)
            t_total = t_canon @ scale_tf

    t_inv = np.linalg.inv(t_total)
    extents_mm = [round(float(x), 3) for x in canonical_mesh.extents]

    _atomic_export_stl(canonical_mesh, canonical_stl)

    transform_payload: Dict[str, Any] = {
        "scan_raw_to_canonical_4x4": [[round(float(v), 8) for v in row] for row in t_total.tolist()],
        "canonical_to_scan_raw_4x4": [[round(float(v), 8) for v in row] for row in t_inv.tolist()],
        "scale_to_mm": float(scale_to_mm),
        "scale_reason": str(scale_reason),
        "leveling_applied": bool(leveling_applied),
        "floor_trim_z_mm": round(float(floor_trim_z_mm), 4) if floor_trim_z_mm is not None else None,
        "tier": tier,
        "yaw_deg": round(float(yaw_deg), 3),
        "extents_mm": extents_mm,
        "base_support_area_fraction": round(float(base_support_frac), 4),
        "tilt_deg_removed": round(float(tilt_deg_removed), 3),
    }
    _atomic_write_json(transform_json, transform_payload)

    return {
        **transform_payload,
        "canonical_stl_path": str(canonical_stl),
        "transform_json_path": str(transform_json),
        "clean_report": clean_report,
        "floor_report": floor_report,
        "level_report": level_report,
    }
