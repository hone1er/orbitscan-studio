#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI for exact manifold3d CAD operations: mirror, boolean, refine, and cross-section slice-info."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any


def _ensure_meshkit_env() -> None:
    """Ensure `meshkit` and its CAD dependencies are importable, re-execing into the project venv if needed."""
    script_path = Path(__file__).resolve()
    candidates = [script_path.parents[4], Path.cwd()]  # scripts -> skill -> skills -> .agents -> repo root
    for root in candidates:
        src_dir = root / "tools" / "meshkit" / "src"
        venv_py = root / "tools" / "meshkit" / ".venv" / "bin" / "python"
        if src_dir.is_dir():
            if str(src_dir) not in sys.path:
                sys.path.insert(0, str(src_dir))
            try:
                import manifold3d  # noqa: F401
                import meshkit  # noqa: F401
                import trimesh  # noqa: F401
                return
            except ImportError:
                if venv_py.is_file() and os.path.realpath(sys.executable) != os.path.realpath(str(venv_py)):
                    os.execv(str(venv_py), [str(venv_py), str(script_path), *sys.argv[1:]])


_ensure_meshkit_env()

import manifold3d  # noqa: E402
from meshkit.cad_ops import (  # noqa: E402
    boolean_op,
    export_trimesh,
    load_trimesh,
    mirror_mesh_clean,
    slice_polygons,
    to_json_safe,
    to_manifold,
    to_trimesh,
)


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


def _cmd_mirror(args: argparse.Namespace) -> int:
    mirrored = mirror_mesh_clean(
        args.mesh,
        axis=args.axis,
        plane_coord=args.plane,
    )
    export_info = export_trimesh(mirrored, args.out)
    payload = {
        "command": "mirror",
        "input": str(args.mesh),
        "axis": args.axis,
        "plane_coord": float(args.plane),
        "export": export_info,
    }
    _emit(payload, args.json)
    return 0


def _cmd_boolean(args: argparse.Namespace) -> int:
    if len(args.meshes) < 2:
        raise SystemExit("boolean requires at least 2 input meshes.")
    mf = boolean_op(args.meshes, op=args.op)
    tm = to_trimesh(mf, process=False)
    tm.merge_vertices()
    tm.fix_normals()
    export_info = export_trimesh(tm, args.out)
    payload = {
        "command": "boolean",
        "op": args.op,
        "inputs": [str(p) for p in args.meshes],
        "manifold_status": str(mf.status()),
        "export": export_info,
    }
    _emit(payload, args.json)
    return 0


def _cmd_refine(args: argparse.Namespace) -> int:
    if args.max_edge_mm <= 0.0:
        raise SystemExit(f"--max-edge-mm must be positive, got {args.max_edge_mm}.")
    src_mesh = load_trimesh(args.mesh, process=False, merge_vertices=True)
    before_v = int(len(src_mesh.vertices))
    before_f = int(len(src_mesh.faces))

    mf = to_manifold(src_mesh)
    refined_mf = mf.refine_to_length(float(args.max_edge_mm))
    if refined_mf.status() != manifold3d.Error.NoError:
        raise RuntimeError(f"refine_to_length({args.max_edge_mm}) failed: status={refined_mf.status()}")

    refined_tm = to_trimesh(refined_mf, process=False)
    refined_tm.merge_vertices()
    refined_tm.fix_normals()
    export_info = export_trimesh(refined_tm, args.out)
    payload = {
        "command": "refine",
        "input": str(args.mesh),
        "max_edge_mm": float(args.max_edge_mm),
        "before_vertices": before_v,
        "before_faces": before_f,
        "after_vertices": int(len(refined_tm.vertices)),
        "after_faces": int(len(refined_tm.faces)),
        "manifold_status": str(refined_mf.status()),
        "export": export_info,
    }
    _emit(payload, args.json)
    return 0


def _cmd_slice_info(args: argparse.Namespace) -> int:
    if args.positions is not None:
        pos_list = [float(tok.strip()) for tok in args.positions.split(",") if tok.strip()]
        if not pos_list:
            raise SystemExit("--positions must contain at least one numeric coordinate.")
    else:
        pos_list = [float(args.pos)]

    mesh = load_trimesh(args.mesh, process=False, merge_vertices=True)
    uv_map = {"x": ["y", "z"], "y": ["x", "z"], "z": ["x", "y"]}

    slices: list[dict[str, Any]] = []
    for p in pos_list:
        polys = slice_polygons(mesh, axis=args.axis, pos=p)
        poly_infos: list[dict[str, Any]] = []
        for idx, poly in enumerate(polys):
            minu, minv, maxu, maxv = poly.bounds
            c = poly.centroid
            poly_infos.append(
                {
                    "index": idx,
                    "area_mm2": float(poly.area),
                    "perimeter_mm": float(poly.length),
                    "bounds_uv_mm": [float(minu), float(minv), float(maxu), float(maxv)],
                    "extents_uv_mm": [float(maxu - minu), float(maxv - minv)],
                    "centroid_uv_mm": [float(c.x), float(c.y)],
                    "exterior_vertices": int(len(poly.exterior.coords) - 1),
                    "hole_count": int(len(poly.interiors)),
                }
            )
        slices.append(
            {
                "position_mm": float(p),
                "polygon_count": len(poly_infos),
                "total_area_mm2": float(sum(item["area_mm2"] for item in poly_infos)),
                "polygons": poly_infos,
            }
        )

    payload: dict[str, Any] = {
        "command": "slice-info",
        "input": str(args.mesh),
        "axis": args.axis,
        "uv_axes": uv_map[args.axis],
        "mesh_bounds_mm": mesh.bounds.tolist(),
        "slices": slices,
    }
    if len(slices) == 1:
        payload["position_mm"] = slices[0]["position_mm"]
        payload["polygon_count"] = slices[0]["polygon_count"]
        payload["total_area_mm2"] = slices[0]["total_area_mm2"]
        payload["polygons"] = slices[0]["polygons"]

    _emit(payload, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mesh_ops.py",
        description="Deterministic watertight manifold3d mesh operations: mirror, boolean, refine, slice-info.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # mirror
    p_mir = sub.add_parser("mirror", help="Mirror a watertight mesh across axis == plane with outward winding.")
    p_mir.add_argument("mesh", help="Input mesh path (.3mf, .stl, .obj, .ply).")
    p_mir.add_argument("--axis", choices=["x", "y", "z"], default="z", help="Mirror axis (default: z).")
    p_mir.add_argument("--plane", type=float, default=0.0, help="Mirror plane coordinate along axis (default: 0.0).")
    p_mir.add_argument("--out", required=True, help="Output mesh path (.3mf, .stl, .obj, .ply).")
    p_mir.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_mir.set_defaults(func=_cmd_mirror)

    # boolean
    p_bool = sub.add_parser("boolean", help="Run an exact manifold3d boolean (union, difference, intersection) on 2+ meshes.")
    p_bool.add_argument("meshes", nargs="+", help="Two or more input mesh paths (order matters for difference).")
    p_bool.add_argument(
        "--op",
        choices=["union", "difference", "intersection"],
        default="union",
        help="Boolean operation (default: union).",
    )
    p_bool.add_argument("--out", required=True, help="Output mesh path (.3mf, .stl, .obj, .ply).")
    p_bool.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_bool.set_defaults(func=_cmd_boolean)

    # refine
    p_ref = sub.add_parser("refine", help="Subdivide a manifold mesh so no edge exceeds --max-edge-mm.")
    p_ref.add_argument("mesh", help="Input mesh path.")
    p_ref.add_argument("--max-edge-mm", type=float, default=2.0, help="Target maximum edge length in mm (default: 2.0).")
    p_ref.add_argument("--out", required=True, help="Output mesh path (.3mf, .stl, .obj, .ply).")
    p_ref.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_ref.set_defaults(func=_cmd_refine)

    # slice-info
    p_sl = sub.add_parser("slice-info", help="Slice a mesh along an axis plane and report closed Shapely polygon metrics.")
    p_sl.add_argument("mesh", help="Input mesh path.")
    p_sl.add_argument("--axis", choices=["x", "y", "z"], default="z", help="Slicing normal axis (default: z).")
    p_sl.add_argument("--pos", type=float, default=0.0, help="Slice coordinate along axis in mm (default: 0.0).")
    p_sl.add_argument(
        "--positions",
        default=None,
        help="Optional comma-separated slice coordinates in mm (overrides --pos).",
    )
    p_sl.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_sl.set_defaults(func=_cmd_slice_info)

    return parser


def _join_negative_list_values(argv: list[str]) -> list[str]:
    """Rewrite `--positions -5,0,5` as `--positions=-5,0,5` (argparse would read it as a flag)."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--positions" and i + 1 < len(argv) and argv[i + 1].startswith("-") and "," in argv[i + 1]:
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
