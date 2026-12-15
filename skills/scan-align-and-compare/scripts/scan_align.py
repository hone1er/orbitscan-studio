#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI for scan unit normalization, floor detection, leveling, trimmed ICP, deviation audits, cross-sections, and polynomial surface fitting."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any


def _ensure_meshkit_env() -> None:
    """Ensure `meshkit` and its scientific dependencies are importable, re-execing into the project venv if needed."""
    script_path = Path(__file__).resolve()
    candidates = [script_path.parents[4], Path.cwd()]  # scripts -> skill -> skills -> .agents -> repo root
    for root in candidates:
        src_dir = root / "tools" / "meshkit" / "src"
        venv_py = root / "tools" / "meshkit" / ".venv" / "bin" / "python"
        if src_dir.is_dir():
            if str(src_dir) not in sys.path:
                sys.path.insert(0, str(src_dir))
            try:
                import meshkit  # noqa: F401
                import trimesh  # noqa: F401
                return
            except ImportError:
                if venv_py.is_file() and os.path.realpath(sys.executable) != os.path.realpath(str(venv_py)):
                    os.execv(str(venv_py), [str(venv_py), str(script_path), *sys.argv[1:]])


_ensure_meshkit_env()

from meshkit.align_compare import (  # noqa: E402
    align_trimmed_icp,
    detect_scan_floor_artifacts,
    level_and_orient_scan,
    normalize_scan_units,
    plot_cross_sections,
    raycast_surface_and_fit_poly,
    surface_deviation_audit,
    symmetry_deviation_audit,
)
from meshkit.io_utils import export_trimesh, inspect_mesh_summary, to_json_safe  # noqa: E402


def _parse_edit_zone(spec: str) -> tuple[list[float], list[float]]:
    parts = [float(x.strip()) for x in spec.split(",")]
    if len(parts) != 6:
        raise argparse.ArgumentTypeError(
            f"Expected 6 comma-separated floats 'xmin,ymin,zmin,xmax,ymax,zmax', got {spec!r}"
        )
    return parts[:3], parts[3:]


def _parse_circle(spec: str) -> tuple[float, float, float]:
    parts = [float(x.strip()) for x in spec.split(",")]
    if len(parts) != 3:
        raise argparse.ArgumentTypeError(
            f"Expected 3 comma-separated floats 'cu,cv,radius', got {spec!r}"
        )
    return (parts[0], parts[1], parts[2])


def _parse_labeled_mesh(spec: str) -> tuple[str, str]:
    if "=" in spec:
        label, path = spec.split("=", 1)
        return label.strip(), path.strip()
    p = Path(spec)
    return p.stem, spec


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    safe = to_json_safe(payload)
    if as_json:
        print(json.dumps(safe, indent=2))
    else:
        for k, v in safe.items():
            if isinstance(v, (dict, list)):
                print(f"{k}: {json.dumps(v)}")
            else:
                print(f"{k}: {v}")


def _cmd_inspect(args: argparse.Namespace) -> int:
    summary = inspect_mesh_summary(args.mesh)
    norm_mesh, applied_scale, reason = normalize_scan_units(
        args.mesh,
        scale=args.scale,
        auto=not args.no_auto_scale,
    )
    # Run floor detection on path directly if scale==1.0 (preserves companion texture check),
    # otherwise on the normalized mesh (and fall back to raw texture check note if needed).
    floor_target: Any = args.mesh if applied_scale == 1.0 else norm_mesh
    floor_report = detect_scan_floor_artifacts(
        floor_target,
        z_band_mm=args.z_band_mm,
        normal_z_min=args.normal_z_min,
    )
    payload = {
        "summary": summary,
        "unit_normalization": {
            "applied_scale": applied_scale,
            "reason": reason,
            "normalized_extents_mm": norm_mesh.extents.tolist(),
        },
        "floor_artifacts": floor_report,
    }
    _emit(payload, args.json)
    return 0


def _cmd_level(args: argparse.Namespace) -> int:
    norm_mesh, applied_scale, reason = normalize_scan_units(
        args.mesh,
        scale=args.scale,
        auto=not args.no_auto_scale,
    )
    leveled, _, report = level_and_orient_scan(
        norm_mesh,
        bottom_band_mm=args.bottom_band_mm,
        bottom_normal_cos=args.bottom_normal_cos,
        align_symmetry_x=not args.no_symmetry_x,
        set_z_zero=not args.no_z_zero,
    )
    payload: dict[str, Any] = {
        "unit_normalization": {"applied_scale": applied_scale, "reason": reason},
        "leveling": report,
    }
    if args.out:
        payload["export"] = export_trimesh(leveled, args.out)
    _emit(payload, args.json)
    return 0


def _cmd_icp(args: argparse.Namespace) -> int:
    z_range = tuple(args.z_range) if args.z_range is not None else None
    res = align_trimmed_icp(
        args.source,
        args.target,
        trim_quantile=args.trim_quantile,
        max_abs_normal_z=args.max_abs_normal_z,
        z_range=z_range,
        normal_cos_min=args.normal_cos_min,
        allow_scale=args.allow_scale,
        samples=args.samples,
        max_iter=args.max_iter,
        seed=args.seed,
    )
    aligned_mesh = res.pop("aligned_mesh")
    if args.out:
        res["export"] = export_trimesh(aligned_mesh, args.out)
    _emit(res, args.json)
    return 0


def _cmd_deviation(args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {}
    if args.mesh_b is not None:
        edit_zones = [_parse_edit_zone(z) for z in args.edit_zone] if args.edit_zone else None
        payload["surface_deviation"] = surface_deviation_audit(
            args.mesh_a,
            args.mesh_b,
            edit_zones=edit_zones,
            samples=args.samples,
            f1_tau_mm=args.f1_tau_mm,
            seed=args.seed,
        )
    if args.symmetry_axis is not None or args.mesh_b is None:
        sym_axis = args.symmetry_axis or "x"
        payload["symmetry_deviation"] = symmetry_deviation_audit(
            args.mesh_a,
            axis=sym_axis,
            plane=args.symmetry_plane,
            samples=args.samples,
            seed=args.seed,
        )
    _emit(payload, args.json)
    return 0


def _cmd_sections(args: argparse.Namespace) -> int:
    labeled: list[tuple[str, str]] = []
    for item in args.mesh or []:
        labeled.append(_parse_labeled_mesh(item))
    for item in args.meshes or []:
        labeled.append(_parse_labeled_mesh(item))
    if not labeled:
        raise SystemExit("Provide at least one mesh via positional args or --mesh LABEL=PATH.")

    positions = None
    if args.positions is not None:
        positions = [float(x.strip()) for x in args.positions.split(",") if x.strip()]

    report = plot_cross_sections(
        labeled,
        axis=args.axis,
        positions=positions,
        n_slices=args.n_slices,
        out_png=args.out_png,
        out_json=args.out_json,
    )
    _emit(report, args.json)
    return 0


def _cmd_fit_surface(args: argparse.Namespace) -> int:
    circles = [_parse_circle(c) for c in (args.exclude_circle or [])]
    report = raycast_surface_and_fit_poly(
        args.scan,
        ref_mesh=args.ref,
        axis=args.axis,
        direction=args.direction,
        degree=args.degree,
        erode_mm=args.erode_mm,
        exclude_circles=circles,
        z_min_valid=args.z_min_valid,
        grid_step_mm=args.grid_step_mm,
        out_plot_png=args.out_plot,
    )
    if args.out_json:
        out_p = Path(args.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(to_json_safe(report), indent=2), encoding="utf-8")
    _emit(report, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scan_align.py",
        description="Deterministic 3D scan alignment, leveling, deviation auditing, cross-sections, and surface fitting.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # inspect
    p_ins = sub.add_parser("inspect", help="Inspect mesh units, topology, companions, and floor scan artifacts.")
    p_ins.add_argument("mesh", help="Path to input mesh (.obj, .stl, .3mf, .ply, .glb).")
    p_ins.add_argument("--scale", type=float, default=None, help="Explicit scale factor (overrides auto m->mm).")
    p_ins.add_argument("--no-auto-scale", action="store_true", help="Disable automatic m->mm unit scaling.")
    p_ins.add_argument("--z-band-mm", type=float, default=8.0, help="Height band above z_min to test for floor sheets.")
    p_ins.add_argument("--normal-z-min", type=float, default=0.85, help="Minimum |normal.z| for planar floor faces.")
    p_ins.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_ins.set_defaults(func=_cmd_inspect)

    # level
    p_lvl = sub.add_parser("level", help="Level scan base plane via iterative SVD, align X symmetry, and set Z=0.")
    p_lvl.add_argument("mesh", help="Path to input scan mesh.")
    p_lvl.add_argument("--out", default=None, help="Optional path to export leveled mesh.")
    p_lvl.add_argument("--scale", type=float, default=None, help="Explicit scale factor before leveling.")
    p_lvl.add_argument("--no-auto-scale", action="store_true", help="Disable automatic m->mm scaling.")
    p_lvl.add_argument("--bottom-band-mm", type=float, default=30.0, help="Z band above z_min for base plane faces.")
    p_lvl.add_argument("--bottom-normal-cos", type=float, default=0.9, help="Downward normal threshold (-normal.z > cos).")
    p_lvl.add_argument("--no-symmetry-x", action="store_true", help="Skip bilateral X-symmetry yaw alignment.")
    p_lvl.add_argument("--no-z-zero", action="store_true", help="Skip translating leveled base plane to Z=0.")
    p_lvl.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_lvl.set_defaults(func=_cmd_level)

    # icp
    p_icp = sub.add_parser("icp", help="Align source mesh to target mesh with multi-stage trimmed SVD ICP.")
    p_icp.add_argument("source", help="Source mesh to align (e.g., scan).")
    p_icp.add_argument("target", help="Target reference mesh (e.g., CAD).")
    p_icp.add_argument("--out", default=None, help="Optional path to export aligned source mesh.")
    p_icp.add_argument("--trim-quantile", type=float, default=0.80, help="Inlier distance quantile (default: 0.80).")
    p_icp.add_argument("--max-abs-normal-z", type=float, default=None, help="Keep only faces with |n.z| <= value (e.g., 0.4 for side walls).")
    p_icp.add_argument("--z-range", type=float, nargs=2, metavar=("Z_LO", "Z_HI"), default=None, help="Restrict ICP points to Z range.")
    p_icp.add_argument("--normal-cos-min", type=float, default=0.65, help="Minimum normal dot product between matched pairs.")
    p_icp.add_argument("--allow-scale", action="store_true", help="Allow isotropic similarity scaling in ICP.")
    p_icp.add_argument("--samples", type=int, default=50000, help="Surface samples per mesh.")
    p_icp.add_argument("--max-iter", type=int, default=80, help="Maximum ICP iterations.")
    p_icp.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed.")
    p_icp.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_icp.set_defaults(func=_cmd_icp)

    # deviation
    p_dev = sub.add_parser("deviation", help="Bidirectional surface deviation audit and/or bilateral symmetry audit.")
    p_dev.add_argument("mesh_a", help="Primary mesh path.")
    p_dev.add_argument("mesh_b", nargs="?", default=None, help="Optional comparison mesh path.")
    p_dev.add_argument("--edit-zone", action="append", default=[], help="3D edit bbox 'xmin,ymin,zmin,xmax,ymax,zmax' (repeatable).")
    p_dev.add_argument("--samples", type=int, default=100000, help="Surface samples per mesh.")
    p_dev.add_argument("--f1-tau-mm", type=float, default=1.0, help="Distance threshold in mm for F1 score.")
    p_dev.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed.")
    p_dev.add_argument("--symmetry-axis", choices=["x", "y", "z"], default=None, help="Also (or solely) audit symmetry across axis.")
    p_dev.add_argument("--symmetry-plane", type=float, default=0.0, help="Symmetry plane coordinate along axis.")
    p_dev.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_dev.set_defaults(func=_cmd_deviation)

    # sections
    p_sec = sub.add_parser("sections", help="Plot multi-panel 2D cross-sections across one or more meshes.")
    p_sec.add_argument("meshes", nargs="*", help="Mesh paths or LABEL=PATH pairs.")
    p_sec.add_argument("--mesh", action="append", default=[], help="Labeled mesh 'LABEL=PATH' (repeatable).")
    p_sec.add_argument("--axis", choices=["x", "y", "z"], default="x", help="Slicing normal axis.")
    p_sec.add_argument("--positions", default=None, help="Comma-separated slice coordinates in mm.")
    p_sec.add_argument("--n-slices", type=int, default=9, help="Number of evenly spaced slices when --positions is omitted.")
    p_sec.add_argument("--out-png", default="sections.png", help="Output PNG path.")
    p_sec.add_argument("--out-json", default=None, help="Optional output JSON summary path.")
    p_sec.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_sec.set_defaults(func=_cmd_sections)

    # fit-surface
    p_fit = sub.add_parser("fit-surface", help="Raycast scan elevation surface and fit a normalized 2D polynomial.")
    p_fit.add_argument("scan", help="Aligned scan mesh path.")
    p_fit.add_argument("--ref", default=None, help="Optional reference CAD mesh path for support masking & deviation.")
    p_fit.add_argument("--axis", choices=["x", "y", "z"], default="z", help="Raycast axis.")
    p_fit.add_argument("--direction", type=int, choices=[-1, 1], default=-1, help="Raycast direction (-1 or +1).")
    p_fit.add_argument("--degree", type=int, default=4, help="Total 2D polynomial degree.")
    p_fit.add_argument("--erode-mm", type=float, default=5.0, help="Morphological erosion margin in mm.")
    p_fit.add_argument("--exclude-circle", action="append", default=[], help="Exclude circle 'cu,cv,radius' (repeatable).")
    p_fit.add_argument("--z-min-valid", type=float, default=None, help="Minimum valid elevation along axis.")
    p_fit.add_argument("--grid-step-mm", type=float, default=1.0, help="Raycast grid step in mm.")
    p_fit.add_argument("--out-plot", default=None, help="Optional diagnostic RdBu_r PNG output path.")
    p_fit.add_argument("--out-json", default=None, help="Optional output JSON file for fitted polynomial.")
    p_fit.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_fit.set_defaults(func=_cmd_fit_surface)

    return parser


_COMMA_LIST_FLAGS = ("--positions", "--edit-zone")


def _join_negative_list_values(argv: list[str]) -> list[str]:
    """Rewrite `--positions -40,0,40` as `--positions=-40,0,40`.

    argparse treats a value like `-40,0,40` as an unknown flag because it is not a plain
    negative number, so comma-separated coordinate lists starting with `-` would otherwise fail.
    """
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in _COMMA_LIST_FLAGS and i + 1 < len(argv) and argv[i + 1].startswith("-") and "," in argv[i + 1]:
            out.append(f"{tok}={argv[i + 1]}")
            i += 2
            continue
        out.append(tok)
        i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(_join_negative_list_values(list(sys.argv[1:] if argv is None else argv)))
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
