#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI for FDM print-readiness QA: strict topology/weld audit, wall thickness, DFAM, orientation
ranking, print-defect repair, slicer simplification, and FreeCAD STEP export + reload verification.

Exit codes: 0 = command ran and (for gating commands) passed; 1 = gate failed; 2 = usage error.
Gating commands: `audit` (ready_to_print), `thickness` (passed), `repair` (ready_to_print),
`simplify` (ready_to_print and within_budget), `step-export` (verified).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any


def _ensure_meshkit_env() -> None:
    """Ensure `meshkit` and its dependencies are importable, re-execing into the project venv if needed."""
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
                import pymeshlab  # noqa: F401
                import trimesh  # noqa: F401
                return
            except ImportError:
                if venv_py.is_file() and os.path.realpath(sys.executable) != os.path.realpath(str(venv_py)):
                    os.execv(str(venv_py), [str(venv_py), str(script_path), *sys.argv[1:]])


_ensure_meshkit_env()

from meshkit.io_utils import to_json_safe  # noqa: E402
from meshkit.qa_dfam import (  # noqa: E402
    DEFAULT_FREECADCMD,
    analyze_fdm_dfam,
    audit_wall_thickness,
    export_and_verify_step,
    rank_print_orientations,
    repair_mesh_print_defects,
    simplify_for_slicer,
    strict_mesh_qa,
)

# Keys that are large per-element lists; trimmed from human-readable (non --json) output.
_VERBOSE_KEYS = {"candidates", "thin_clusters", "overhang_clusters", "weld_sweeps", "before", "after", "qa"}


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    safe = to_json_safe(payload)
    if as_json:
        print(json.dumps(safe, indent=2))
        return
    for k, v in safe.items():
        if k in _VERBOSE_KEYS:
            n = len(v) if isinstance(v, (list, dict)) else ""
            print(f"{k}: <{n} entries; use --json for full detail>")
        elif isinstance(v, (dict, list)):
            print(f"{k}: {json.dumps(v)}")
        else:
            print(f"{k}: {v}")


def _parse_weld(values: list[str] | None) -> tuple[float | str | None, ...]:
    if not values:
        return (None, 1e-4, 1e-3, "default")
    out: list[float | str | None] = []
    for raw in values:
        tok = raw.strip().lower()
        if tok in {"none", "raw"}:
            out.append(None)
        elif tok == "default":
            out.append("default")
        else:
            out.append(float(tok))
    return tuple(out)


def _cmd_audit(args: argparse.Namespace) -> int:
    rep = strict_mesh_qa(
        args.mesh,
        weld_thresholds=_parse_weld(args.weld),
        knife_angle_deg=args.knife_angle_deg,
        degen_area=args.degen_area,
    )
    _emit({"command": "audit", **rep}, args.json)
    return 0 if rep["ready_to_print"] else 1


def _cmd_thickness(args: argparse.Namespace) -> int:
    rep = audit_wall_thickness(
        args.mesh,
        min_thickness_mm=args.min_mm,
        samples=args.samples,
        seed=args.seed,
        cluster_distance_mm=args.cluster_distance_mm,
    )
    _emit({"command": "thickness", **rep}, args.json)
    return 0 if rep.get("passed", False) else 1


def _cmd_dfam(args: argparse.Namespace) -> int:
    rep = analyze_fdm_dfam(args.mesh, overhang_deg=args.overhang_deg, bed_tol_mm=args.bed_tol_mm)
    _emit({"command": "dfam", **rep}, args.json)
    return 0


def _cmd_orientations(args: argparse.Namespace) -> int:
    rep = rank_print_orientations(
        args.mesh, overhang_deg=args.overhang_deg, bed_tol_mm=args.bed_tol_mm, max_stability_ratio=args.max_stability_ratio
    )
    if args.top is not None:
        rep["candidates"] = rep["candidates"][: max(1, int(args.top))]
    _emit({"command": "orientations", **rep}, args.json)
    return 0


def _cmd_repair(args: argparse.Namespace) -> int:
    rep = repair_mesh_print_defects(
        args.mesh,
        out_path=args.out,
        remove_degenerate=not args.keep_degenerate,
        unfold_knife_edges=not args.keep_knife_edges,
        knife_angle_deg=args.knife_angle_deg,
        fix_nonmanifold=not args.keep_nonmanifold,
    )
    _emit({"command": "repair", **rep}, args.json)
    return 0 if rep["ready_to_print"] else 1


def _cmd_simplify(args: argparse.Namespace) -> int:
    rep = simplify_for_slicer(
        args.mesh,
        args.out,
        tolerance_mm=args.tolerance_mm,
        target_faces=args.target_faces,
        max_dev_mm=args.max_dev_mm,
    )
    _emit({"command": "simplify", **rep}, args.json)
    return 0 if (rep["ready_to_print"] and rep["within_budget"]) else 1


def _cmd_step_export(args: argparse.Namespace) -> int:
    rep = export_and_verify_step(
        args.mesh,
        args.out,
        sew_tol=args.sew_tol,
        max_facets=args.max_facets,
        freecadcmd=args.freecadcmd,
    )
    _emit({"command": "step-export", **rep}, args.json)
    return 0 if rep["verified"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="print_qa.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("mesh", help="Input mesh (.3mf/.stl/.obj/.ply), in millimeters.")
        p.add_argument("--json", action="store_true", help="Emit full machine-readable JSON.")

    p = sub.add_parser("audit", help="Strict topology + multi-threshold weld + self-intersection + knife-edge audit.")
    add_common(p)
    p.add_argument(
        "--weld",
        action="append",
        default=None,
        help="Weld threshold(s) in mm: 'none', a float, or 'default' (repeatable; default: none,1e-4,1e-3,default).",
    )
    p.add_argument("--knife-angle-deg", type=float, default=150.0, help="Dihedral angle above which an edge is a knife fold.")
    p.add_argument("--degen-area", type=float, default=1e-6, help="Face area (mm^2) below which a face is degenerate.")
    p.set_defaults(func=_cmd_audit)

    p = sub.add_parser("thickness", help="Inward-raycast wall thickness audit with thin-region clustering.")
    add_common(p)
    p.add_argument("--min-mm", type=float, default=2.0, help="Minimum acceptable wall thickness (mm).")
    p.add_argument("--samples", type=int, default=80000, help="Surface samples to raycast.")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--cluster-distance-mm", type=float, default=5.0, help="Single-linkage distance for thin clusters.")
    p.set_defaults(func=_cmd_thickness)

    for name, helptext, fn in (
        ("dfam", "Bed contact, flatness, footprint, stability and overhang analysis in the current pose.", _cmd_dfam),
        ("orientations", "Rank 6 axis + largest-flat-face poses: stable first, then least overhang.", _cmd_orientations),
    ):
        p = sub.add_parser(name, help=helptext)
        add_common(p)
        p.add_argument("--overhang-deg", type=float, default=45.0, help="Overhang angle from vertical needing support.")
        p.add_argument("--bed-tol-mm", type=float, default=0.5, help="Z band above z_min counted as bed contact.")
        if name == "orientations":
            p.add_argument("--top", type=int, default=None, help="Only report the N best candidates.")
            p.add_argument(
                "--max-stability-ratio", type=float, default=5.0,
                help="Poses taller than this x narrowest footprint width rank after all stable poses.",
            )
        p.set_defaults(func=fn)

    p = sub.add_parser("repair", help="Collapse needles/caps, unfold knife folds, strip non-manifold fins, close holes.")
    add_common(p)
    p.add_argument("--out", required=True, help="Output repaired mesh path.")
    p.add_argument("--knife-angle-deg", type=float, default=150.0)
    p.add_argument("--keep-degenerate", action="store_true", help="Skip degenerate-face collapse.")
    p.add_argument("--keep-knife-edges", action="store_true", help="Skip knife-fold unfolding.")
    p.add_argument("--keep-nonmanifold", action="store_true", help="Skip non-manifold cleanup.")
    p.set_defaults(func=_cmd_repair)

    p = sub.add_parser("simplify", help="Decimate for slicing with a bidirectional deviation budget + QA.")
    add_common(p)
    p.add_argument("--out", required=True, help="Output simplified mesh path.")
    p.add_argument("--tolerance-mm", type=float, default=0.02, help="manifold3d simplify tolerance (mm).")
    p.add_argument("--target-faces", type=int, default=None, help="Use pymeshlab quadric decimation to this face count.")
    p.add_argument("--max-dev-mm", type=float, default=0.08, help="Max allowed Hausdorff deviation (mm).")
    p.set_defaults(func=_cmd_simplify)

    p = sub.add_parser("step-export", help="Mesh -> B-Rep solid STEP via headless FreeCAD, then reload-verify.")
    add_common(p)
    p.add_argument("--out", required=True, help="Output .step path.")
    p.add_argument("--sew-tol", type=float, default=0.01)
    p.add_argument("--max-facets", type=int, default=350000, help="Decimate first if the mesh exceeds this many faces.")
    p.add_argument("--freecadcmd", default=DEFAULT_FREECADCMD, help="Path to freecadcmd.")
    p.set_defaults(func=_cmd_step_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
