# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI runner for the Project HyperMesh Golden Benchmark Harness & Release Gates."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from tools.hypermesh_benchmark.adapters import get_adapter
from tools.hypermesh_benchmark.blender_render import render_synthetic_rig_dataset
from tools.hypermesh_benchmark.evaluator import evaluate_mesh_files
from tools.hypermesh_benchmark.fixtures import FIXTURE_BUILDERS, export_fixture
from tools.hypermesh_benchmark.gates import evaluate_release_gate


def _load_json(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if path is None:
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hypermesh-benchmark",
        description="Project HyperMesh Golden Benchmark Harness & Release Verification Gates.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # 1. generate-fixtures
    p_gen = sub.add_parser("generate-fixtures", help="Export deterministic manifold3d ground-truth STLs + manifests.")
    p_gen.add_argument("--out-dir", required=True, type=Path)
    p_gen.add_argument(
        "--fixtures",
        nargs="*",
        default=sorted(FIXTURE_BUILDERS.keys()),
        help="Fixture names to generate (default: all).",
    )

    # 2. render-synthetic
    p_ren = sub.add_parser("render-synthetic", help="Render headless Blender synthetic AutoRig trajectory dataset.")
    p_ren.add_argument("--fixture", required=True, choices=sorted(FIXTURE_BUILDERS.keys()))
    p_ren.add_argument("--out-dir", required=True, type=Path)
    p_ren.add_argument("--rings", type=int, default=4)
    p_ren.add_argument("--views-per-ring", type=int, default=24)
    p_ren.add_argument("--material", choices=("matte", "glossy_clearcoat"), default="matte")
    p_ren.add_argument("--depth", action="store_true", help="Emit synthetic float32 LiDAR depth sidecars.")
    p_ren.add_argument("--pose-noise-deg", type=float, default=0.0)
    p_ren.add_argument("--seed", type=int, default=42)

    # 3. evaluate
    p_eval = sub.add_parser("evaluate", help="Evaluate a candidate STL against ground truth and enforce release gates.")
    p_eval.add_argument("--candidate", required=True, type=Path)
    p_eval.add_argument("--reference", required=True, type=Path)
    p_eval.add_argument("--manifest", type=Path, default=None)
    p_eval.add_argument("--samples", type=int, default=50_000)
    p_eval.add_argument("--seed", type=int, default=42)
    p_eval.add_argument("--wave", choices=("wave1", "wave2"), default="wave1")
    p_eval.add_argument("--baseline", type=Path, default=None)
    p_eval.add_argument("--prior-report", type=Path, default=None)
    p_eval.add_argument("--post-capture-s", type=float, default=None)
    p_eval.add_argument("--offline-batch-s", type=float, default=None)
    p_eval.add_argument("--peak-rss-mb", type=float, default=None)
    p_eval.add_argument("--host-ram-gb", type=float, default=None)
    p_eval.add_argument("--streaming", action="store_true")
    p_eval.add_argument("--gate", action="store_true", help="Exit non-zero if release gate fails.")
    p_eval.add_argument("--out-json", type=Path, default=None)

    # 4. run-engine
    p_run = sub.add_parser("run-engine", help="Run a registered reconstruction adapter on a session and evaluate.")
    p_run.add_argument("--engine", required=True)
    p_run.add_argument("--fixture", required=True, choices=sorted(FIXTURE_BUILDERS.keys()))
    p_run.add_argument("--session-dir", required=True, type=Path)
    p_run.add_argument("--out-dir", required=True, type=Path)
    p_run.add_argument("--wave", choices=("wave1", "wave2"), default="wave1")
    p_run.add_argument("--baseline", type=Path, default=None)
    p_run.add_argument("--host-ram-gb", type=float, default=None)
    p_run.add_argument("--gate", action="store_true")

    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.cmd == "generate-fixtures":
        exported = {}
        for name in args.fixtures:
            stl_p, man_p, _ = export_fixture(name, args.out_dir)
            exported[name] = {"stl": str(stl_p), "manifest": str(man_p)}
        print(json.dumps({"ok": True, "exported": exported}, indent=2))
        return 0

    if args.cmd == "render-synthetic":
        stl_p, man_p, _ = export_fixture(args.fixture, args.out_dir / "ground_truth")
        info = render_synthetic_rig_dataset(
            stl_p,
            args.out_dir,
            rings=args.rings,
            views_per_ring=args.views_per_ring,
            material=args.material,
            emit_depth=args.depth,
            pose_noise_deg=args.pose_noise_deg,
            seed=args.seed,
        )
        info["ground_truth_stl"] = str(stl_p)
        info["ground_truth_manifest"] = str(man_p)
        print(json.dumps(info, indent=2))
        return 0

    if args.cmd == "evaluate":
        manifest = _load_json(args.manifest)
        report = evaluate_mesh_files(
            args.candidate,
            args.reference,
            manifest=manifest,
            samples=args.samples,
            seed=args.seed,
        )
        verdict = evaluate_release_gate(
            report,
            wave=args.wave,
            post_capture_to_stl_s=args.post_capture_s,
            offline_batch_s=args.offline_batch_s,
            streaming_mode=args.streaming,
            peak_rss_mb=args.peak_rss_mb,
            host_ram_gb=args.host_ram_gb,
            baseline=_load_json(args.baseline),
            prior_report=_load_json(args.prior_report),
        )
        out = {"evaluation": report, "gate": verdict.to_dict()}
        if args.out_json is not None:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(json.dumps(out, indent=2))
        return 0 if (not args.gate or verdict.passed) else 1

    if args.cmd == "run-engine":
        ref_stl, _ref_man, manifest = export_fixture(args.fixture, args.out_dir / "ground_truth")
        adapter = get_adapter(args.engine)
        run_res = adapter.run(args.session_dir, args.out_dir, fixture_name=args.fixture)
        report = evaluate_mesh_files(run_res.stl_path, ref_stl, manifest=manifest)
        verdict = evaluate_release_gate(
            report,
            wave=args.wave,
            post_capture_to_stl_s=run_res.stage_timings_s.post_capture_to_stl_s,
            offline_batch_s=run_res.stage_timings_s.offline_batch_s,
            streaming_mode=run_res.streaming_mode,
            peak_rss_mb=run_res.peak_rss_mb,
            host_ram_gb=args.host_ram_gb,
            baseline=_load_json(args.baseline),
        )
        out = {"run": run_res.to_dict(), "evaluation": report, "gate": verdict.to_dict()}
        print(json.dumps(out, indent=2))
        return 0 if (not args.gate or verdict.passed) else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
