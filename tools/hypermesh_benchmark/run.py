# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI runner for the Project HyperMesh Golden Benchmark Harness & Release Gates."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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


_MODE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _parse_mode_entries(raw_modes: Sequence[str]) -> List[Tuple[str, Path]]:
    """Parse repeatable `--mode name=mesh.stl` specs with strict mode-name validation."""
    parsed: List[Tuple[str, Path]] = []
    seen: set[str] = set()
    for item in raw_modes:
        if "=" not in item:
            raise ValueError(f"Invalid --mode {item!r}: expected 'name=path/to/mesh.stl'")
        name, raw_path = item.split("=", 1)
        clean_name = name.strip()
        clean_path = raw_path.strip()
        if not _MODE_NAME_RE.match(clean_name) or ".." in clean_name:
            raise ValueError(f"Unsafe or invalid mode name: {clean_name!r}")
        if clean_name in seen:
            raise ValueError(f"Duplicate --mode name: {clean_name!r}")
        if not clean_path:
            raise ValueError(f"Missing mesh path for --mode {clean_name!r}")
        seen.add(clean_name)
        parsed.append((clean_name, Path(clean_path)))
    if not parsed:
        raise ValueError("At least one --mode name=mesh.stl entry is required")
    return parsed


def _parse_rss_entries(raw_rss: Sequence[str]) -> Dict[str, float]:
    """Parse repeatable `--rss-mb name=val` entries."""
    out: Dict[str, float] = {}
    for item in raw_rss:
        if "=" not in item:
            raise ValueError(f"Invalid --rss-mb {item!r}: expected 'name=float_mb'")
        name, raw_val = item.split("=", 1)
        clean_name = name.strip()
        val = float(raw_val.strip())
        if not (val >= 0.0) or val > 1_000_000.0:
            raise ValueError(f"Invalid RSS value for {clean_name!r}: {raw_val!r}")
        out[clean_name] = val
    return out


def compare_wave3_modes(
    gt_cad_path: Path,
    modes: Sequence[Tuple[str, Path]],
    *,
    rss_mb_by_mode: Optional[Dict[str, float]] = None,
    gt_body_index: Optional[int] = None,
    calibrated: bool = False,
    sample_count: int = 25_000,
    seed: int = 42,
    profile_name: str = "rackmac_m1_pro_16gb",
    render_out_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Score multiple Wave 3 capture modes apples-to-apples against a real CAD `.3mf`/`.stl`."""
    profile_info = resolve_benchmark_profile(profile_name)
    assert profile_info is not None
    ram_target_mb = float(profile_info["ram_target_mb"])
    ram_hard_mb = float(profile_info["ram_hard_ceiling_mb"])
    rss_map = dict(rss_mb_by_mode or {})

    entries: List[Dict[str, Any]] = []
    for mode_name, mesh_path in modes:
        mode_render_dir = (Path(render_out_dir) / mode_name) if render_out_dir is not None else None
        cad_res = evaluate_mesh_against_cad_ground_truth(
            mesh_path,
            gt_cad_path,
            gt_body_index=gt_body_index,
            calibrated=calibrated,
            sample_count=sample_count,
            render_out_dir=mode_render_dir,
            seed=seed,
        )
        peak_rss = rss_map.get(mode_name)
        mode_failures = list(cad_res.get("failures") or [])
        mode_warnings: List[str] = []
        rss_passed = True
        if peak_rss is not None:
            if float(peak_rss) > ram_hard_mb:
                rss_passed = False
                mode_failures.append(
                    f"peak_rss_mb {float(peak_rss):.1f} > {profile_info['profile']} hard ceiling {ram_hard_mb:.1f} MiB"
                )
            elif float(peak_rss) > ram_target_mb:
                mode_warnings.append(
                    f"peak_rss_mb {float(peak_rss):.1f} > target {ram_target_mb:.1f} MiB (within {ram_hard_mb:.1f} MiB hard ceiling)"
                )

        med_mm = float(cad_res.get("median_mm", cad_res.get("normalized_median_mm", 999.0)))
        p95_mm = float(cad_res.get("p95_mm", cad_res.get("normalized_p95_mm", 999.0)))
        dimple_rms = float(cad_res.get("local_dimple_rms_mm", 0.0))
        norm_p95 = float(cad_res.get("normal_angle_p95_deg", 0.0))
        micro_ret = float(cad_res.get("micro_feature_retention_pct", 100.0))
        strict_scale = float(cad_res.get("strict_scale_err_pct", 0.0))

        composite_error = round(
            med_mm
            + 0.25 * p95_mm
            + 4.0 * dimple_rms
            + 0.02 * norm_p95
            + 0.02 * max(0.0, 100.0 - micro_ret)
            + (0.25 * strict_scale if calibrated else 0.0),
            4,
        )
        mode_passed = len(mode_failures) == 0 and rss_passed
        entries.append(
            {
                "mode": mode_name,
                "mesh_path": str(Path(mesh_path)),
                "passed": mode_passed,
                "rss_passed": rss_passed,
                "peak_rss_mb": round(float(peak_rss), 2) if peak_rss is not None else None,
                "composite_error": composite_error,
                "median_mm": round(med_mm, 4),
                "p95_mm": round(p95_mm, 4),
                "normal_angle_p95_deg": round(norm_p95, 3),
                "local_dimple_rms_mm": round(dimple_rms, 4),
                "micro_feature_retention_pct": round(micro_ret, 2),
                "strict_scale_err_pct": round(strict_scale, 4),
                "failures": mode_failures,
                "warnings": mode_warnings,
                "evaluation": cad_res,
            }
        )

    entries.sort(
        key=lambda e: (
            0 if e["rss_passed"] else 1,
            0 if e["passed"] else 1,
            float(e["composite_error"]),
            str(e["mode"]),
        )
    )
    for idx, entry in enumerate(entries, start=1):
        entry["rank"] = idx

    all_passed = all(e["passed"] for e in entries)
    any_rss_breach = any(not e["rss_passed"] for e in entries)
    winner = entries[0]["mode"] if entries else None
    summary = (
        f"[compare-wave3-modes profile={profile_info['profile']} "
        f"(<= {ram_hard_mb / 1024.0:.1f} GB hard)] winner={winner} "
        f"({sum(1 for e in entries if e['passed'])}/{len(entries)} passed, "
        f"rss_breach={'YES' if any_rss_breach else 'NO'})"
    )
    return {
        "gt_cad": str(Path(gt_cad_path)),
        "calibrated": bool(calibrated),
        "profile": profile_info,
        "winner": winner,
        "all_passed": all_passed,
        "any_rss_breach": any_rss_breach,
        "summary": summary,
        "modes": entries,
    }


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

    # 6. compare-wave3-modes
    p_w3 = sub.add_parser(
        "compare-wave3-modes",
        help="Score multiple Wave 3 capture modes apples-to-apples against a real CAD .3mf/.stl.",
    )
    p_w3.add_argument("--gt-cad", required=True, type=Path)
    p_w3.add_argument("--gt-body-index", type=int, default=None)
    p_w3.add_argument(
        "--mode",
        action="append",
        required=True,
        help="Capture mode entry as 'name=path/to/mesh.stl' (repeatable).",
    )
    p_w3.add_argument(
        "--rss-mb",
        action="append",
        default=[],
        help="Optional peak RSS MiB per mode as 'name=float_mb' (repeatable).",
    )
    p_w3.add_argument("--calibrated", action="store_true")
    p_w3.add_argument("--samples", type=int, default=25_000)
    p_w3.add_argument("--seed", type=int, default=42)
    p_w3.add_argument("--profile", choices=VALID_PROFILES, default="rackmac_m1_pro_16gb")
    p_w3.add_argument("--render-out-dir", type=Path, default=None)
    p_w3.add_argument("--out-json", type=Path, default=None)
    p_w3.add_argument("--gate", action="store_true", help="Exit non-zero if any mode fails QA or RSS ceiling.")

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

    if args.cmd == "compare-wave3-modes":
        mode_specs = _parse_mode_entries(args.mode)
        rss_map = _parse_rss_entries(args.rss_mb)
        report = compare_wave3_modes(
            args.gt_cad,
            mode_specs,
            rss_mb_by_mode=rss_map,
            gt_body_index=args.gt_body_index,
            calibrated=args.calibrated,
            sample_count=args.samples,
            seed=args.seed,
            profile_name=args.profile,
            render_out_dir=args.render_out_dir,
        )
        print(report["summary"], file=sys.stderr)
        if args.out_json is not None:
            args.out_json.parent.mkdir(parents=True, exist_ok=True)
            args.out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0 if (not args.gate or report["all_passed"]) else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
