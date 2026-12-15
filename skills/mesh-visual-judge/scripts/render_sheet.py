#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI for 3D inspection contact sheets, model-vs-reference comparisons, studio renders, closeups, and VLM judge packets."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any


def _ensure_meshkit_env() -> None:
    """Ensure `meshkit` and its rendering dependencies are importable, re-execing into the project venv if needed."""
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
                import PIL  # noqa: F401
                import trimesh  # noqa: F401
                return
            except ImportError:
                if venv_py.is_file() and os.path.realpath(sys.executable) != os.path.realpath(str(venv_py)):
                    os.execv(str(venv_py), [str(venv_py), str(script_path), *sys.argv[1:]])


_ensure_meshkit_env()

from meshkit.io_utils import to_json_safe  # noqa: E402
from meshkit.render_judge import (  # noqa: E402
    DEFAULT_BLENDER_BIN,
    DEFAULT_MODEL_COLOR,
    DEFAULT_REF_COLOR,
    DEFAULT_STUDIO_COLOR,
    build_visual_judge_packet,
    render_closeup_sheet,
    render_comparison_sheet,
    render_inspection_sheet,
    render_product_studio,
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


def _parse_views_arg(raw: str) -> str | list[str]:
    if "," in raw:
        parts = [tok.strip() for tok in raw.split(",") if tok.strip()]
        if not parts:
            raise argparse.ArgumentTypeError("views list cannot be empty.")
        return parts
    return raw.strip()


def _parse_focus_box(spec: str) -> tuple[str, tuple[list[float], list[float]]]:
    if "=" not in spec:
        raise argparse.ArgumentTypeError(
            f"Expected 'NAME=xmin,ymin,zmin,xmax,ymax,zmax', got {spec!r}"
        )
    name, coords_str = spec.split("=", 1)
    name = name.strip()
    if not name:
        raise argparse.ArgumentTypeError(f"Focus box name cannot be empty in {spec!r}")
    parts = [float(x.strip()) for x in coords_str.split(",")]
    if len(parts) != 6:
        raise argparse.ArgumentTypeError(
            f"Expected 6 comma-separated floats for focus box '{name}', got {coords_str!r}"
        )
    return name, (parts[:3], parts[3:])


def _parse_image_arg(spec: str) -> tuple[str, str]:
    if "=" in spec:
        label, path = spec.split("=", 1)
        return label.strip(), path.strip()
    p = Path(spec)
    return p.stem, spec


def _load_qa_json(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    p = Path(raw)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return json.loads(raw)


def _cmd_sheet(args: argparse.Namespace) -> int:
    views = _parse_views_arg(args.views)
    color = tuple(args.color) if args.color is not None else DEFAULT_MODEL_COLOR
    res = render_inspection_sheet(
        args.mesh,
        args.out,
        views=views,
        backend=args.backend,
        crease_deg=args.crease_deg,
        tile_size=(args.tile_size[0], args.tile_size[1]),
        color=color,
        blender_bin=args.blender_bin,
    )
    _emit(res, args.json)
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    views = _parse_views_arg(args.views)
    model_color = tuple(args.model_color) if args.model_color is not None else DEFAULT_MODEL_COLOR
    ref_color = tuple(args.ref_color) if args.ref_color is not None else DEFAULT_REF_COLOR
    res = render_comparison_sheet(
        args.model,
        args.ref,
        args.out,
        model_label=args.model_label,
        ref_label=args.ref_label,
        views=views,
        backend=args.backend,
        tile_size=(args.tile_size[0], args.tile_size[1]),
        model_color=model_color,
        ref_color=ref_color,
        crease_deg=args.crease_deg,
        blender_bin=args.blender_bin,
    )
    _emit(res, args.json)
    return 0


def _cmd_studio(args: argparse.Namespace) -> int:
    color = tuple(args.color) if args.color is not None else DEFAULT_STUDIO_COLOR
    res = render_product_studio(
        args.mesh,
        args.out_prefix,
        color=color,
        crease_deg=args.crease_deg,
    )
    _emit(res, args.json)
    return 0


def _cmd_closeup(args: argparse.Namespace) -> int:
    if not args.box:
        raise SystemExit("closeup requires at least one --box NAME=xmin,ymin,zmin,xmax,ymax,zmax.")
    focus_boxes = [_parse_focus_box(spec) for spec in args.box]
    color = tuple(args.color) if args.color is not None else DEFAULT_MODEL_COLOR
    res = render_closeup_sheet(
        args.mesh,
        focus_boxes,
        args.out,
        backend=args.backend,
        tile_size=(args.tile_size[0], args.tile_size[1]),
        color=color,
        crease_deg=args.crease_deg,
        blender_bin=args.blender_bin,
    )
    _emit(res, args.json)
    return 0


def _cmd_judge_packet(args: argparse.Namespace) -> int:
    qa_metrics = _load_qa_json(args.qa_json)
    images: dict[str, str] = {}
    for spec in args.image or []:
        label, path = _parse_image_arg(spec)
        images[label] = path

    packet = build_visual_judge_packet(
        part_name=args.part_name,
        qa_metrics=qa_metrics,
        image_paths=images,
        user_intent=args.user_intent,
        reference_notes=args.reference_notes,
        out_json=args.out_json,
        out_md=args.out_md,
    )
    _emit(packet, args.json)
    if not packet.get("complete", False):
        print(f"judge-packet: missing image evidence: {packet.get('missing_images')}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="render_sheet.py",
        description="Render 3D inspection sheets, scan comparisons, studio shots, feature closeups, and VLM judge packets.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # sheet
    p_sh = sub.add_parser("sheet", help="Render a labeled multi-view inspection contact sheet for a single mesh.")
    p_sh.add_argument("mesh", help="Input mesh path (.3mf, .stl, .obj, .ply).")
    p_sh.add_argument("--out", required=True, help="Output PNG path.")
    p_sh.add_argument(
        "--views",
        default="standard7",
        help="View preset ('standard7', 'standard4') or comma-separated views (default: standard7).",
    )
    p_sh.add_argument("--backend", choices=["auto", "blender", "raycast"], default="auto", help="Rendering backend.")
    p_sh.add_argument("--crease-deg", type=float, default=35.0, help="Crease split angle in degrees (default: 35.0).")
    p_sh.add_argument(
        "--tile-size",
        type=int,
        nargs=2,
        metavar=("W", "H"),
        default=[450, 325],
        help="Per-tile resolution W H (default: 450 325).",
    )
    p_sh.add_argument("--color", type=float, nargs=3, metavar=("R", "G", "B"), default=None, help="Base RGB in [0, 1].")
    p_sh.add_argument("--blender-bin", default=DEFAULT_BLENDER_BIN, help="Path to Blender executable.")
    p_sh.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_sh.set_defaults(func=_cmd_sheet)

    # compare
    p_cmp = sub.add_parser("compare", help="Render a 3-column (Model | Ref | Overlay) comparison contact sheet.")
    p_cmp.add_argument("model", help="Generated model mesh path.")
    p_cmp.add_argument("ref", help="Aligned reference or scan mesh path.")
    p_cmp.add_argument("--out", required=True, help="Output PNG path.")
    p_cmp.add_argument("--model-label", default="Model", help="Header label for model column.")
    p_cmp.add_argument("--ref-label", default="Scan/Ref", help="Header label for reference column.")
    p_cmp.add_argument(
        "--views",
        default="standard7",
        help="View preset ('standard7', 'standard4') or comma-separated views (default: standard7).",
    )
    p_cmp.add_argument("--backend", choices=["auto", "blender", "raycast"], default="auto", help="Rendering backend.")
    p_cmp.add_argument("--crease-deg", type=float, default=35.0, help="Crease split angle in degrees (default: 35.0).")
    p_cmp.add_argument(
        "--tile-size",
        type=int,
        nargs=2,
        metavar=("W", "H"),
        default=[450, 325],
        help="Per-tile resolution W H (default: 450 325).",
    )
    p_cmp.add_argument(
        "--model-color", type=float, nargs=3, metavar=("R", "G", "B"), default=None, help="Model RGB in [0, 1]."
    )
    p_cmp.add_argument(
        "--ref-color", type=float, nargs=3, metavar=("R", "G", "B"), default=None, help="Ref RGB in [0, 1]."
    )
    p_cmp.add_argument("--blender-bin", default=DEFAULT_BLENDER_BIN, help="Path to Blender executable.")
    p_cmp.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_cmp.set_defaults(func=_cmd_compare)

    # studio
    p_st = sub.add_parser("studio", help="Render hero studio PNG + 2x2 studio views PNG with soft floor shadows.")
    p_st.add_argument("mesh", help="Input mesh path.")
    p_st.add_argument("--out-prefix", required=True, help="Output prefix (writes <prefix>_hero.png and <prefix>_views.png).")
    p_st.add_argument("--crease-deg", type=float, default=32.0, help="Crease split angle in degrees (default: 32.0).")
    p_st.add_argument("--color", type=float, nargs=3, metavar=("R", "G", "B"), default=None, help="Studio RGB in [0, 1].")
    p_st.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_st.set_defaults(func=_cmd_studio)

    # closeup
    p_cl = sub.add_parser("closeup", help="Render zoomed orthographic closeup tiles on named 3D feature boxes.")
    p_cl.add_argument("mesh", help="Input mesh path.")
    p_cl.add_argument(
        "--box",
        action="append",
        required=True,
        help="Named focus box 'NAME=xmin,ymin,zmin,xmax,ymax,zmax' (repeatable).",
    )
    p_cl.add_argument("--out", required=True, help="Output PNG path.")
    p_cl.add_argument("--backend", choices=["auto", "blender", "raycast"], default="raycast", help="Rendering backend.")
    p_cl.add_argument("--crease-deg", type=float, default=35.0, help="Crease split angle in degrees (default: 35.0).")
    p_cl.add_argument(
        "--tile-size",
        type=int,
        nargs=2,
        metavar=("W", "H"),
        default=[520, 400],
        help="Per-tile resolution W H (default: 520 400).",
    )
    p_cl.add_argument("--color", type=float, nargs=3, metavar=("R", "G", "B"), default=None, help="Base RGB in [0, 1].")
    p_cl.add_argument("--blender-bin", default=DEFAULT_BLENDER_BIN, help="Path to Blender executable.")
    p_cl.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_cl.set_defaults(func=_cmd_closeup)

    # judge-packet
    p_jp = sub.add_parser("judge-packet", help="Build a structured JSON + Markdown visual QA packet for an independent VLM judge.")
    p_jp.add_argument("--part-name", required=True, help="Human-readable part name.")
    p_jp.add_argument("--qa-json", default=None, help="Path to QA metrics JSON file or inline JSON string.")
    p_jp.add_argument(
        "--image",
        action="append",
        default=[],
        help="Evidence image 'LABEL=PATH' or 'PATH' (repeatable).",
    )
    p_jp.add_argument("--user-intent", default="", help="Brief summary of the user's design goal.")
    p_jp.add_argument("--reference-notes", default="", help="Optional notes on scan/reference alignment or intentional edits.")
    p_jp.add_argument("--out-json", default=None, help="Optional output path for JSON judge packet.")
    p_jp.add_argument("--out-md", default=None, help="Optional output path for Markdown judge brief.")
    p_jp.add_argument("--json", action="store_true", help="Emit JSON output to stdout.")
    p_jp.set_defaults(func=_cmd_judge_packet)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
