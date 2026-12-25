# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI runner for the Project HyperMesh Golden Benchmark Harness & Release Gates."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from tools.hypermesh_benchmark import gates as gates_mod
from tools.hypermesh_benchmark.adapters import (
    DEFAULT_4RING_ELEVATIONS_DEG,
    get_adapter,
    validate_rings,
)
from tools.hypermesh_benchmark.blender_render import render_synthetic_rig_dataset
from tools.hypermesh_benchmark.evaluator import evaluate_mesh_files
from tools.hypermesh_benchmark.fixtures import FIXTURE_BUILDERS, export_fixture
from tools.hypermesh_benchmark.gates import evaluate_release_gate
from tools.hypermesh_benchmark.real_scan_qa import (
    audit_real_scan_session_retention,
    evaluate_mesh_against_cad_ground_truth,
)

VALID_PROFILES = ("m4_pro_24gb", "rackmac_m1_pro_16gb")

_FALLBACK_PROFILES: Dict[str, Dict[str, Any]] = {
    "m4_pro_24gb": {
        "profile": "m4_pro_24gb",
        "label": "Apple M4 Pro (24 GB)",
        "host_ram_gb": 24.0,
        "ram_target_mb": 6656.0,
        "ram_hard_ceiling_mb": 8192.0,
        "baseline_post_capture_s": 206.3,
    },
    "rackmac_m1_pro_16gb": {
        "profile": "rackmac_m1_pro_16gb",
        "label": "RackMac M1 Pro (16 GB)",
        "host_ram_gb": 16.0,
        "ram_target_mb": 4608.0,
        "ram_hard_ceiling_mb": 5632.0,
        "baseline_post_capture_s": 206.3,
    },
}


def resolve_benchmark_profile(profile_name: Optional[str]) -> Optional[Dict[str, Any]]:
    """Resolve hardware benchmark profile lazily via `gates.resolve_gate_profile` with built-in fallback."""
    if not profile_name:
        return None
    key = str(profile_name).strip().lower()
    if key not in _FALLBACK_PROFILES:
        raise ValueError(f"Unknown hardware profile '{profile_name}'. Expected one of: {', '.join(VALID_PROFILES)}")

    base = dict(_FALLBACK_PROFILES[key])
    resolver = getattr(gates_mod, "resolve_gate_profile", None)
    if callable(resolver):
        resolved = resolver(key)
        if not isinstance(resolved, dict) and hasattr(resolved, "to_dict"):
            resolved = resolved.to_dict()
        if isinstance(resolved, dict):
            for dst_key, src_keys in (
                ("label", ("label", "hardware", "name")),
                ("host_ram_gb", ("host_ram_gb", "ram_gb")),
                ("ram_target_mb", ("ram_target_mb", "target_ram_mb")),
                ("ram_hard_ceiling_mb", ("ram_hard_ceiling_mb", "hard_ceiling_ram_mb", "hard_ram_mb")),
                ("baseline_post_capture_s", ("baseline_post_capture_s", "post_capture_to_stl_s")),
            ):
                for sk in src_keys:
                    if resolved.get(sk) is not None:
                        base[dst_key] = float(resolved[sk]) if dst_key != "label" else str(resolved[sk])
                        break
    return base


def format_profile_summary(
    profile_info: Dict[str, Any],
    *,
    peak_rss_mb: Optional[float],
    post_capture_s: Optional[float],
    gate_passed: bool,
) -> str:
    """Format a single-line comparison summary against the hardware profile RAM ceiling."""
    ceil_mb = float(profile_info["ram_hard_ceiling_mb"])
    ceil_gb = ceil_mb / 1024.0
    target_gb = float(profile_info["ram_target_mb"]) / 1024.0
    base_s = float(profile_info["baseline_post_capture_s"])
    if peak_rss_mb is not None:
        rss_status = "OK" if float(peak_rss_mb) <= ceil_mb else "EXCEEDS"
        rss_str = f"peak_rss={float(peak_rss_mb):.1f} MB vs <= {ceil_gb:.1f} GB hard (<= {target_gb:.1f} GB target) [{rss_status}]"
    else:
        rss_str = f"ram_ceiling <= {ceil_gb:.1f} GB hard (<= {target_gb:.1f} GB target)"
    if post_capture_s is not None and post_capture_s > 0.0:
        spd = base_s / float(post_capture_s)
        time_str = f"post_capture={float(post_capture_s):.2f}s ({spd:.1f}x vs {base_s:.1f}s)"
    else:
        time_str = f"baseline={base_s:.1f}s"
    verdict_str = "PASS" if gate_passed else "FAIL"
    return f"[profile={profile_info['profile']} ({profile_info['label']})] {rss_str} | {time_str} | gate={verdict_str}"


def _parse_rings_arg(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid --rings integer: {raw!r}") from exc
    try:
        return validate_rings(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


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
    p_ren.add_argument("--rings", type=_parse_rings_arg, default=3, help="Number of camera rings (1..6, default: 3).")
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
    p_eval.add_argument("--profile", choices=VALID_PROFILES, default=None)
    p_eval.add_argument("--streaming", action="store_true")
    p_eval.add_argument("--gate", action="store_true", help="Exit non-zero if release gate fails.")
    p_eval.add_argument("--out-json", type=Path, default=None)

    # 4. run-engine
    p_run = sub.add_parser("run-engine", help="Run a registered reconstruction adapter on a session and evaluate.")
    p_run.add_argument("--engine", required=True)
    p_run.add_argument("--fixture", required=True, choices=sorted(FIXTURE_BUILDERS.keys()))
    p_run.add_argument("--session-dir", required=True, type=Path)
    p_run.add_argument("--out-dir", required=True, type=Path)
    p_run.add_argument("--rings", type=_parse_rings_arg, default=3, help="Number of camera rings (1..6, default: 3).")
    p_run.add_argument("--vision-mask", action="store_true", help="Forward --vision-mask true to supported engines.")
    p_run.add_argument("--profile", choices=VALID_PROFILES, default=None)
    p_run.add_argument("--wave", choices=("wave1", "wave2"), default="wave1")
    p_run.add_argument("--baseline", type=Path, default=None)
    p_run.add_argument("--host-ram-gb", type=float, default=None)
    p_run.add_argument("--gate", action="store_true")

    # 5. validate-real-scan
    p_real = sub.add_parser(
        "validate-real-scan",
        help="Read-only real-scan frame retention audit and/or CAD ground-truth shape QA gate.",
    )
    p_real.add_argument("--session-json", type=Path, default=None)
    p_real.add_argument("--min-retention", type=float, default=0.85)
    p_real.add_argument("--recon-mesh", type=Path, default=None)
    p_real.add_argument("--gt-cad", type=Path, default=None)
    p_real.add_argument("--gt-body-index", type=int, default=None)
    p_real.add_argument("--calibrated", action="store_true")
    p_real.add_argument("--samples", type=int, default=25_000)
    p_real.add_argument("--render-out-dir", type=Path, default=None)
    p_real.add_argument("--gate", action="store_true", help="Exit non-zero if any real-scan QA gate fails.")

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
        elevations = list(DEFAULT_4RING_ELEVATIONS_DEG) if args.rings == 4 else None
        info = render_synthetic_rig_dataset(
            stl_p,
            args.out_dir,
            rings=args.rings,
            views_per_ring=args.views_per_ring,
            elevations_deg=elevations,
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
        profile_info = resolve_benchmark_profile(args.profile)
        eff_host_ram = args.host_ram_gb
        eff_baseline = _load_json(args.baseline)
        if profile_info is not None:
            if eff_host_ram is None:
                eff_host_ram = float(profile_info["host_ram_gb"])
            if eff_baseline is None:
                eff_baseline = {
                    "post_capture_to_stl_s": float(profile_info["baseline_post_capture_s"]),
                    "offline_batch_s": float(profile_info["baseline_post_capture_s"]),
                }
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
            host_ram_gb=eff_host_ram,
            baseline=eff_baseline,
            prior_report=_load_json(args.prior_report),
        )
        out: Dict[str, Any] = {"evaluation": report, "gate": verdict.to_dict()}
        if profile_info is not None:
            summary_line = format_profile_summary(
                profile_info,
                peak_rss_mb=args.peak_rss_mb,
                post_capture_s=args.post_capture_s,
                gate_passed=verdict.passed,
            )
            out["profile"] = profile_info
            out["profile_summary"] = summary_line
            print(summary_line, file=sys.stderr)
        if args.out_json is not None:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(json.dumps(out, indent=2))
        return 0 if (not args.gate or verdict.passed) else 1

    if args.cmd == "run-engine":
        ref_stl, _ref_man, manifest = export_fixture(args.fixture, args.out_dir / "ground_truth")
        adapter = get_adapter(args.engine)
        run_opts: Dict[str, Any] = {"rings": args.rings}
        if args.vision_mask:
            run_opts["vision_mask"] = True
        run_res = adapter.run(args.session_dir, args.out_dir, fixture_name=args.fixture, options=run_opts)
        profile_info = resolve_benchmark_profile(args.profile)
        eff_host_ram = args.host_ram_gb
        eff_baseline = _load_json(args.baseline)
        if profile_info is not None:
            if eff_host_ram is None:
                eff_host_ram = float(profile_info["host_ram_gb"])
            if eff_baseline is None:
                eff_baseline = {
                    "post_capture_to_stl_s": float(profile_info["baseline_post_capture_s"]),
                    "offline_batch_s": float(profile_info["baseline_post_capture_s"]),
                }
        report = evaluate_mesh_files(run_res.stl_path, ref_stl, manifest=manifest)
        verdict = evaluate_release_gate(
            report,
            wave=args.wave,
            post_capture_to_stl_s=run_res.stage_timings_s.post_capture_to_stl_s,
            offline_batch_s=run_res.stage_timings_s.offline_batch_s,
            streaming_mode=run_res.streaming_mode,
            peak_rss_mb=run_res.peak_rss_mb,
            host_ram_gb=eff_host_ram,
            baseline=eff_baseline,
        )
        out = {"run": run_res.to_dict(), "evaluation": report, "gate": verdict.to_dict()}
        if profile_info is not None:
            summary_line = format_profile_summary(
                profile_info,
                peak_rss_mb=run_res.peak_rss_mb,
                post_capture_s=run_res.stage_timings_s.post_capture_to_stl_s,
                gate_passed=verdict.passed,
            )
            out["profile"] = profile_info
            out["profile_summary"] = summary_line
            print(summary_line, file=sys.stderr)
        print(json.dumps(out, indent=2))
        return 0 if (not args.gate or verdict.passed) else 1

    if args.cmd == "validate-real-scan":
        if args.session_json is None and (args.recon_mesh is None or args.gt_cad is None):
            parser.error("validate-real-scan requires --session-json and/or both --recon-mesh and --gt-cad")
        real_out: Dict[str, Any] = {}
        all_passed = True
        if args.session_json is not None:
            ret_res = audit_real_scan_session_retention(
                args.session_json,
                min_retention_frac=args.min_retention,
            )
            real_out["retention"] = ret_res
            all_passed = all_passed and bool(ret_res["passed"])
        if args.recon_mesh is not None and args.gt_cad is not None:
            cad_res = evaluate_mesh_against_cad_ground_truth(
                args.recon_mesh,
                args.gt_cad,
                gt_body_index=args.gt_body_index,
                calibrated=args.calibrated,
                sample_count=args.samples,
                render_out_dir=args.render_out_dir,
            )
            real_out["cad_ground_truth"] = cad_res
            all_passed = all_passed and bool(cad_res["passed"])
        real_out["passed"] = all_passed
        print(json.dumps(real_out, indent=2))
        return 0 if (not args.gate or all_passed) else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
