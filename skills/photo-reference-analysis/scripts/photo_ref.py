#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI for token-efficient photo contact sheets, ruler measurement, silhouette extraction, markup detection, and photo-vs-render comparisons."""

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
                import PIL  # noqa: F401
                import skimage  # noqa: F401
                return
            except ImportError:
                if venv_py.is_file() and os.path.realpath(sys.executable) != os.path.realpath(str(venv_py)):
                    os.execv(str(venv_py), [str(venv_py), str(script_path), *sys.argv[1:]])


_ensure_meshkit_env()

from meshkit.image_analysis import (  # noqa: E402
    photo_compare_render,
    photo_contact_sheet,
    photo_detect_markups,
    photo_extract_profile,
    photo_measure,
)


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, separators=(",", ":")))
    else:
        print(json.dumps(payload, indent=2))


def _parse_xy(raw: str) -> list[float]:
    parts = [float(x.strip()) for x in raw.split(",") if x.strip()]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError(f"Expected 'x,y', got {raw!r}")
    return parts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reference photo & markup analysis CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sheet = sub.add_parser("sheet", help="Pack multiple photos into 1 labeled contact sheet PNG.")
    p_sheet.add_argument("images", nargs="+", help="Input image paths.")
    p_sheet.add_argument("--out-png", required=True, help="Output contact sheet PNG path.")
    p_sheet.add_argument("--max-tile-px", type=int, default=640)
    p_sheet.add_argument("--cols", type=int, default=3)
    p_sheet.add_argument("--labels", default=None, help="Comma-separated tile labels.")
    p_sheet.add_argument("--json", action="store_true")

    p_meas = sub.add_parser("measure", help="Calibrate px-to-mm from a known ruler segment and measure features.")
    p_meas.add_argument("image", help="Input photo path.")
    p_meas.add_argument("--ref-p1", required=True, type=_parse_xy, help="Reference start pixel 'x,y'.")
    p_meas.add_argument("--ref-p2", required=True, type=_parse_xy, help="Reference end pixel 'x,y'.")
    p_meas.add_argument("--ref-mm", required=True, type=float, help="Known reference length in mm.")
    p_meas.add_argument("--segments-json", default=None, help='JSON dict: {"name":[x1,y1,x2,y2],...}')
    p_meas.add_argument("--angle-pairs-json", default=None, help='JSON list: [["seg_a","seg_b"],...]')
    p_meas.add_argument("--out-png", default=None, help="Optional annotated measurement overlay PNG.")
    p_meas.add_argument("--json", action="store_true")

    p_prof = sub.add_parser("profile", help="Extract 2D silhouette & top/bottom profile envelope curves.")
    p_prof.add_argument("image", help="Input orthographic photo path.")
    p_prof.add_argument("--out-png", default=None, help="Optional diagnostic silhouette + profile PNG.")
    p_prof.add_argument("--out-json", default=None, help="Optional full JSON profile curve output.")
    p_prof.add_argument("--ref-mm-per-px", type=float, default=None)
    p_prof.add_argument("--bins", type=int, default=60)
    p_prof.add_argument("--include-profile", action="store_true", help="Include raw profile arrays in stdout.")
    p_prof.add_argument("--json", action="store_true")

    p_mk = sub.add_parser("markups", help="Detect user-drawn red/yellow/cyan callouts & optionally write crops.")
    p_mk.add_argument("image", help="Input marked-up photo/render path.")
    p_mk.add_argument("--out-png", default=None, help="Optional numbered overview PNG.")
    p_mk.add_argument("--crop-dir", default=None, help="Optional directory for zoomed callout crops.")
    p_mk.add_argument("--min-area-px", type=int, default=120)
    p_mk.add_argument("--pad-px", type=int, default=40)
    p_mk.add_argument("--json", action="store_true")

    p_cmp = sub.add_parser("compare", help="Pair reference photos side-by-side with matching model renders.")
    p_cmp.add_argument("--photos", required=True, help="Comma-separated reference photo paths.")
    p_cmp.add_argument("--renders", required=True, help="Comma-separated model render paths.")
    p_cmp.add_argument("--out-png", required=True, help="Output comparison PNG path.")
    p_cmp.add_argument("--labels", default=None, help="Comma-separated row labels.")
    p_cmp.add_argument("--tile-width", type=int, default=640)
    p_cmp.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "sheet":
        labels = [s.strip() for s in args.labels.split(",")] if args.labels else None
        res = photo_contact_sheet(args.images, args.out_png, max_tile_px=args.max_tile_px, cols=args.cols, labels=labels)
    elif args.cmd == "measure":
        segs = json.loads(args.segments_json) if args.segments_json else None
        angs = [tuple(p) for p in json.loads(args.angle_pairs_json)] if args.angle_pairs_json else None
        res = photo_measure(args.image, args.ref_p1, args.ref_p2, args.ref_mm, segments=segs, angle_pairs=angs, out_png=args.out_png)
    elif args.cmd == "profile":
        res = photo_extract_profile(
            args.image,
            out_png=args.out_png,
            out_json=args.out_json,
            ref_mm_per_px=args.ref_mm_per_px,
            n_profile_bins=args.bins,
        )
        if args.out_json and not args.include_profile:
            res.pop("profile", None)
    elif args.cmd == "markups":
        res = photo_detect_markups(args.image, out_png=args.out_png, crop_dir=args.crop_dir, min_area_px=args.min_area_px, pad_px=args.pad_px)
    elif args.cmd == "compare":
        photos = [s.strip() for s in args.photos.split(",") if s.strip()]
        renders = [s.strip() for s in args.renders.split(",") if s.strip()]
        labels = [s.strip() for s in args.labels.split(",")] if args.labels else None
        res = photo_compare_render(photos, renders, args.out_png, labels=labels, tile_width=args.tile_width)
    else:  # pragma: no cover
        raise SystemExit(2)

    _emit(res, args.json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
