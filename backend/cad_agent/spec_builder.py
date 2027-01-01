# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan CAD Agent — Meshkit part-spec builder, ledger bootstrap, and promotion QA gate."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_MESHKIT_SRC_DIR = Path(__file__).resolve().parents[2] / "tools" / "meshkit" / "src"

_HARD_WALL_FLOOR_MM = 0.8
_FUNCTIONAL_WARN_WALL_MM = 1.6
_DEFAULT_EXTENT_TOLERANCE_MM = 0.5
_DEFAULT_BAMBU_STUDIO_BIN = "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"

_THIN_WALL_MM_RE = re.compile(r"thinnest\s+([0-9]+(?:\.[0-9]+)?)\s*mm", re.IGNORECASE)
_EXPLICIT_AXIS_NAME_RE = re.compile(
    r"^(?:overall|total|bbox|outer)[_\s-]+(?:width|depth|length|height|size|extent)?[_\s-]*(x|y|z)$"
    r"|^(x|y|z)[_\s-]+(?:extent|size|length|width|depth|height)$",
    re.IGNORECASE,
)


def _ensure_meshkit_importable() -> None:
    """Ensure bundled `tools/meshkit/src` is on `sys.path` when running outside editable installs."""
    if _MESHKIT_SRC_DIR.is_dir():
        src_str = str(_MESHKIT_SRC_DIR)
        if src_str not in sys.path:
            sys.path.insert(0, src_str)


def _reject_symlink(path: Path, label: str) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to access symlinked {label}: {path.name}")


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    """Atomically write JSON to `path`, rejecting symlinks on parent or target."""
    _reject_symlink(path.parent, "job_dir")
    _reject_symlink(path, path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, sort_keys=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(path))
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _infer_extent_axis(item: Dict[str, Any]) -> Optional[str]:
    """Return explicit `extent_axis` (`x`|`y`|`z`) if provided or unambiguous overall axis name."""
    raw_axis = item.get("extent_axis")
    if isinstance(raw_axis, str):
        clean_ax = raw_axis.strip().lower()
        if clean_ax in ("x", "y", "z"):
            return clean_ax
    feat = str(item.get("feature") or item.get("name") or "").strip()
    m = _EXPLICIT_AXIS_NAME_RE.match(feat)
    if m:
        return (m.group(1) or m.group(2) or "").lower() or None
    return None


def _probe_mesh_max_extent_mm(mesh_path: Path) -> Optional[float]:
    """Best-effort max bounding extent in mm for scale reference fallback."""
    try:
        if mesh_path.is_symlink() or not mesh_path.is_file():
            return None
        _ensure_meshkit_importable()
        from meshkit.io_utils import load_trimesh

        mesh = load_trimesh(mesh_path, process=False, merge_vertices=False)
        if len(mesh.vertices) == 0:
            return None
        max_ext = float(max(mesh.extents))
        if math.isfinite(max_ext) and max_ext > 0.0:
            return round(max_ext, 3)
    except Exception:
        return None
    return None


def _build_dimensions_from_cad_context(cad_context: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Map `cad_context.critical_measurements` into valid `meshkit.spec` `dimensions` entries."""
    if not isinstance(cad_context, dict):
        return []
    raw_meas = cad_context.get("critical_measurements")
    if not isinstance(raw_meas, list):
        return []

    dims: List[Dict[str, Any]] = []
    seen_names: set[str] = set()
    for idx, item in enumerate(raw_meas):
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("feature") or item.get("name") or "").strip()
        raw_val = item.get("mm") if "mm" in item else item.get("value_mm")
        if not raw_name or isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            continue
        val_mm = float(raw_val)
        if not math.isfinite(val_mm) or val_mm <= 0.0:
            continue

        # Deduplicate names cleanly (meshkit.spec requires unique dimension names)
        name = raw_name
        suffix = 2
        while name in seen_names:
            name = f"{raw_name} ({suffix})"
            suffix += 1
        seen_names.add(name)

        tol_raw = item.get("tolerance_mm", _DEFAULT_EXTENT_TOLERANCE_MM)
        tol_mm = (
            float(tol_raw)
            if not isinstance(tol_raw, bool) and isinstance(tol_raw, (int, float)) and math.isfinite(float(tol_raw)) and float(tol_raw) > 0.0
            else _DEFAULT_EXTENT_TOLERANCE_MM
        )
        entry: Dict[str, Any] = {
            "name": name,
            "value_mm": round(val_mm, 4),
            "tag": "measured",
            "source": f"cad_context.critical_measurements[{idx}]",
            "critical": True,
            "tolerance_mm": round(tol_mm, 4),
        }
        axis = _infer_extent_axis(item)
        if axis is not None:
            entry["extent_axis"] = axis
        dims.append(entry)
    return dims


def _resolve_spec_source_ref(job_dir: Path, canonical_mesh_path: Path) -> str:
    """Return a clean relative path reference for `spec.sources` that `load_spec` resolves reliably."""
    job_res = job_dir.resolve()
    mesh_res = canonical_mesh_path.resolve()
    try:
        rel = mesh_res.relative_to(job_res)
        return str(rel)
    except ValueError:
        try:
            return os.path.relpath(str(mesh_res), str(job_res))
        except ValueError:
            return str(canonical_mesh_path.name)


def _compute_min_wall_mm(cad_context: Optional[Dict[str, Any]], output_scale: float) -> float:
    goal = str((cad_context or {}).get("rebuild_goal") or "").strip().lower()
    if output_scale < 1.0 or goal == "exact_replica":
        return _HARD_WALL_FLOOR_MM
    if goal == "functional_replacement":
        return _FUNCTIONAL_WARN_WALL_MM
    return _FUNCTIONAL_WARN_WALL_MM


def _sanitize_finite_nonneg_float(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    if not math.isfinite(fval) or fval < 0.0:
        return None
    return fval


def _sanitize_valid_rig_calibration(rig_calibration: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Extract compact, PII-free fields from a valid AutoRig calibration payload."""
    if not isinstance(rig_calibration, dict) or rig_calibration.get("valid") is not True:
        return None
    raw_status = str(rig_calibration.get("status") or "").strip().lower()
    status = raw_status if raw_status else None
    reproj_rms: Optional[float] = None
    for key in ("reprojection_rms_mm", "kinematic_surface_rms_mm", "rms_mm"):
        cand = _sanitize_finite_nonneg_float(rig_calibration.get(key))
        if cand is not None:
            reproj_rms = round(cand, 4)
            break
    rot_rms_raw = _sanitize_finite_nonneg_float(rig_calibration.get("rotation_rms_deg"))
    rot_rms = round(rot_rms_raw, 4) if rot_rms_raw is not None else None
    raw_profile = str(rig_calibration.get("rig_profile") or "").strip()
    rig_profile = raw_profile if raw_profile else None
    return {
        "valid": True,
        "status": status,
        "reprojection_rms_mm": reproj_rms,
        "rotation_rms_deg": rot_rms,
        "rig_profile": rig_profile,
    }


def _format_aruco_scale_source(
    *,
    calibration_method: Optional[str],
    calibration_rms_mm: Optional[float],
    rig_calibration: Optional[Dict[str, Any]],
) -> str:
    """Format an honest `scale.source` string for ArUco/rig-calibrated scans."""
    method = str(calibration_method or "").strip()
    scan_rms = _sanitize_finite_nonneg_float(calibration_rms_mm)
    rig_info = _sanitize_valid_rig_calibration(rig_calibration)
    if not method and scan_rms is None and rig_info is None:
        return "aruco_calibrated_scan (ArUco mat calibration only; not yet confirmed with physical calipers)"

    parts: List[str] = []
    if method and scan_rms is not None:
        parts.append(f"{method}, ±{scan_rms:.3f} mm scan RMS")
    elif method:
        parts.append(method)
    elif scan_rms is not None:
        parts.append(f"±{scan_rms:.3f} mm scan RMS")

    if rig_info is not None:
        rig_label = (
            f"AutoRig kinematic calibration {rig_info['status']}"
            if rig_info.get("status")
            else "AutoRig kinematic calibration valid"
        )
        if rig_info.get("reprojection_rms_mm") is not None:
            rig_label += f" (±{rig_info['reprojection_rms_mm']:.3f} mm reproj RMS)"
        parts.append(rig_label)

    parts.append("no physical caliper check — spot-check tight bores/fits if critical")
    return f"aruco_calibrated_scan ({'; '.join(parts)})"


def build_and_write_job_spec(
    job_dir: Path,
    *,
    part_name: str,
    canonical_mesh_path: Path,
    material: str = "PETG",
    scale_confirmed: bool = False,
    scale_calibrated: bool = False,
    real_measurement_mm: str = "",
    output_scale: float = 1.0,
    cad_context: Optional[Dict[str, Any]] = None,
    calibration_method: Optional[str] = None,
    calibration_rms_mm: Optional[float] = None,
    rig_calibration: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build, validate (`meshkit.spec.validate_spec`), atomically write `spec.json`, and init `run/` ledger.

    Uses strictly valid `meshkit.spec.SPEC_FIELDS` keys and initializes `job_dir/run` idempotently
    via `meshkit.tools.ledger_init` without ever erasing existing history.
    """
    _ensure_meshkit_importable()
    from meshkit.spec import validate_spec
    from meshkit.tools import ledger_init

    job_path = Path(job_dir)
    mesh_path = Path(canonical_mesh_path)
    _reject_symlink(job_path, "job_dir")
    _reject_symlink(mesh_path, "canonical_mesh_path")
    job_path.mkdir(parents=True, exist_ok=True)

    clean_part_name = str(part_name or "").strip() or "rebuilt_part"
    clean_material = str(material or "PETG").strip() or "PETG"
    scale_factor = float(output_scale)
    if not math.isfinite(scale_factor) or scale_factor <= 0.0:
        raise ValueError(f"output_scale must be a finite positive number, got {output_scale!r}")

    dimensions = _build_dimensions_from_cad_context(cad_context)
    source_ref = _resolve_spec_source_ref(job_path, mesh_path)

    scan_rms = _sanitize_finite_nonneg_float(calibration_rms_mm)
    rig_info = _sanitize_valid_rig_calibration(rig_calibration)
    best_rms_mm = (
        scan_rms
        if scan_rms is not None
        else (rig_info.get("reprojection_rms_mm") if rig_info is not None else None)
    )

    has_real_measurement = bool(str(real_measurement_mm or "").strip())
    if scale_confirmed or has_real_measurement:
        if dimensions:
            ref_feat = dimensions[0]["name"]
            ref_mm = float(dimensions[0]["value_mm"])
        else:
            ref_feat = "calibrated_bounding_extent"
            ref_mm = _probe_mesh_max_extent_mm(mesh_path) or 100.0
        scale_block: Dict[str, Any] = {
            "status": "confirmed",
            "feature": ref_feat,
            "real_mm": ref_mm,
            "scan_mm": ref_mm,
            "source": "user_confirmed_scale" if scale_confirmed else "user_real_measurement_mm",
        }
        if best_rms_mm is not None:
            scale_block["rms_mm"] = round(best_rms_mm, 4)
    elif scale_calibrated:
        if dimensions:
            ref_feat = dimensions[0]["name"]
            ref_mm = float(dimensions[0]["value_mm"])
        else:
            ref_feat = "aruco_calibrated_bounding_extent"
            ref_mm = _probe_mesh_max_extent_mm(mesh_path) or 100.0
        scale_block = {
            "status": "aruco_only",
            "feature": ref_feat,
            "real_mm": ref_mm,
            "scan_mm": ref_mm,
            "source": _format_aruco_scale_source(
                calibration_method=calibration_method,
                calibration_rms_mm=calibration_rms_mm,
                rig_calibration=rig_calibration,
            ),
        }
        if best_rms_mm is not None:
            scale_block["rms_mm"] = round(best_rms_mm, 4)
    else:
        scale_block = {
            "status": "unconfirmed",
            "reason": "Scan scale has not yet been confirmed against a physical caliper or ArUco calibration target.",
        }

    raw_spec: Dict[str, Any] = {
        "part_name": clean_part_name,
        "prefix": "rebuilt_cad_mm",
        "mode": "replica",
        "units": "mm",
        "sources": [source_ref],
        "scale": scale_block,
        "dimensions": dimensions,
        "min_wall_mm": _compute_min_wall_mm(cad_context, scale_factor),
        "expected_bodies": 1,
        "smooth_surfaces": {"max_step_deg": 12.0, "blocking": False},
        "material": {"part": clean_material},
        "deliverables": ["mesh", "step"],
    }

    validated_spec = validate_spec(raw_spec)
    spec_path = job_path / "spec.json"
    _atomic_write_json(spec_path, validated_spec)

    run_dir = job_path / "run"
    _reject_symlink(run_dir, "run_dir")
    existing_ledger = (run_dir / "ledger.jsonl").is_file() and (run_dir / "ledger.jsonl").stat().st_size > 0
    ledger_init(
        str(run_dir),
        part_name=clean_part_name,
        source_files=[str(mesh_path.resolve()) if mesh_path.exists() else str(mesh_path)],
        spec_path=str(spec_path),
        builder="orbitscan_cad_agent",
        update=existing_ledger,
    )

    return {
        "spec_path": spec_path,
        "run_dir": run_dir,
        "spec": validated_spec,
    }


def _extract_min_wall_mm(preflight_res: Dict[str, Any], message: str = "") -> Optional[float]:
    """Extract the thinnest measured wall thickness (mm) from `qa_preflight` output or message."""
    candidates: List[float] = []
    wt = preflight_res.get("wall_thickness")
    if isinstance(wt, dict):
        for reg in wt.get("thin_regions") or []:
            if isinstance(reg, dict):
                v = reg.get("min_mm")
                if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v)):
                    candidates.append(float(v))
        for key in ("measured_min_mm", "p0_1", "p1"):
            v = wt.get(key)
            if not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(float(v)):
                candidates.append(float(v))
    if message:
        m = _THIN_WALL_MM_RE.search(message)
        if m:
            try:
                candidates.append(float(m.group(1)))
            except ValueError:
                pass
    return min(candidates) if candidates else None


def _classify_preflight_verdicts(
    preflight_res: Dict[str, Any],
    *,
    rebuild_goal: str,
    output_scale: float,
) -> Tuple[List[str], List[str]]:
    """Split `qa_preflight` findings into hard-block vs warn-only lists per Wave 4 accuracy policy."""
    blocking: List[str] = []
    warnings: List[str] = []

    is_functional = rebuild_goal == "functional_replacement" and output_scale >= 1.0
    is_replica_or_scaled = rebuild_goal == "exact_replica" or output_scale < 1.0

    raw_blocking = [str(x) for x in (preflight_res.get("blocking") or []) if str(x).strip()]
    raw_warnings = [str(x) for x in (preflight_res.get("warnings") or []) if str(x).strip()]

    has_wall_blocking = False
    has_wall_warning = False

    for msg in raw_blocking:
        low = msg.lower()
        if low.startswith("banding:") or "smooth_surfaces" in low:
            warnings.append(msg)
            continue
        if "thin wall" in low or "wall thickness" in low or "below min" in low:
            min_mm = _extract_min_wall_mm(preflight_res, msg)
            if is_replica_or_scaled:
                warnings.append(msg)
                has_wall_warning = True
            elif min_mm is not None and min_mm >= _HARD_WALL_FLOOR_MM:
                warnings.append(msg)
                has_wall_warning = True
            else:
                blocking.append(msg)
                has_wall_blocking = True
            continue
        # Hard-block: non-watertight, inconsistent winding, 1e-4/1e-3 weld slivers,
        # self-intersections, knife-folds, stray disconnected bodies, critical_measurements failures
        blocking.append(msg)

    warnings.extend(raw_warnings)

    # Also inspect structured wall_thickness metrics so 0.8-1.6 mm warn / < 0.8 mm hard-block
    # holds even if `spec.min_wall_mm` was tuned or `qa_preflight` was mocked with structured metrics.
    wt = preflight_res.get("wall_thickness")
    if isinstance(wt, dict):
        min_mm = _extract_min_wall_mm(preflight_res)
        if is_functional and min_mm is not None:
            if min_mm < _HARD_WALL_FLOOR_MM and not has_wall_blocking:
                blocking.append(
                    f"Wall thickness {min_mm:.2f} mm is below the {_HARD_WALL_FLOOR_MM:g} mm hard floor for functional_replacement."
                )
            elif _HARD_WALL_FLOOR_MM <= min_mm < _FUNCTIONAL_WARN_WALL_MM and not has_wall_warning:
                warnings.append(
                    f"Wall thickness {min_mm:.2f} mm is between {_HARD_WALL_FLOOR_MM:g} mm and "
                    f"{_FUNCTIONAL_WARN_WALL_MM:g} mm for functional_replacement (warn-only)."
                )
        elif is_replica_or_scaled and min_mm is not None and min_mm < _HARD_WALL_FLOOR_MM and not has_wall_warning:
            warnings.append(
                f"Thin feature ({min_mm:.2f} mm) detected on {'scaled-down' if output_scale < 1.0 else 'exact_replica'} part (warn-only)."
            )

    # Surface DFAM overhang / support advisory strictly as warn-only
    dfam = preflight_res.get("dfam")
    if isinstance(dfam, dict):
        overhang_frac = dfam.get("overhang_fraction")
        needs_supports = dfam.get("needs_supports")
        if needs_supports is True or (
            isinstance(overhang_frac, (int, float)) and not isinstance(overhang_frac, bool) and float(overhang_frac) > 0.05
        ):
            pct = float(overhang_frac) * 100.0 if isinstance(overhang_frac, (int, float)) else 0.0
            warnings.append(
                f"dfam needs_supports: overhangs cover {pct:.1f}% of surface area (warn-only)."
            )

    return list(dict.fromkeys(blocking)), list(dict.fromkeys(warnings))


def _evaluate_extent_dimensions(
    preflight_res: Dict[str, Any],
    spec: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Evaluate critical `extent_axis` dimensions from `spec` against `preflight_res['extents_mm']`."""
    dims = [d for d in (spec or {}).get("dimensions", []) if isinstance(d, dict) and d.get("extent_axis") in ("x", "y", "z")]
    extents = preflight_res.get("extents_mm")
    if not dims or not isinstance(extents, (list, tuple)) or len(extents) != 3:
        return {"checked": 0, "passed": True, "blocking": [], "results": []}

    blocking: List[str] = []
    results: List[Dict[str, Any]] = []
    for d in dims:
        axis = str(d["extent_axis"]).lower()
        got = float(extents["xyz".index(axis)])
        target = float(d["value_mm"])
        tol = float(d.get("tolerance_mm", _DEFAULT_EXTENT_TOLERANCE_MM))
        delta = abs(got - target)
        ok = delta <= tol
        results.append(
            {
                "name": str(d.get("name") or axis),
                "extent_axis": axis,
                "expected_mm": target,
                "measured_mm": round(got, 3),
                "delta_mm": round(delta, 3),
                "tolerance_mm": tol,
                "passed": ok,
            }
        )
        if not ok:
            blocking.append(
                f"Dimension '{d.get('name')}': model is {got:.2f} mm along {axis}, spec says {target:g} +/- {tol:g}."
            )
    return {
        "checked": len(results),
        "passed": len(blocking) == 0,
        "blocking": blocking,
        "results": results,
    }


def _find_bambu_studio_bin() -> Optional[Path]:
    """Return BambuStudio binary path if installed, otherwise None."""
    try:
        _ensure_meshkit_importable()
        from meshkit import slicer_bambu

        cand = Path(getattr(slicer_bambu, "DEFAULT_BAMBU_BIN", _DEFAULT_BAMBU_STUDIO_BIN))
    except Exception:
        cand = Path(_DEFAULT_BAMBU_STUDIO_BIN)
    return cand if cand.is_file() else None


def evaluate_meshkit_promotion_gate(
    rebuilt_stl: Path,
    *,
    spec_path: Optional[Path] = None,
    run_dir: Optional[Path] = None,
    cad_context: Optional[Dict[str, Any]] = None,
    output_scale: float = 1.0,
    enable_bambu_slice: bool = False,
) -> Dict[str, Any]:
    """Run Meshkit `qa_preflight`, optional `qa_fit`, and strictly opt-in Stage 5 `bambu_slice`+`gcode_audit`.

    Returns `{"passed", "blocking", "warnings", "preflight", "fit", "slicer"}` enforcing the
    hard-block vs warn-only policy across `rebuild_goal` and `output_scale`.
    """
    _ensure_meshkit_importable()
    from meshkit import tools as meshkit_tools
    from meshkit.spec import load_spec

    stl_path = Path(rebuilt_stl)
    _reject_symlink(stl_path, "rebuilt_stl")
    if spec_path is not None:
        _reject_symlink(Path(spec_path), "spec_path")
    if run_dir is not None:
        _reject_symlink(Path(run_dir), "run_dir")

    spec: Optional[Dict[str, Any]] = load_spec(spec_path) if spec_path is not None else None
    rebuild_goal = str((cad_context or {}).get("rebuild_goal") or "").strip().lower()
    scale_factor = float(output_scale)

    # Stage 1: qa_preflight
    preflight_kwargs: Dict[str, Any] = {}
    if spec_path is not None:
        preflight_kwargs["spec_path"] = str(spec_path)
    if run_dir is not None:
        preflight_kwargs["run_dir"] = str(run_dir)
    preflight_res = meshkit_tools.qa_preflight(str(stl_path), **preflight_kwargs)

    blocking, warnings = _classify_preflight_verdicts(
        preflight_res,
        rebuild_goal=rebuild_goal,
        output_scale=scale_factor,
    )

    # Stage 2: qa_fit (when spec has fit_checks) + critical extent_axis dimension checks
    has_fit_checks = bool(spec and spec.get("fit_checks"))
    extent_eval = _evaluate_extent_dimensions(preflight_res, spec)
    fit_res: Dict[str, Any]
    if has_fit_checks and spec_path is not None:
        fit_kwargs: Dict[str, Any] = {"spec_path": str(spec_path)}
        if run_dir is not None:
            fit_kwargs["run_dir"] = str(run_dir)
        qa_fit_out = meshkit_tools.qa_fit(str(stl_path), **fit_kwargs)
        fit_blocking = [str(b) for b in (qa_fit_out.get("blocking") or []) if str(b).strip()]
        fit_warnings = [str(w) for w in (qa_fit_out.get("warnings") or []) if str(w).strip()]
        blocking.extend(fit_blocking)
        warnings.extend(fit_warnings)
        fit_res = {
            "status": "ran",
            "passed": bool(qa_fit_out.get("passed", len(fit_blocking) == 0)) and extent_eval["passed"],
            "qa_fit": qa_fit_out,
            "extent_checks": extent_eval,
        }
    elif extent_eval["checked"] > 0:
        fit_res = {
            "status": "extent_only",
            "passed": extent_eval["passed"],
            "qa_fit": None,
            "extent_checks": extent_eval,
        }
    else:
        fit_res = {
            "status": "skipped",
            "reason": "No fit_checks or critical extent_axis dimensions declared in spec.",
            "passed": True,
            "qa_fit": None,
            "extent_checks": extent_eval,
        }

    for ext_block in extent_eval["blocking"]:
        if ext_block not in blocking:
            blocking.append(ext_block)

    # Stage 5: Opt-in Bambu Studio slice + G-code audit
    slicer_res: Dict[str, Any]
    if not enable_bambu_slice:
        slicer_res = {
            "status": "skipped",
            "reason": "Opt-in Stage 5 bambu_slice disabled (enable_bambu_slice=False).",
        }
    else:
        bambu_bin = _find_bambu_studio_bin()
        if bambu_bin is None:
            slicer_res = {
                "status": "skipped",
                "reason": f"BambuStudio binary not installed at {_DEFAULT_BAMBU_STUDIO_BIN}.",
            }
        else:
            plate_out = stl_path.with_name(f"{stl_path.stem}_h2c_plate.3mf")
            _reject_symlink(plate_out, "plate_out")
            slice_kwargs: Dict[str, Any] = {}
            if spec_path is not None and spec and spec.get("material") and spec.get("support"):
                slice_kwargs["spec_path"] = str(spec_path)
            else:
                mat_part = str(((spec or {}).get("material") or {}).get("part") or "PETG")
                slice_kwargs["material"] = mat_part
                slice_kwargs["support_strategy"] = "same_as_part"
            if run_dir is not None:
                slice_kwargs["run_dir"] = str(run_dir)
            try:
                slice_out = meshkit_tools.bambu_slice([str(stl_path)], str(plate_out), **slice_kwargs)
                gcode_out = meshkit_tools.gcode_audit(str(plate_out)) if plate_out.is_file() else None
                slice_blocking = [str(b) for b in (slice_out.get("blocking") or []) if str(b).strip()]
                slice_warnings = [str(w) for w in (slice_out.get("warnings") or []) if str(w).strip()]
                if isinstance(gcode_out, dict):
                    slice_blocking.extend(str(b) for b in (gcode_out.get("blocking") or []) if str(b).strip())
                    slice_warnings.extend(str(w) for w in (gcode_out.get("warnings") or []) if str(w).strip())
                blocking.extend(slice_blocking)
                warnings.extend(slice_warnings)
                slicer_res = {
                    "status": "ran",
                    "passed": len(slice_blocking) == 0,
                    "plate_path": str(plate_out),
                    "bambu_slice": slice_out,
                    "gcode_audit": gcode_out,
                }
            except Exception as exc:
                slicer_res = {
                    "status": "error",
                    "passed": False,
                    "reason": f"{type(exc).__name__}: {exc}"[:300],
                }
                blocking.append(f"Stage 5 bambu_slice failed: {type(exc).__name__}: {exc}"[:300])

    blocking = list(dict.fromkeys(blocking))
    warnings = list(dict.fromkeys(warnings))
    return {
        "passed": len(blocking) == 0,
        "blocking": blocking,
        "warnings": warnings,
        "preflight": preflight_res,
        "fit": fit_res,
        "slicer": slicer_res,
    }
