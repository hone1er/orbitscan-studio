# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single registry of agent-facing meshkit tools, shared by the `meshkit` CLI and the `meshkit-mcp` server.

Every tool takes file paths and plain JSON values (str / int / float / bool / lists) and returns a
JSON-safe dict, so the same function can be called from Python, the command line, or MCP. Tools that
produce geometry or images write them to an explicit output path and report it; no in-memory meshes
cross the boundary.

Add a tool by writing a typed wrapper below and listing it in `TOOLS`. Annotations must stay simple
because the CLI flags and the MCP input schema are both generated from them.
"""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import json
from pathlib import Path
from typing import Any, Callable

import numpy as np

from meshkit.evidence import set_aside, set_verdict, split_files, unify_verdict
from meshkit.io_utils import _detect_companions, export_trimesh, inspect_mesh_summary, load_trimesh, to_json_safe
from meshkit.ledger import recorded
from meshkit.spec import load_spec


@dataclass(frozen=True)
class ToolSpec:
    name: str
    fn: Callable[..., dict[str, Any]]
    group: str
    read_only: bool  # True when the tool writes nothing except optional report/image outputs

    @property
    def summary(self) -> str:
        return (self.fn.__doc__ or "").strip().splitlines()[0]


def _compact_numbers(obj: Any, ndigits: int = 5) -> Any:
    """Round noisy floating-point decimals for token-efficient JSON while preserving tiny tolerances."""
    if isinstance(obj, bool) or obj is None or isinstance(obj, (int, str)):
        return obj
    if isinstance(obj, float):
        if obj == 0.0:
            return 0.0
        if abs(obj) < 1e-4:
            return obj
        return round(obj, ndigits)
    if isinstance(obj, dict):
        return {k: _compact_numbers(v, ndigits=ndigits) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_compact_numbers(v, ndigits=ndigits) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# Inspection & FDM QA (meshkit.qa_dfam)
# ---------------------------------------------------------------------------


def mesh_inspect(path: str) -> dict[str, Any]:
    """Summarize a mesh: counts, bounds, extents, watertightness, volume, suspected units, companion files."""
    return to_json_safe(inspect_mesh_summary(path))


@recorded
def qa_audit(path: str, knife_angle_deg: float = 150.0, degen_area: float = 1e-6, expected_bodies: int = 1) -> dict[str, Any]:
    """Topology gate only: watertight, winding, body count, weld sweeps (the coarse default weld warns), self-intersections, knife folds."""
    from meshkit.qa_dfam import strict_mesh_qa

    return strict_mesh_qa(path, knife_angle_deg=knife_angle_deg, degen_area=degen_area, expected_bodies=expected_bodies)


def qa_thickness(path: str, min_thickness_mm: float = 2.0, samples: int = 80000, seed: int = 42) -> dict[str, Any]:
    """Wall thickness (p0.1/p1/p5/p50) with clustered thin regions; wedges are measured across their bisector, only an edge of a full wall is excused, knife edges under 53 deg (sharp_edges) and hairline slits under 0.01 mm (slits) warn."""
    from meshkit.qa_dfam import audit_wall_thickness

    return audit_wall_thickness(path, min_thickness_mm=min_thickness_mm, samples=samples, seed=seed)


def qa_dfam(path: str, overhang_deg: float = 45.0, bed_tol_mm: float = 0.5) -> dict[str, Any]:
    """FDM DFAM in the current pose: bed contact area & flatness, footprint, height, stability ratio, overhang area/clusters."""
    from meshkit.qa_dfam import analyze_fdm_dfam

    return analyze_fdm_dfam(path, overhang_deg=overhang_deg, bed_tol_mm=bed_tol_mm)


def qa_orientations(
    path: str,
    overhang_deg: float = 45.0,
    bed_tol_mm: float = 0.5,
    top: int = 5,
    out_path: str | None = None,
    max_stability_ratio: float = 5.0,
) -> dict[str, Any]:
    """Rank axis-aligned + largest-flat-face print orientations (stable poses first, then least overhang); optionally export the best pose."""
    from meshkit.qa_dfam import rank_print_orientations

    rep = rank_print_orientations(
        path, overhang_deg=overhang_deg, bed_tol_mm=bed_tol_mm, max_stability_ratio=max_stability_ratio
    )
    rep["candidates"] = rep["candidates"][: max(1, int(top))]
    if out_path:
        posed = load_trimesh(path, process=False, merge_vertices=True)
        posed.apply_transform(np.asarray(rep["best"]["transform_4x4"], dtype=np.float64))
        rep["export"] = export_trimesh(posed, out_path)
    return rep


@recorded
def qa_preflight(
    path: str,
    spec_path: str | None = None,
    min_thickness_mm: float | None = None,
    overhang_deg: float = 45.0,
    samples: int = 40000,
    closeup_png: str | None = None,
) -> dict[str, Any]:
    """Print-readiness gate for one exported mesh: topology, body count, wall thickness, banding. Returns passed, blocking, warnings and defect xyz.

    Limits come from spec_path (min_wall_mm, thin_features, expected_bodies). min_thickness_mm is only for a quick look
    without a spec and is refused together with one. closeup_png writes a close-up sheet of the defects found.
    """
    from meshkit.mesh_checks import preflight

    if spec_path and min_thickness_mm is not None:
        raise ValueError("Set min_wall_mm in the spec instead of passing min_thickness_mm with a spec, so one place decides the limit.")
    return preflight(
        path,
        spec=load_spec(spec_path) if spec_path else None,
        min_thickness_mm=min_thickness_mm,
        overhang_deg=overhang_deg,
        samples=samples,
        closeup_png=closeup_png,
    )


@recorded
def qa_repair(path: str, out_path: str, knife_angle_deg: float = 150.0) -> dict[str, Any]:
    """Repair needles/caps, knife folds, non-manifold fins, holes and self-intersections; export and report before/after QA."""
    from meshkit.qa_dfam import repair_mesh_print_defects

    return repair_mesh_print_defects(path, out_path=out_path, knife_angle_deg=knife_angle_deg)


@recorded
def qa_local_repair(
    path: str,
    out_path: str,
    weld_tol: float = 0.036,
    fair_radius_mm: float = 1.5,
    max_rounds: int = 6,
    reproject_to_source: bool = True,
) -> dict[str, Any]:
    """Memory-safe local defect repair for dense meshes (200k-1.5M faces): local smoothing, safe edge collapse, scar reprojection."""
    from meshkit.qa_dfam import repair_mesh_local

    return repair_mesh_local(
        path,
        out_path=out_path,
        weld_tol=weld_tol,
        fair_radius_mm=fair_radius_mm,
        max_rounds=max_rounds,
        reproject_to_source=reproject_to_source,
    )


@recorded
def qa_simplify(
    path: str,
    out_path: str,
    tolerance_mm: float = 0.02,
    max_dev_mm: float = 0.08,
    target_faces: int | None = None,
    expected_bodies: int = 1,
) -> dict[str, Any]:
    """Decimate for slicers (the _light deliverable) with measured Hausdorff deviation vs the full mesh plus QA."""
    from meshkit.qa_dfam import simplify_for_slicer

    rep = simplify_for_slicer(
        path, out_path, tolerance_mm=tolerance_mm, target_faces=target_faces, max_dev_mm=max_dev_mm, expected_bodies=expected_bodies
    )
    blocking = list(rep["qa"]["blocking"])
    if not rep["within_budget"]:
        blocking.append(f"Deviation {rep['deviation']['max_dev_mm']:.3f} mm exceeds the {max_dev_mm:g} mm budget.")
    return set_verdict(rep, blocking, rep["qa"]["warnings"])


@recorded
def step_export(path: str, out_path: str, sew_tol: float = 0.01, max_facets: int = 350000, expected_bodies: int = 1) -> dict[str, Any]:
    """Convert a mesh to a B-Rep STEP via headless FreeCAD and reload-verify it (one valid closed solid per body)."""
    from meshkit.qa_dfam import export_and_verify_step

    return export_and_verify_step(path, out_path, sew_tol=sew_tol, max_facets=max_facets, expected_bodies=expected_bodies)


# ---------------------------------------------------------------------------
# Scan alignment & deviation (meshkit.align_compare)
# ---------------------------------------------------------------------------


def scan_triage(path: str, z_band_mm: float = 8.0) -> dict[str, Any]:
    """Token-efficient 1-call raw scan intake: inspect units, floating debris components, floor artifacts, and next steps."""
    from meshkit.align_compare import component_summary, detect_scan_floor_artifacts, normalize_scan_units

    # One load: the unwelded mesh keeps UVs for the floor colour check, the welded copy drives everything else.
    raw = load_trimesh(path, process=False, merge_vertices=False)
    summary = inspect_mesh_summary(raw)
    companions = _detect_companions(Path(path))
    scaled_mesh, applied_scale, scale_reason = normalize_scan_units(raw, scale=None, auto=True)
    comps = component_summary(scaled_mesh)
    n_comps = len(comps["order"])
    top_comps = [
        {
            "rank": i + 1,
            "faces": int(np.sum(comps["labels"] == c)),
            "area_fraction": round(float(comps["area_fraction"][c]), 4),
        }
        for i, c in enumerate(comps["order"][:5])
    ]
    if applied_scale != 1.0:
        raw.apply_scale(applied_scale)
    floor = detect_scan_floor_artifacts(raw, z_band_mm=z_band_mm)

    steps: list[str] = []
    if applied_scale != 1.0 or n_comps > 1 or floor["has_floor_sheet"]:
        cmd_hint = "Run scan_clean"
        reasons = []
        if applied_scale != 1.0:
            reasons.append(f"scale x{applied_scale:g} ({scale_reason})")
        if n_comps > 1:
            rest = 1.0 - top_comps[0]["area_fraction"]
            reasons.append(f"{n_comps - 1} loose component(s) holding {rest:.1%} of the area (scan_clean refuses to drop over 10%)")
        if floor["has_floor_sheet"] and floor.get("recommended_trim_z_mm") is not None:
            reasons.append(f"trim floor below z={floor['recommended_trim_z_mm']:.2f} mm")
        steps.append(f"{cmd_hint}: " + ", ".join(reasons) + ".")
    steps.append("Scan scale is unconfirmed: get one real measurement from the user before building.")
    steps.append("Level & align with scan_level (and scan_align_icp if matching a reference CAD).")
    if companions.get("textures") or companions.get("mtl"):
        steps.append("Review companion textures/photos via photo_sheet before modeling to exclude hardware.")

    return to_json_safe(
        {
            "path": str(Path(path)),
            "vertices": summary["vertices"],
            "faces": summary["faces"],
            "is_watertight": summary["is_watertight"],
            "suspected_units": summary["suspected_units"],
            "auto_scale_to_mm": applied_scale,
            "extents_mm_after_scale": scaled_mesh.extents.tolist() if len(scaled_mesh.vertices) else None,
            "connected_components": n_comps,
            "largest_component_area_fraction": top_comps[0]["area_fraction"] if top_comps else 0.0,
            "top_components": top_comps,
            "floor_artifact": {
                "detected": bool(floor["has_floor_sheet"]),
                "floor_area_fraction": floor["floor_area_fraction"],
                "recommended_trim_z_mm": floor["recommended_trim_z_mm"],
            },
            "companions": companions,
            "recommended_next_steps": steps,
        }
    )


def scan_clean(
    path: str,
    out_path: str,
    keep_largest_only: bool = True,
    min_area_fraction: float = 0.05,
    auto_scale_to_mm: bool = True,
    z_trim_mm: float | None = None,
    allow_large_drop: bool = False,
) -> dict[str, Any]:
    """Strip floating scanner debris, auto-scale m->mm, optionally trim floor below z_trim_mm, and export; refuses to drop over 10% of the area unless allow_large_drop."""
    from meshkit.align_compare import clean_scan_debris

    cleaned, rep = clean_scan_debris(
        path,
        keep_largest_only=keep_largest_only,
        min_area_fraction=min_area_fraction,
        auto_scale_to_mm=auto_scale_to_mm,
        z_trim_mm=z_trim_mm,
        allow_large_drop=allow_large_drop,
    )
    rep["export"] = export_trimesh(cleaned, out_path)
    return rep


def scan_normalize_units(path: str, out_path: str, scale: float | None = None) -> dict[str, Any]:
    """Convert a scan to millimeters (auto-detects meters/centimeters/inches unless scale is given) and export it."""
    from meshkit.align_compare import normalize_scan_units

    mesh, applied, reason = normalize_scan_units(path, scale=scale, auto=scale is None)
    return to_json_safe({"scale_applied": applied, "reason": reason, "export": export_trimesh(mesh, out_path)})


def scan_detect_floor(path: str, z_band_mm: float = 8.0, normal_z_min: float = 0.85) -> dict[str, Any]:
    """Detect a captured floor/table sheet near z_min in a scan and recommend a trim height."""
    from meshkit.align_compare import detect_scan_floor_artifacts

    return detect_scan_floor_artifacts(path, z_band_mm=z_band_mm, normal_z_min=normal_z_min)


def scan_level(
    path: str,
    out_path: str,
    bottom_band_mm: float = 30.0,
    bottom_normal_cos: float = 0.9,
    align_symmetry_x: bool = True,
    set_z_zero: bool = True,
) -> dict[str, Any]:
    """Level a scan on its lowest base plane, remove bilateral yaw (symmetry plane -> X=0), set Z=0, and export it."""
    from meshkit.align_compare import level_and_orient_scan

    mesh, _, rep = level_and_orient_scan(
        path,
        bottom_band_mm=bottom_band_mm,
        bottom_normal_cos=bottom_normal_cos,
        align_symmetry_x=align_symmetry_x,
        set_z_zero=set_z_zero,
    )
    rep["export"] = export_trimesh(mesh, out_path)
    return rep


def scan_align_icp(
    source_path: str,
    target_path: str,
    out_path: str | None = None,
    trim_quantile: float = 0.8,
    max_abs_normal_z: float | None = None,
    z_min: float | None = None,
    z_max: float | None = None,
    allow_scale: bool = False,
    samples: int = 50000,
) -> dict[str, Any]:
    """Trimmed multi-stage ICP of source onto target (optional wall-only / Z-band filters); reports point-to-surface residuals."""
    from meshkit.align_compare import align_trimmed_icp

    z_range = (float(z_min), float(z_max)) if (z_min is not None and z_max is not None) else None
    res = align_trimmed_icp(
        source_path,
        target_path,
        trim_quantile=trim_quantile,
        max_abs_normal_z=max_abs_normal_z,
        z_range=z_range,
        allow_scale=allow_scale,
        samples=samples,
    )
    aligned = res.pop("aligned_mesh")
    if out_path:
        res["export"] = export_trimesh(aligned, out_path)
    return res


def deviation_audit(
    path_a: str,
    path_b: str,
    edit_zones: list[list[float]] | None = None,
    samples: int = 100000,
    f1_tau_mm: float = 1.0,
    confidence_json: str | None = None,
    outer_skin_only: bool = False,
    include_hotspots: bool = True,
) -> dict[str, Any]:
    """Bidirectional point-to-surface deviation (median/p95/max), Chamfer, F1@tau, hotspots, and confidence masking; edit_zones=[[xmin,ymin,zmin,xmax,ymax,zmax],...] are excluded from outside-zone invariants."""
    from meshkit.align_compare import surface_deviation_audit

    zones = None
    if edit_zones:
        zones = []
        for z in edit_zones:
            if len(z) != 6:
                raise ValueError(f"edit zone must have 6 numbers [xmin,ymin,zmin,xmax,ymax,zmax], got {z}")
            zones.append((list(z[:3]), list(z[3:])))
    return surface_deviation_audit(
        path_a,
        path_b,
        edit_zones=zones,
        samples=samples,
        f1_tau_mm=f1_tau_mm,
        confidence_json=confidence_json,
        outer_skin_only=outer_skin_only,
        include_hotspots=include_hotspots,
    )


def scan_part_frame(
    path: str,
    out_path: str | None = None,
    confidence_json: str | None = None,
    upper_z_fraction: float = 0.65,
    samples: int = 25000,
) -> dict[str, Any]:
    """Recover canonical CAD part frame (+Z upright, X=0 bilateral symmetry) with optional scan_confidence.json masking."""
    from meshkit.part_frame import find_part_frame

    return find_part_frame(
        path,
        out_path=out_path,
        confidence_json=confidence_json,
        upper_z_fraction=upper_z_fraction,
        samples=samples,
    )


def scan_remove_plane(
    path: str,
    out_path: str | None = None,
    tol_mm: float = 2.5,
    allow_large_drop: bool = False,
) -> dict[str, Any]:
    """Detect and trim an extremal table/turntable plane artifact at any 3D orientation (with >10% area drop safety guard)."""
    from meshkit.part_frame import remove_arbitrary_plane_artifact

    return remove_arbitrary_plane_artifact(
        path,
        out_path=out_path,
        tol_mm=tol_mm,
        allow_large_drop=allow_large_drop,
    )


def symmetry_audit(path: str, axis: str = "x", plane: float = 0.0, samples: int = 50000) -> dict[str, Any]:
    """Mirror surface samples across axis=plane and measure point-to-surface distance back to the mesh (0 = perfectly symmetric)."""
    from meshkit.align_compare import symmetry_deviation_audit

    return symmetry_deviation_audit(path, axis=axis, plane=plane, samples=samples)


_MAX_JSON_ARG_BYTES = 16 * 1024 * 1024


def _load_json_arg(raw: str, label: str) -> Any:
    """Parse an inline JSON string or load a non-symlink JSON file path (<= 16 MiB)."""
    text = str(raw).strip()
    if not text:
        raise ValueError(f"{label} is empty.")
    if text[0] in "[{":
        if len(text.encode("utf-8")) > _MAX_JSON_ARG_BYTES:
            raise ValueError(f"{label} exceeds 16 MiB limit.")
        return json.loads(text)
    p = Path(text).expanduser()
    if p.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {p}")
    for anc in p.parents:
        if anc == Path(".") or anc == anc.parent:
            continue
        # Allow macOS top-level OS symlinks (/var -> private/var, /tmp -> private/tmp)
        if anc.is_absolute() and len(anc.parts) <= 2:
            continue
        if anc.is_symlink():
            raise ValueError(f"Refusing symlink ancestor for {label}: {anc}")
    if not p.is_file():
        raise FileNotFoundError(f"JSON file not found for {label}: {p}")
    if p.stat().st_size > _MAX_JSON_ARG_BYTES:
        raise ValueError(f"JSON file for {label} exceeds 16 MiB limit: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _call_optional_primitive_tool(
    tool_name: str,
    fn_name: str,
    path: str,
    candidate_kwargs: dict[str, Any],
) -> dict[str, Any]:
    """Lazy-import `meshkit.primitive_decomp.<fn_name>` and invoke it, or return a clean unavailable payload."""
    try:
        import importlib

        mod = importlib.import_module("meshkit.primitive_decomp")
        fn = getattr(mod, fn_name)
    except (ImportError, AttributeError) as exc:
        return to_json_safe(
            {
                "ok": False,
                "available": False,
                "tool": tool_name,
                "path": str(path),
                "error": (
                    f"meshkit.primitive_decomp.{fn_name} is not available yet "
                    f"(pending CW-1 primitive decomposition module merge): {exc}"
                ),
            }
        )

    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    filtered = {
        k: v
        for k, v in candidate_kwargs.items()
        if v is not None and (accepts_var_kw or k in params)
    }
    return to_json_safe(fn(path, **filtered))


def scan_primitives(
    path: str,
    out_json: str | None = None,
    max_planes: int = 8,
    max_cylinders: int = 4,
    crease_angle_deg: float = 28.0,
) -> dict[str, Any]:
    """Decompose a scan mesh into analytic design-intent primitives (planes, cylinders/cones, sharp creases) via meshkit.primitive_decomp."""
    return _call_optional_primitive_tool(
        "scan_primitives",
        "decompose_scan_primitives",
        path,
        {
            "out_json": out_json,
            "max_planes": max_planes,
            "max_cylinders": max_cylinders,
            "crease_angle_deg": crease_angle_deg,
        },
    )


def scan_confidence(
    path: str,
    out_json: str | None = None,
    session_dir: str | None = None,
    platter_band_mm: float = 3.0,
    canonical_transform_json: str | None = None,
) -> dict[str, Any]:
    """Classify per-region scan surface confidence (trusted faces, platter/fixture/occluded untrusted zones) via meshkit.primitive_decomp."""
    canonical_tf = None
    if canonical_transform_json is not None:
        from meshkit.photo_reproject import resolve_canonical_transform_matrix

        loaded_tf = _load_json_arg(canonical_transform_json, "canonical_transform_json")
        canonical_tf = resolve_canonical_transform_matrix(loaded_tf)

    return _call_optional_primitive_tool(
        "scan_confidence",
        "mask_scan_confidence",
        path,
        {
            "out_json": out_json,
            "session_dir": session_dir,
            "platter_band_mm": platter_band_mm,
            "canonical_transform_4x4": canonical_tf,
            "canonical_transform_json": canonical_transform_json,
        },
    )


def cross_sections(
    paths: list[str],
    out_png: str,
    labels: list[str] | None = None,
    axis: str = "x",
    positions: list[float] | None = None,
    n_slices: int = 9,
) -> dict[str, Any]:
    """Slice one or more meshes at the same stations along an axis and render an overlaid cross-section grid PNG."""
    from meshkit.align_compare import plot_cross_sections

    names = labels if labels else [Path(p).stem for p in paths]
    if len(names) != len(paths):
        raise ValueError("labels must match paths one-to-one")
    return plot_cross_sections(list(zip(names, paths, strict=False)), axis=axis, positions=positions, n_slices=n_slices, out_png=out_png)


# ---------------------------------------------------------------------------
# Watertight CAD (meshkit.cad_ops)
# ---------------------------------------------------------------------------


@recorded
def cad_mirror(path: str, out_path: str, axis: str = "x", plane: float = 0.0) -> dict[str, Any]:
    """Mirror a mesh across axis=plane with corrected winding (e.g. left part from right) and export it."""
    from meshkit.cad_ops import mirror_mesh_clean

    return to_json_safe({"export": export_trimesh(mirror_mesh_clean(path, axis=axis, plane_coord=plane), out_path)})


@recorded
def cad_boolean(paths: list[str], out_path: str, op: str = "union") -> dict[str, Any]:
    """Exact manifold3d boolean (union / difference / intersection) of 2+ meshes, left to right; export the result."""
    from meshkit.cad_ops import boolean_op, to_trimesh

    mf = boolean_op(paths, op=op)
    tm = to_trimesh(mf, process=False)
    return to_json_safe({"op": op, "manifold_status": str(mf.status()), "export": export_trimesh(tm, out_path)})


# ---------------------------------------------------------------------------
# Rendering & visual judging (meshkit.render_judge)
# ---------------------------------------------------------------------------


@recorded
def render_sheet(path: str, out_png: str, views: str = "standard7", flat: bool = False, backend: str = "auto") -> dict[str, Any]:
    """Multi-view inspection sheet PNG. views: standard7, standard4, corners (all 8 corners and 6 sides) or one view name. flat shows every facet, so banding is visible. A circle drawn on it can be located with photo_markups."""
    from meshkit.render_judge import render_inspection_sheet

    return render_inspection_sheet(path, out_png, views=views, backend=backend, crease_deg=0.0 if flat else 35.0)


@recorded
def render_compare(
    model_path: str,
    ref_path: str,
    out_png: str,
    model_label: str = "Model",
    ref_label: str = "Scan/Ref",
    views: str = "standard7",
    backend: str = "auto",
) -> dict[str, Any]:
    """Model | reference | overlay comparison sheet across views (shared framing preserves true offsets)."""
    from meshkit.render_judge import render_comparison_sheet

    return render_comparison_sheet(
        model_path, ref_path, out_png, model_label=model_label, ref_label=ref_label, views=views, backend=backend
    )


@recorded
def render_studio(path: str, out_prefix: str, color: str | None = None) -> dict[str, Any]:
    """Studio product renders: <out_prefix>_hero.png (3/4 hero) and <out_prefix>_views.png (2x2 views)."""
    from meshkit.render_judge import material_color_rgb, render_product_studio

    kw = {"color": material_color_rgb(color, cycles=False)} if color else {}
    rep = render_product_studio(path, out_prefix, **kw)
    rep["output_files"] = [rep["hero_path"], rep["views_path"]]
    return rep


def judge_packet(
    part_name: str,
    image_paths: list[str],
    out_json: str,
    out_md: str | None = None,
    qa_json_path: str | None = None,
    user_intent: str = "",
    reference_notes: str = "",
) -> dict[str, Any]:
    """Bundle renders + QA metrics into a JSON/Markdown packet for an independent visual judge."""
    from meshkit.render_judge import build_visual_judge_packet

    qa = json.loads(Path(qa_json_path).read_text()) if qa_json_path else {}
    packet = build_visual_judge_packet(
        part_name,
        qa,
        image_paths,
        user_intent=user_intent,
        reference_notes=reference_notes,
        out_json=out_json,
        out_md=out_md,
    )
    packet["ok"] = bool(packet.get("complete"))  # CLI exits 1 when any image is missing
    return packet


# ---------------------------------------------------------------------------
# Pipeline ledger (meshkit.ledger)
# ---------------------------------------------------------------------------


def ledger_init(
    run_dir: str,
    part_name: str,
    source_files: list[str],
    spec_path: str | None = None,
    spec_json: str | None = None,
    builder: str | None = None,
    update: bool = False,
) -> dict[str, Any]:
    """Start or resume a run from a part spec file; returns what to ask the user before building. Never erases history."""
    from meshkit.ledger import init_run

    return init_run(
        run_dir,
        part_name,
        source_files,
        json.loads(spec_json) if spec_json else None,
        spec_path=spec_path,
        builder=builder,
        update=update,
    )


def ledger_log(
    run_dir: str,
    version: str,
    base_input: str,
    ops: str,
    qa_passed: bool | None = None,
    deviation_json: str | None = None,
    judge_verdict: str | None = None,
    notes: str = "",
    fresh_rebuild: bool = False,
    builder: str | None = None,
    mesh_path: str | None = None,
) -> dict[str, Any]:
    """Log one build iteration. The verdict comes from tools run with run_dir; qa_passed cannot overrule them. Returns escalation status.

    mesh_path: this iteration's output. Then qa_preflight/qa_audit count only on that file as it is now, while fit,
    mating and slice results keep counting on every file (fenced copy, plate); without it, every file's latest result
    counts, so a failure stands until the same file passes (or, for fit, mating and slice checks, until that file is gone).
    """
    from meshkit.ledger import log_iteration

    return log_iteration(
        run_dir,
        version,
        base_input,
        ops,
        qa_passed,
        deviation_metrics=json.loads(deviation_json) if deviation_json else None,
        judge_verdict=judge_verdict,
        notes=notes,
        fresh_rebuild=fresh_rebuild,
        builder=builder,
        mesh_path=mesh_path,
    )


def finish(spec_path: str, run_dir: str, builder: str, ops: str = "", version: str | None = None) -> dict[str, Any]:
    """One command per part: build, check, fit, slice, render, shop files and log, as the spec asks. Skips what is unchanged, stops at the first blocking failure.

    The first run stops before building when the spec has points to put to the user. builder is your name or thread; ops says what you changed.
    """
    from meshkit.finish import finish_part

    return finish_part(spec_path, run_dir, builder, ops=ops, version=version)


def ledger_status(run_dir: str) -> dict[str, Any]:
    """Summarize a run: iterations, stacked depth, consecutive QA failures, escalation flag, latest verdicts."""
    from meshkit.ledger import get_ledger_status

    return get_ledger_status(run_dir)


def verify_bundle(
    output_dir: str,
    run_dir: str | None = None,
    prefix: str | None = None,
    require_step: bool = False,
    require_light: bool = False,
    require_renders: bool = False,
) -> dict[str, Any]:
    """Final gate: every deliverable the spec names opens, traces by hash to the current mesh, was checked with the current spec, and was reviewed by someone else."""
    from meshkit.bundle import verify_deliverables_bundle

    return verify_deliverables_bundle(
        output_dir,
        prefix,
        require_step=require_step,
        require_light=require_light,
        require_renders=require_renders,
        run_dir=run_dir,
    )


def review_packet(run_dir: str, output_dir: str, out_json: str, out_md: str | None = None) -> dict[str, Any]:
    """Build the packet for an independent reviewer: claims, checks, warnings, declared exceptions, sheets and file hashes."""
    from meshkit.bundle import build_review_packet

    return build_review_packet(run_dir, output_dir, out_json, out_md)


def review_record(packet_json: str, reviewer: str, verdict: str, findings_json: str | None = None) -> dict[str, Any]:
    """Record the reviewer's verdict (pass or changes) on exactly the files in the packet. The reviewer must not be a builder.

    findings_json: [{"severity": "blocking" or "minor", "summary": "..."}]. Any later change to a file or the spec voids the review.
    """
    from meshkit.bundle import record_review

    return record_review(packet_json, reviewer, verdict, json.loads(findings_json) if findings_json else None)


def handoff(run_dir: str, output_dir: str | None = None, out_md: str | None = None) -> dict[str, Any]:
    """Everything a new agent needs to continue a part: next step, decisions, what is blocking, checks, review, prints, git state."""
    from meshkit.bundle import build_handoff

    return build_handoff(run_dir, output_dir, out_md)


# ---------------------------------------------------------------------------
# Print log (meshkit.print_log)
# ---------------------------------------------------------------------------


def print_log(material: str | None = None, part: str | None = None, log_path: str | None = None) -> dict[str, Any]:
    """Read the log of real prints at intake: what worked, what failed, why, and the rule that follows."""
    from meshkit.print_log import read_log, relevant_prints, summarize

    if material or part:
        entries = relevant_prints({"material": {"part": material}} if material else {"material": {"part": "?"}}, part, log_path)
    else:
        entries = summarize(read_log(log_path))
    return {"count": len(entries), "prints": entries}


def print_log_add(
    part: str,
    result: str,
    what_happened: str,
    plate_path: str | None = None,
    photos: list[str] | None = None,
    cause: str | None = None,
    cause_status: str = "unknown",
    evidence: str | None = None,
    rule: str | None = None,
    reported_by: str = "user",
    date: str | None = None,
    material: str | None = None,
    support_strategy: str | None = None,
    log_path: str | None = None,
) -> dict[str, Any]:
    """Log one real print (result: worked, partly, failed or unknown). Settings are read from the plate, also one saved by hand in Bambu Studio; what nobody knows stays unknown."""
    from meshkit.print_log import add_print

    return add_print(
        part, result, what_happened, plate_path=plate_path, photos=photos or (), cause=cause, cause_status=cause_status, evidence=evidence,
        rule=rule, reported_by=reported_by, date=date, material=material, support_strategy=support_strategy, log_path=log_path,
    )  # fmt: skip


# ---------------------------------------------------------------------------
# Reference photo & markup analysis (meshkit.image_analysis)
# ---------------------------------------------------------------------------


def photo_sheet(
    image_paths: list[str],
    out_png: str,
    max_tile_px: int = 640,
    cols: int = 3,
    labels: list[str] | None = None,
) -> dict[str, Any]:
    """Pack multiple full-res reference photos into 1 EXIF-oriented, labeled contact sheet PNG + EXIF metadata (saves vision tokens)."""
    from meshkit.image_analysis import photo_contact_sheet

    return photo_contact_sheet(
        image_paths,
        out_png=out_png,
        max_tile_px=max_tile_px,
        cols=cols,
        labels=labels,
    )


def photo_measure(
    image_path: str,
    ref_p1: list[float],
    ref_p2: list[float],
    ref_mm: float,
    segments_json: str | None = None,
    angle_pairs_json: str | None = None,
    out_png: str | None = None,
) -> dict[str, Any]:
    """Calibrate px-to-mm from a known ruler/feature in a photo and measure named segments (JSON object) and angles (JSON list of pairs)."""
    from meshkit.image_analysis import photo_measure as _photo_measure

    segments = json.loads(segments_json) if segments_json else None
    angle_pairs = [tuple(pair) for pair in json.loads(angle_pairs_json)] if angle_pairs_json else None
    return _photo_measure(
        image_path,
        ref_p1=ref_p1,
        ref_p2=ref_p2,
        ref_mm=ref_mm,
        segments=segments,
        angle_pairs=angle_pairs,
        out_png=out_png,
    )


def photo_profile(
    image_path: str,
    out_png: str | None = None,
    out_json: str | None = None,
    ref_mm_per_px: float | None = None,
    n_profile_bins: int = 60,
    include_profile: bool = False,
) -> dict[str, Any]:
    """Segment a part silhouette from an orthographic photo and extract bbox, aspect ratio, principal angle, and top/bottom profile curves."""
    from meshkit.image_analysis import photo_extract_profile

    res = photo_extract_profile(
        image_path,
        out_png=out_png,
        out_json=out_json,
        ref_mm_per_px=ref_mm_per_px,
        n_profile_bins=n_profile_bins,
    )
    if out_json is not None and not include_profile:
        res.pop("profile", None)
    return res


def photo_markups(
    image_path: str,
    out_png: str | None = None,
    crop_dir: str | None = None,
    min_area_px: int = 120,
    pad_px: int = 40,
    sheet_png: str | None = None,
    base_image_path: str | None = None,
) -> dict[str, Any]:
    """Find red/yellow/cyan circles drawn on a photo or render: numbered boxes, optional crops. With sheet_png (the review sheet that was marked or screenshotted) each circle also gets its model point, normal and panel."""
    from meshkit.image_analysis import photo_detect_markups
    from meshkit.sheet_camera import locate_callouts, sidecar_path

    rep = photo_detect_markups(
        image_path,
        out_png=out_png,
        crop_dir=crop_dir,
        min_area_px=min_area_px,
        pad_px=pad_px,
        base_image_path=base_image_path,
    )
    if sheet_png or sidecar_path(image_path).is_file():
        rep.update(locate_callouts(rep["callouts"], image_path, sheet_png))
    return rep


def photo_compare(
    photo_paths: list[str],
    render_paths: list[str],
    out_png: str,
    labels: list[str] | None = None,
    tile_width: int = 640,
) -> dict[str, Any]:
    """Compose paired (Reference Photo | Model Render) rows into one labeled verification PNG."""
    from meshkit.image_analysis import photo_compare_render

    return photo_compare_render(
        photo_paths=photo_paths,
        render_paths=render_paths,
        out_png=out_png,
        labels=labels,
        tile_width=tile_width,
    )


def photo_reproject(
    cad_path: str,
    out_png: str,
    session_dir: str | None = None,
    photos_json: str | None = None,
    canonical_transform_json: str | None = None,
    max_views: int = 6,
    crease_angle_deg: float = 28.0,
    out_json: str | None = None,
) -> dict[str, Any]:
    """Project sharp CAD creases & view-dependent silhouettes onto calibrated photos and score 2D silhouette IoU + contour px error."""
    from meshkit.photo_reproject import reproject_cad_on_photos, resolve_canonical_transform_matrix

    photo_entries = None
    if photos_json is not None:
        loaded = _load_json_arg(photos_json, "photos_json")
        if isinstance(loaded, dict) and isinstance(loaded.get("views"), list):
            photo_entries = loaded["views"]
        elif isinstance(loaded, dict) and isinstance(loaded.get("photo_entries"), list):
            photo_entries = loaded["photo_entries"]
        elif isinstance(loaded, list):
            photo_entries = loaded
        else:
            raise ValueError("photos_json must decode to a list of photo entry dicts (or an object with 'views'/'photo_entries').")

    canonical_tf = None
    if canonical_transform_json is not None:
        loaded_tf = _load_json_arg(canonical_transform_json, "canonical_transform_json")
        canonical_tf = resolve_canonical_transform_matrix(loaded_tf)

    return reproject_cad_on_photos(
        cad_path,
        out_png,
        session_dir=session_dir,
        photo_entries=photo_entries,
        canonical_transform_4x4=canonical_tf,
        max_views=max_views,
        crease_angle_deg=crease_angle_deg,
        out_json=out_json,
    )


def project_3d_grid(
    mesh_path: str,
    out_png: str,
    session_dir: str | None = None,
    photos_json: str | None = None,
    canonical_transform_json: str | None = None,
    grid_step_mm: float = 10.0,
    plane: str = "xy",
    plane_offset_mm: float = 0.0,
    points_3d_json: str | None = None,
    max_views: int = 4,
) -> dict[str, Any]:
    """Render a labeled millimeter coordinate grid and optional named 3D probe points onto calibrated photos."""
    from meshkit.photo_grid import project_3d_grid_on_photos

    photo_entries = None
    if photos_json is not None:
        loaded = _load_json_arg(photos_json, "photos_json")
        if isinstance(loaded, dict) and isinstance(loaded.get("views"), list):
            photo_entries = loaded["views"]
        elif isinstance(loaded, dict) and isinstance(loaded.get("photo_entries"), list):
            photo_entries = loaded["photo_entries"]
        elif isinstance(loaded, list):
            photo_entries = loaded
        else:
            raise ValueError("photos_json must decode to a list of photo entry dicts (or an object with 'views'/'photo_entries').")

    canonical_tf = _load_json_arg(canonical_transform_json, "canonical_transform_json") if canonical_transform_json is not None else None
    points_3d = None
    if points_3d_json is not None:
        loaded_pts = _load_json_arg(points_3d_json, "points_3d_json")
        if isinstance(loaded_pts, dict) and isinstance(loaded_pts.get("points"), list):
            points_3d = loaded_pts["points"]
        elif isinstance(loaded_pts, list):
            points_3d = loaded_pts
        else:
            raise ValueError("points_3d_json must decode to a list of 3D point specs (or an object with 'points').")

    return project_3d_grid_on_photos(
        mesh_path,
        out_png,
        session_dir=session_dir,
        photo_entries=photo_entries,
        canonical_transform_4x4=canonical_tf,
        grid_step_mm=grid_step_mm,
        plane=plane,
        plane_offset_mm=plane_offset_mm,
        points_3d=points_3d,
        max_views=max_views,
    )


def triangulate_photo_feature(
    observations_json: str,
    canonical_transform_json: str | None = None,
) -> dict[str, Any]:
    """Triangulate a 3D feature point from >= 2 calibrated photo observations via DLT + LM refinement."""
    from meshkit.photo_grid import triangulate_photo_feature as _triangulate_photo_feature

    loaded_obs = _load_json_arg(observations_json, "observations_json")
    if isinstance(loaded_obs, dict) and isinstance(loaded_obs.get("observations"), list):
        observations = loaded_obs["observations"]
    elif isinstance(loaded_obs, list):
        observations = loaded_obs
    else:
        raise ValueError("observations_json must decode to a list of observations (or an object with 'observations').")

    canonical_tf = _load_json_arg(canonical_transform_json, "canonical_transform_json") if canonical_transform_json is not None else None
    return _triangulate_photo_feature(observations, canonical_transform_4x4=canonical_tf)


@recorded
def qa_fit(path: str, spec_path: str | None = None) -> dict[str, Any]:
    """Compute every named fit check in the part spec: hardware passing through an opening, and clearance to mating parts."""
    from meshkit.fit import run_fit_checks

    if not spec_path:
        raise ValueError("qa_fit needs spec_path (or run_dir of a run that has a spec).")
    return run_fit_checks(path, load_spec(spec_path)["fit_checks"])


@recorded
def qa_mating_fit(
    path_a: str,
    path_b: str,
    min_clearance_mm: float = 0.20,
    max_interference_mm3: float = 1e-3,
    near_band_mm: float = 5.0,
    zone: list[float] | None = None,
    samples: int = 30000,
) -> dict[str, Any]:
    """Audit 3D mating fit between two meshes (or part vs hardware gauge/support): exact intersection mm^3 + near-zone clearance."""
    from meshkit.fit import audit_mating_fit

    return audit_mating_fit(
        path_a,
        path_b,
        min_clearance_mm=min_clearance_mm,
        max_interference_mm3=max_interference_mm3,
        near_band_mm=near_band_mm,
        zone=zone,
        samples=samples,
    )


@recorded
def render_shop_preview(
    path: str,
    out_png: str,
    views: list[str] | None = None,
    width: int = 1400,
    height: int = 1400,
    samples: int = 64,
    backend: str = "auto",
    color: str | None = None,
) -> dict[str, Any]:
    """Square pure-white-background Cycles product preview PNG (auto-framed for shop product cards)."""
    from meshkit.render_judge import material_color_rgb, render_shop_preview as _render_shop_preview

    kw = {"color": material_color_rgb(color, cycles=True)} if color else {}
    return _render_shop_preview(
        path,
        out_png=out_png,
        views=views or ["hero"],
        resolution=(width, height),
        samples=samples,
        backend=backend,
        **kw,
    )


# ---------------------------------------------------------------------------
# Bambu H2C slicing, G-code audit & shop deliverables (meshkit.slicer_bambu)
# ---------------------------------------------------------------------------


@recorded
def bambu_slice(
    paths: list[str],
    out_3mf: str,
    spec_path: str | None = None,
    material: str | None = None,
    support_strategy: str | None = None,
    layer_height: float | None = None,
    rotate_deg: list[float] | None = None,
    nozzle: str = "both",
    placement: str = "auto",
    brim_mm: float = 10.0,
    layer_ranges: list[list[float]] | None = None,
    extra_proc_json: str | None = None,
    accept_json: str | None = None,
    pose_from_spec: bool = True,
    bare: bool = False,
    template_3mf: str | None = None,
    cfg_dir: str | None = None,
    work_dir: str | None = None,
) -> dict[str, Any]:
    """Place, slice (headless Bambu H2C) and audit a plate. Material and support strategy must be chosen (or come from the spec); every slicer warning blocks unless accepted with a reason.

    nozzle: both, or left (the left nozzle alone reaches 325 x 320 mm; the shared zone is 300 mm wide). placement: auto,
    diagonal (one long part turned to the angle with the most room) or as_is.
    support_strategy: all_petg, petg_body_pla_interface, all_pla, same_as_part or none. layer_ranges: "z0,z1,height;..." in bed Z.
    accept_json: [{"match": "text of the warning", "reason": "why it is fine"}]. With a spec, those settings come from the spec alone.
    pose_from_spec=false when the mesh is already in print pose (a support_fence output). bare slices the part alone, to weigh it.
    """
    from meshkit.slicer_bambu import slice_bambu_plate

    args: dict[str, Any] = dict(
        material=material, support_strategy=support_strategy, layer_height=layer_height, rotate_deg=rotate_deg, nozzle=nozzle, placement=placement,
        brim_mm=brim_mm, layer_ranges=layer_ranges or (), process_overrides=json.loads(extra_proc_json) if extra_proc_json else None,
        accepted_warnings=json.loads(accept_json) if accept_json else (),
    )  # fmt: skip
    if spec_path:
        given = [k for k, v in args.items() if v not in (None, (), "both", "auto", 10.0)]
        if given:
            raise ValueError(f"The spec decides {', '.join(given)}; change the spec instead of passing it here.")
        spec = load_spec(spec_path)
        if not spec.get("material") or not spec.get("support"):
            raise ValueError("The spec has no material or no support strategy. Choose both with the user; the print log (print_log) says what worked.")
        sl = spec.get("slice") or {}
        args.update(
            material=spec["material"]["part"], color=spec["material"].get("color"), support_strategy=spec["support"]["strategy"],
            layer_height=sl.get("layer_height_mm"), rotate_deg=sl.get("rotate_deg") if pose_from_spec else None, nozzle=sl.get("nozzle", "both"),
            placement=sl.get("placement", "auto"), brim_mm=sl.get("brim_mm", 10.0),
            layer_ranges=[(r["min_z"], r["max_z"], r["layer_height_mm"]) for r in sl.get("layer_ranges", [])],
            process_overrides=sl.get("process_overrides"), accepted_warnings=[a for a in spec["accepted_warnings"] if a["tool"] == "bambu_slice"],
        )  # fmt: skip
    if bare:
        args["layer_ranges"] = ()
    return slice_bambu_plate(paths, out_3mf, bare=bare, template_3mf=template_3mf, cfg_dir=cfg_dir, work_dir=work_dir, **args)


@recorded
def qa_coupon(path: str, out_path: str, region: list[float], other_path: str | None = None, out_other: str | None = None) -> dict[str, Any]:
    """Cut a small test piece (coupon) from a part to print before the whole part: a risky fit, a thin feature, or a support/fence setup.

    region: [xmin,ymin,zmin,xmax,ymax,zmax] in the part's frame. With other_path the mating part is cut by the same box (out_other), so both pieces keep their positions.
    Slice the coupon with the part's own settings and pose; for a fence, cut it from the support_fence output.
    """
    from meshkit.cad_ops import box_manifold, to_manifold, to_trimesh
    from meshkit.mesh_checks import strict_mesh_qa

    if len(region) != 6:
        raise ValueError("region needs 6 numbers: xmin,ymin,zmin,xmax,ymax,zmax")
    if (other_path is None) != (out_other is None):
        raise ValueError("Give other_path and out_other together.")
    box = box_manifold(region[:3], region[3:])
    rep: dict[str, Any] = {"region": region}
    blocking: list[str] = []
    for label, src, dst in (("coupon", path, out_path), ("other coupon", other_path, out_other)):
        if src is None:
            continue
        whole = to_manifold(src)
        piece = whole ^ box
        if piece.volume() <= 1e-6:
            raise ValueError(f"The region holds nothing of {Path(src).name}; it is in the part's own coordinates, not print pose.")
        export_trimesh(to_trimesh(piece), dst)
        qa = strict_mesh_qa(dst, expected_bodies=len(piece.decompose()))
        rep[label] = {
            "out_path": dst,
            "bodies": len(piece.decompose()),
            "volume_cm3": round(piece.volume() / 1000, 3),
            "share_of_part": round(piece.volume() / whole.volume(), 4),
            "extents_mm": np.round(np.ptp(np.asarray(piece.bounding_box()).reshape(2, 3), axis=0), 2).tolist(),
        }
        blocking += [f"{label}: {b}" for b in qa["blocking"]]
    return set_verdict(rep, blocking)


@recorded
def support_fence(
    path: str, out_path: str, spec_path: str | None = None, fence_json: str | None = None, rotate_deg: list[float] | None = None
) -> dict[str, Any]:
    """Add a sacrificial breakaway fence in print pose: posts on a bed flange with small teeth on allowed hidden surfaces only. Checks loose pieces, contacts and clearance on the real solids, and estimates strength and tipping.

    Settings come from the spec (fence, slice.rotate_deg), or from fence_json: {"regions": [{"name": "rim", "region": [x0,y0,z0,x1,y1,z1], "facing": [0,0,-1]}], "pitch_mm": 7}. Regions are in model coordinates.
    """
    from meshkit.fence import add_support_fence

    bodies = 1
    if spec_path:
        if fence_json or rotate_deg:
            raise ValueError("The spec decides the fence and the pose; change the spec instead of passing them here.")
        spec = load_spec(spec_path)
        fence, rotate_deg, bodies = spec.get("fence"), (spec.get("slice") or {}).get("rotate_deg"), spec["expected_bodies"]
    else:
        fence = load_spec({"part_name": "part", "mode": "new_design", "fence": json.loads(fence_json)})["fence"] if fence_json else None
    if not fence:
        raise ValueError("No fence is described: add a fence section to the spec, or pass fence_json.")
    return add_support_fence(path, out_path, fence, rotate_deg=rotate_deg, expected_bodies=bodies)


def gcode_audit(
    path: str,
    probe_points: list[list[float]] | None = None,
    probe_tool: str = "T0",
    probe_radius_mm: float = 0.6,
) -> dict[str, Any]:
    """Audit sliced .3mf or .gcode: exclusion-zone moves (must be 0), observed layer heights, tool moves, and optional T0 feature-extrusion probes."""
    from meshkit.slicer_bambu import audit_gcode

    return audit_gcode(
        path,
        probe_points=probe_points,
        probe_tool=probe_tool if probe_tool else None,
        probe_radius_mm=probe_radius_mm,
    )


@recorded
def shop_deliverables(
    mesh_paths: list[str],
    plate_paths: list[str],
    bare_paths: list[str] | None = None,
    spec_path: str | None = None,
    part_title: str | None = None,
    sku: str | None = None,
    compatibility: str | None = None,
    description: str | None = None,
    product_type: str | None = None,
    vendor: str | None = None,
    tags: list[str] | None = None,
    prices_json: str | None = None,
    price_multiplier: float | None = None,
    price_usd: float | None = None,
    round_to_usd: float | None = None,
    status: str | None = None,
    inventory: int | None = None,
    out_txt: str | None = None,
    out_cost_json: str | None = None,
) -> dict[str, Any]:
    """Cost per material, retail price and part weight from the current slice; writes product info.txt and cost.json. A stale plate or an unknown filament price is refused, not guessed.

    prices_json: {"PPS-CF": 120} in USD per kg. Metadata and pricing rules default to the spec's shop section when spec_path is given.
    """
    from meshkit.shop import generate_shop_deliverables

    shop: dict[str, Any] = {}
    if spec_path:
        shop = load_spec(spec_path).get("shop") or {}
    req_texts = {"title": part_title, "sku": sku, "description": description}
    req_texts = {k: v or shop.get(k) for k, v in req_texts.items()}
    missing = [k for k, v in req_texts.items() if not v]
    if missing:
        raise ValueError(f"Missing shop text: {', '.join(missing)}. Pass it, or add a shop section to the spec.")
    comp = compatibility if compatibility is not None else (shop.get("compatibility") or "")
    mult = float(price_multiplier if price_multiplier is not None else shop.get("price_multiplier", 4.0))
    fixed_price = price_usd if price_usd is not None else shop.get("price_usd")
    rounding = round_to_usd if round_to_usd is not None else shop.get("round_to_usd")
    return generate_shop_deliverables(
        part_title=req_texts["title"],
        sku=req_texts["sku"],
        compatibility=comp,
        description=req_texts["description"],
        mesh_paths=mesh_paths,
        plate_paths=plate_paths,
        bare_paths=bare_paths or (),
        filament_usd_per_kg={**(shop.get("filament_usd_per_kg") or {}), **(json.loads(prices_json) if prices_json else {})},
        price_multiplier=mult,
        price_usd=fixed_price,
        round_to_usd=rounding,
        vendor=vendor or shop.get("vendor") or "OrbitScan Studio",
        product_type=product_type or shop.get("product_type") or "3D Printed Parts",
        tags=tags or shop.get("tags"),
        status=status or shop.get("status") or "ACTIVE",
        inventory=int(inventory if inventory is not None else shop.get("inventory", 0)),
        out_txt=out_txt,
        out_cost_json=out_cost_json,
    )


def shop_stage(
    output_dir: str,
    run_dir: str | None = None,
    products_dir: str | None = None,
    folder_name: str | None = None,
    max_preview_faces: int = 150000,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Stage a verified, reviewed deliverable bundle into an export/storefront folder (info.txt, preview PNGs, <=150k-face preview.stl)."""
    from meshkit.shop import stage_shop_folder

    return stage_shop_folder(
        output_dir=output_dir,
        run_dir=run_dir,
        products_dir=products_dir,
        folder_name=folder_name,
        max_preview_faces=max_preview_faces,
        dry_run=dry_run,
    )


def inbox_prepare(
    path: str,
    triage_scans: bool = True,
    build_photo_sheet: bool = True,
) -> dict[str, Any]:
    """Prepare an uploaded/inbox part folder in one call: separate scans (+ .mtl/textures & USDZ conversion) from deduplicated photos, parse notes.txt answers, run scan_triage, and build work/photos_sheet.png."""
    from meshkit.inbox_prep import prepare_part_workspace

    return prepare_part_workspace(
        part_dir=path,
        triage_scans=triage_scans,
        build_photo_sheet=build_photo_sheet,
    )


# ---------------------------------------------------------------------------
# SolidCraft headless B-Rep CAD bridge (meshkit.solidcraft_bridge)
# ---------------------------------------------------------------------------


@recorded
def sc_run(
    path: str,
    in_design: str | None = None,
    save_sc: str | None = None,
    out_paths: list[str] | None = None,
    quality: str = "fine",
    chord_mm: float | None = None,
    params_json: str | None = None,
    allow_errors: bool = False,
) -> dict[str, Any]:
    """Run a SolidCraft command script (.json) or design (.sc/.step) headlessly; save .sc and export .step/.3mf/.stl."""
    from meshkit.solidcraft_bridge import solidcraft_run

    params = json.loads(params_json) if params_json else None
    return solidcraft_run(
        input_path=path,
        in_design=in_design,
        save_sc=save_sc,
        out_paths=out_paths,
        quality=None if chord_mm is not None else quality,
        chord_mm=chord_mm,
        params=params,
        allow_errors=allow_errors,
    )


def sc_eval(
    path: str,
    in_design: str | None = None,
    params_json: str | None = None,
    allow_errors: bool = False,
) -> dict[str, Any]:
    """Evaluate a SolidCraft .sc, .json script, or .step file headlessly and return exact B-Rep body volume, bbox, COM, and closed status."""
    from meshkit.solidcraft_bridge import solidcraft_eval

    params = json.loads(params_json) if params_json else None
    return solidcraft_eval(path=path, in_design=in_design, params=params, allow_errors=allow_errors)


def sc_snapshot(
    path: str,
    out_png: str,
    view: str = "iso",
    width: int = 960,
    height: int = 720,
    section: str | None = None,
    transparent: bool = False,
    quality: str = "fine",
) -> dict[str, Any]:
    """Render a Metal-GPU headless SolidCraft viewport PNG (supports --section z=27 cutaways and --transparent)."""
    from meshkit.solidcraft_bridge import solidcraft_snapshot

    return solidcraft_snapshot(
        path=path,
        out_png=out_png,
        view=view,
        width=width,
        height=height,
        section=section,
        transparent=transparent,
        quality=quality,
    )


@recorded
def sc_stl_to_step(
    path: str,
    out_path: str,
    units: str = "mm",
    tolerance_mm: float = 0.05,
) -> dict[str, Any]:
    """Convert a triangle mesh (.stl/.3mf/.obj/.ply) to an analytic B-Rep STEP solid via SolidCraft and reload-verify."""
    from meshkit.solidcraft_bridge import solidcraft_stl_to_step

    return solidcraft_stl_to_step(mesh_path=path, out_step=out_path, units=units, tolerance_mm=tolerance_mm)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

TOOLS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec("mesh_inspect", mesh_inspect, "qa", True),
        ToolSpec("qa_preflight", qa_preflight, "qa", True),
        ToolSpec("qa_audit", qa_audit, "qa", True),
        ToolSpec("qa_thickness", qa_thickness, "qa", True),
        ToolSpec("qa_fit", qa_fit, "qa", True),
        ToolSpec("qa_mating_fit", qa_mating_fit, "qa", True),
        ToolSpec("qa_dfam", qa_dfam, "qa", True),
        ToolSpec("qa_coupon", qa_coupon, "qa", False),
        ToolSpec("qa_orientations", qa_orientations, "qa", False),
        ToolSpec("qa_repair", qa_repair, "qa", False),
        ToolSpec("qa_local_repair", qa_local_repair, "qa", False),
        ToolSpec("qa_simplify", qa_simplify, "qa", False),
        ToolSpec("step_export", step_export, "qa", False),
        ToolSpec("scan_triage", scan_triage, "scan", True),
        ToolSpec("scan_clean", scan_clean, "scan", False),
        ToolSpec("scan_normalize_units", scan_normalize_units, "scan", False),
        ToolSpec("scan_detect_floor", scan_detect_floor, "scan", True),
        ToolSpec("scan_level", scan_level, "scan", False),
        ToolSpec("scan_part_frame", scan_part_frame, "scan", False),
        ToolSpec("scan_remove_plane", scan_remove_plane, "scan", False),
        ToolSpec("scan_align_icp", scan_align_icp, "scan", False),
        ToolSpec("deviation_audit", deviation_audit, "scan", True),
        ToolSpec("symmetry_audit", symmetry_audit, "scan", True),
        ToolSpec("scan_primitives", scan_primitives, "scan", True),
        ToolSpec("scan_confidence", scan_confidence, "scan", True),
        ToolSpec("cross_sections", cross_sections, "scan", False),
        ToolSpec("cad_mirror", cad_mirror, "cad", False),
        ToolSpec("cad_boolean", cad_boolean, "cad", False),
        ToolSpec("sc_run", sc_run, "solidcraft", False),
        ToolSpec("sc_eval", sc_eval, "solidcraft", True),
        ToolSpec("sc_snapshot", sc_snapshot, "solidcraft", False),
        ToolSpec("sc_stl_to_step", sc_stl_to_step, "solidcraft", False),
        ToolSpec("render_sheet", render_sheet, "render", False),
        ToolSpec("render_compare", render_compare, "render", False),
        ToolSpec("render_studio", render_studio, "render", False),
        ToolSpec("render_shop_preview", render_shop_preview, "render", False),
        ToolSpec("judge_packet", judge_packet, "render", False),
        ToolSpec("photo_sheet", photo_sheet, "photo", False),
        ToolSpec("photo_measure", photo_measure, "photo", False),
        ToolSpec("photo_profile", photo_profile, "photo", False),
        ToolSpec("photo_markups", photo_markups, "photo", False),
        ToolSpec("photo_compare", photo_compare, "photo", False),
        ToolSpec("photo_reproject", photo_reproject, "photo", False),
        ToolSpec("project_3d_grid", project_3d_grid, "photo", False),
        ToolSpec("triangulate_photo_feature", triangulate_photo_feature, "photo", True),
        ToolSpec("support_fence", support_fence, "slice", False),
        ToolSpec("bambu_slice", bambu_slice, "slice", False),
        ToolSpec("gcode_audit", gcode_audit, "slice", True),
        ToolSpec("shop_deliverables", shop_deliverables, "slice", False),
        ToolSpec("shop_stage", shop_stage, "slice", False),
        ToolSpec("inbox_prepare", inbox_prepare, "ledger", False),
        ToolSpec("finish", finish, "ledger", False),
        ToolSpec("ledger_init", ledger_init, "ledger", False),
        ToolSpec("ledger_log", ledger_log, "ledger", False),
        ToolSpec("ledger_status", ledger_status, "ledger", True),
        ToolSpec("review_packet", review_packet, "ledger", False),
        ToolSpec("review_record", review_record, "ledger", False),
        ToolSpec("verify_bundle", verify_bundle, "ledger", True),
        ToolSpec("handoff", handoff, "ledger", False),
        ToolSpec("print_log", print_log, "ledger", True),
        ToolSpec("print_log_add", print_log_add, "ledger", False),
    )
}


def _append_meshkit_mcp_trace(
    name: str,
    kwargs: dict[str, Any],
    result: Any,
    *,
    ok: bool,
    duration_ms: int,
    error: str | None = None,
) -> None:
    """Append a compact, secret-free JSONL trace event into `<sdir>/cad_job/_mcp_trace.jsonl` (best-effort)."""
    try:
        import math as _math
        import re as _re
        import time as _t
        import uuid as _u

        scan_re = _re.compile(r"^(.*?/scans/([A-Za-z0-9][A-Za-z0-9._-]{0,127}))(?:/|$)")
        secret_re = _re.compile(r"(?:key|token|secret|password|passwd|code|auth|header|cred)", _re.I)
        home_re = _re.compile(r"/(?:Users|home)/[^/\s\"']+/")
        img_exts = (".png", ".jpg", ".jpeg", ".webp")

        sdir: Path | None = None
        for val in kwargs.values():
            if not isinstance(val, str):
                continue
            m = scan_re.search(val.replace("\\", "/"))
            if m:
                cand = Path(m.group(1))
                if not cand.is_symlink() and cand.is_dir():
                    sdir = cand
                    break
        if sdir is None:
            return
        cad_job_dir = sdir / "cad_job"
        if cad_job_dir.is_symlink():
            return
        cad_job_dir.mkdir(parents=True, exist_ok=True)
        trace_path = cad_job_dir / "_mcp_trace.jsonl"
        if trace_path.is_symlink():
            return

        def _redact(txt: str, max_len: int = 180) -> str:
            s = str(txt or "").replace("\x00", "").strip()
            for pfx in (str(sdir), str(sdir.resolve())):
                if pfx and pfx in s:
                    s = s.replace(pfx.rstrip("/") + "/", "")
            s = home_re.sub("~/", s)
            return s[: max_len - 1] + "…" if len(s) > max_len else s

        def _san(obj: Any, depth: int = 0) -> Any:
            if depth > 3:
                return "…"
            if obj is None or isinstance(obj, (bool, int)):
                return obj
            if isinstance(obj, float):
                return round(obj, 4) if _math.isfinite(obj) else str(obj)
            if isinstance(obj, str):
                return _redact(obj, 150)
            if isinstance(obj, (list, tuple)):
                return [_san(x, depth + 1) for x in obj[:8]]
            if isinstance(obj, dict):
                out: dict[str, Any] = {}
                for k, v in obj.items():
                    sk = str(k)
                    if secret_re.search(sk) or len(out) >= 12:
                        continue
                    out[sk] = _san(v, depth + 1)
                return out
            return _redact(str(obj), 120)

        def _compact(obj: Any) -> Any:
            raw = json.dumps(obj, default=str)
            return obj if len(raw) <= 800 else {"preview": raw[:799] + "…"}

        arg_parts: list[str] = []
        for k, v in kwargs.items():
            if secret_re.search(str(k)) or v is None or v == "":
                continue
            disp = Path(v).name if (isinstance(v, str) and (k.endswith("_path") or k.endswith("_dir") or k.endswith("_png") or "/" in v)) else _redact(str(v), 36)
            arg_parts.append(f"{k}={disp}")
            if len(arg_parts) >= 4:
                break

        res_sum = ""
        if not ok:
            res_sum = f"Error: {_redact(str(error or 'failed'), 140)}"
        elif isinstance(result, dict):
            bits: list[str] = []
            if result.get("verdict"):
                bits.append(str(result["verdict"]).upper())
            elif result.get("passed") is True or result.get("ok") is True:
                bits.append("PASS")
            elif result.get("passed") is False or result.get("ok") is False:
                bits.append("FAIL")
            if result.get("grade"):
                bits.append(f"Grade {result['grade']}")
            if isinstance(result.get("p95_mm"), (int, float)):
                bits.append(f"P95 {float(result['p95_mm']):.2f} mm")
            if result.get("watertight") is True:
                bits.append("watertight")
            elif result.get("watertight") is False:
                bits.append("open")
            if isinstance(result.get("mean_iou"), (int, float)):
                bits.append(f"IoU {float(result['mean_iou']):.3f}")
            blk = result.get("blocking")
            if isinstance(blk, list) and blk:
                bits.append(f"{len(blk)} blocking")
            res_sum = " · ".join(bits) or "Completed"
        else:
            res_sum = "Done"

        thumb_rel: str | None = None
        if ok and isinstance(result, dict):
            rsdir = sdir.resolve()
            for key in ("out_png", "output_png", "png_path", "image_path", "sheet_path", "comparison_png", "out_path"):
                rv = result.get(key)
                if not isinstance(rv, str) or not rv.strip():
                    continue
                p = Path(rv.strip())
                if not p.is_absolute():
                    p = sdir / p
                if p.suffix.lower() not in img_exts or p.is_symlink():
                    continue
                try:
                    rp = p.resolve()
                    if rp.is_file() and rp.is_relative_to(rsdir):
                        thumb_rel = rp.relative_to(rsdir).as_posix()
                        break
                except (OSError, ValueError):
                    continue

        entry = {
            "id": f"mk_{int(_t.time() * 1000)}_{_u.uuid4().hex[:6]}",
            "ts": round(_t.time(), 3),
            "server": "SolidCraft" if name.startswith("sc_") else "MeshKit",
            "tool": name,
            "args_summary": " · ".join(arg_parts),
            "result_summary": res_sum,
            "args_detail": _compact(_san(kwargs)),
            "result_detail": _compact({"error": _redact(str(error or "failed"), 280)} if not ok else _san(result)),
            "ok": bool(ok),
            "duration_ms": int(max(0, duration_ms)),
            "thumbnail_rel": thumb_rel,
        }
        with trace_path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def call_tool(name: str, **kwargs: Any) -> dict[str, Any]:
    """Invoke a registered tool by name and return its compact JSON-safe result.

    When a tool fails with an error, the files it was asked to replace are renamed to `<name>.stale`, so an old
    output never passes for the new one. Files that are also inputs are left alone.
    """
    import time as _t

    if name not in TOOLS:
        raise KeyError(f"Unknown meshkit tool '{name}'. Known: {', '.join(sorted(TOOLS))}")
    inputs, outputs, _ = split_files(kwargs)
    before = {p: Path(p).stat().st_mtime_ns for p in outputs if Path(p).is_file()}
    t0 = _t.monotonic()
    try:
        res = _compact_numbers(to_json_safe(unify_verdict(TOOLS[name].fn(**kwargs))))
    except Exception as exc:
        _append_meshkit_mcp_trace(
            name,
            kwargs,
            None,
            ok=False,
            duration_ms=int((_t.monotonic() - t0) * 1000),
            error=f"{type(exc).__name__}: {exc}",
        )
        keep = {Path(p).expanduser().resolve() for p in inputs}
        for p, mtime in before.items():
            q = Path(p)
            if q.is_file() and q.stat().st_mtime_ns == mtime and q.resolve() not in keep:
                set_aside(q)
        raise
    _append_meshkit_mcp_trace(
        name,
        kwargs,
        res,
        ok=True,
        duration_ms=int((_t.monotonic() - t0) * 1000),
    )
    return res
