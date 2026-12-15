#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""CLI wrapper for meshkit.ledger (init, log, status, verify-bundle)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any


def _ensure_meshkit_env() -> None:
    """Ensure meshkit is importable, re-execing into the workspace meshkit venv if needed."""
    workspace_root = Path(__file__).resolve().parents[4]
    venv_python = workspace_root / "tools" / "meshkit" / ".venv" / "bin" / "python"
    src_dir = workspace_root / "tools" / "meshkit" / "src"

    try:
        import meshkit.ledger  # noqa: F401
        return
    except ImportError:
        pass

    if venv_python.is_file() and Path(sys.executable).resolve() != venv_python.resolve():
        os.execv(str(venv_python), [str(venv_python), str(Path(__file__).resolve()), *sys.argv[1:]])

    if src_dir.is_dir() and str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))


_ensure_meshkit_env()

from meshkit.bundle import verify_deliverables_bundle  # noqa: E402
from meshkit.ledger import get_ledger_status, init_run, log_iteration  # noqa: E402


def _load_optional_json(
    json_str: str | None,
    json_file: str | None,
    label: str,
) -> dict[str, Any] | None:
    if json_str and json_file:
        raise ValueError(f"Specify at most one of --{label}-json or --{label}-file.")
    if json_file:
        with Path(json_file).open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError(f"--{label}-file must contain a JSON object.")
        return data
    if json_str:
        data = json.loads(json_str)
        if not isinstance(data, dict):
            raise ValueError(f"--{label}-json must be a JSON object.")
        return data
    return None


def _parse_judge_verdict(raw: str | None) -> Any:
    if raw is None:
        return None
    stripped = raw.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            return raw
    return raw


def _emit(payload: dict[str, Any], as_json: bool, formatter) -> None:
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(formatter(payload))


def _fmt_init(data: dict[str, Any]) -> str:
    lines = [
        f"{'Resumed' if data['resumed'] else 'Initialized'} run: {data['part_name']}",
        f"  run_dir:      {data['run_dir']}",
        f"  source_files: {', '.join(data['source_files'])}",
        f"  created_at:   {data['created_at']}",
        *(f"  ASK THE USER: {q}" for q in data["ask_user_before_building"]),
    ]
    return "\n".join(lines)


def _fmt_log(data: dict[str, Any]) -> str:
    lines = [
        f"Logged iteration #{data['iteration_index']} ({data['version_tag']})",
        f"  base_input:                {data['base_input']}",
        f"  rebuilt_from_clean_source: {data['rebuilt_from_clean_source']}",
        f"  qa_passed:                 {data['qa_passed']}",
        f"  stacked_depth:             {data['stacked_depth']}",
        f"  consecutive_qa_failures:   {data['consecutive_qa_failures']}",
        f"  escalate_fresh_rebuild:    {data['escalate_fresh_rebuild']}",
    ]
    if data.get("judge_verdict") is not None:
        lines.append(f"  judge_verdict:             {data['judge_verdict']}")
    if data.get("escalation_reason"):
        lines.append(f"  ESCALATION:                {data['escalation_reason']}")
    return "\n".join(lines)


def _fmt_status(data: dict[str, Any]) -> str:
    lines = [
        f"Ledger Status: {data.get('part_name')} ({data['run_dir']})",
        f"  source_files:            {', '.join(data.get('source_files', []))}",
        f"  iterations:              {data['iteration_count']}",
        f"  latest_version:          {data['latest_version']}",
        f"  latest_qa_passed:        {data['latest_qa_passed']}",
        f"  latest_judge_verdict:    {data['latest_judge_verdict']}",
        f"  stacked_depth:           {data['stacked_depth']}",
        f"  consecutive_qa_failures: {data['consecutive_qa_failures']}",
        f"  escalate_fresh_rebuild:  {data['escalate_fresh_rebuild']}",
    ]
    if data.get("escalation_reason"):
        lines.append(f"  ESCALATION:              {data['escalation_reason']}")
    return "\n".join(lines)


def _fmt_verify(data: dict[str, Any]) -> str:
    verdict = "PASS" if data["ok"] else "FAIL"
    lines = [
        f"Deliverables Bundle Verification: {verdict}",
        f"  output_dir: {data['output_dir']}",
        f"  prefix:     {data['prefix']}",
        f"  qa_ok:      {data['qa_ok']}",
    ]
    lines += [f"  BLOCKING: {b}" for b in data["blocking"]] + [f"  warning:  {w}" for w in data["warnings"]]
    if data["found"]:
        lines.append("  found:")
        for key, path_str in data["found"].items():
            lines.append(f"    - {key}: {path_str}")
    return "\n".join(lines)


def _add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pipeline_ledger.py",
        description="Manage scan-to-print iteration ledgers, fresh-rebuild escalations, and deliverable bundle checks.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit machine-readable JSON output.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = subparsers.add_parser("init", help="Initialize a pipeline run directory and ledger.")
    p_init.add_argument("--run-dir", required=True, help="Directory to store run_meta.json and ledger.jsonl.")
    p_init.add_argument("--part-name", required=True, help="Name of the part being engineered.")
    p_init.add_argument(
        "--source",
        dest="source_files",
        action="extend",
        nargs="+",
        required=True,
        help="Clean original source scan/CAD file path(s). Repeatable.",
    )
    p_init.add_argument("--spec-path", default=None, help="The part spec file (references/part-spec.md); needed by verify-bundle.")
    p_init.add_argument("--spec-json", default=None, help="Free-form notes as a JSON object (not a part spec).")
    p_init.add_argument("--spec-file", default=None, help="Free-form notes from a JSON file (not a part spec).")
    p_init.add_argument("--builder", default=None, help="Who builds this part; the reviewer must be someone else.")
    p_init.add_argument("--update", action="store_true", help="Record a changed part name, source or spec path on an existing run.")
    _add_json_flag(p_init)

    # log
    p_log = subparsers.add_parser("log", help="Log a pipeline iteration and evaluate escalation rules.")
    p_log.add_argument("--run-dir", required=True, help="Existing run directory.")
    p_log.add_argument("--version", "--version-tag", dest="version_tag", required=True, help="Iteration version tag (e.g. v1, v2).")
    p_log.add_argument("--base-input", required=True, help="Input mesh/CAD path this iteration started from.")
    p_log.add_argument("--mesh", dest="mesh_path", default=None, help="This iteration's output mesh: qa_preflight/qa_audit count only on it (as it is now); other checks count on every file.")
    p_log.add_argument(
        "--ops",
        "--operations-summary",
        dest="operations_summary",
        required=True,
        help="Concise summary of geometric operations performed.",
    )
    qa_group = p_log.add_mutually_exclusive_group()
    qa_group.add_argument("--qa-passed", dest="qa_passed", action="store_true", default=None, help="Claim that QA passed; only used when no tool result is recorded.")
    qa_group.add_argument("--qa-failed", dest="qa_passed", action="store_false", default=None, help="Mark iteration QA as failed.")
    p_log.add_argument("--deviation-json", default=None, help="Optional JSON object with scan deviation metrics.")
    p_log.add_argument("--deviation-file", default=None, help="Optional JSON file with scan deviation metrics.")
    p_log.add_argument("--judge-verdict", default=None, help="Optional visual judge verdict (string or JSON).")
    p_log.add_argument("--notes", default="", help="Optional freeform iteration notes.")
    p_log.add_argument(
        "--fresh-rebuild",
        action="store_true",
        default=False,
        help="Explicitly mark this iteration as a clean fresh rebuild from original sources.",
    )
    _add_json_flag(p_log)

    # status
    p_status = subparsers.add_parser("status", help="Show summarized ledger status and escalation state.")
    p_status.add_argument("--run-dir", required=True, help="Existing run directory.")
    _add_json_flag(p_status)

    # verify-bundle
    p_verify = subparsers.add_parser("verify-bundle", help="Verify the final deliverables against the spec, the recorded checks and the review.")
    p_verify.add_argument("--output-dir", required=True, help="Directory containing final deliverable artifacts.")
    p_verify.add_argument("--prefix", default=None, help="Deliverable filename prefix (default: from the spec).")
    p_verify.add_argument(
        "--require-step",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Require <prefix>.step even when the spec does not name it.",
    )
    p_verify.add_argument(
        "--require-light",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Require <prefix>_light.3mf even when the spec does not name it.",
    )
    p_verify.add_argument(
        "--require-renders",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Require the hero and views renders even when the spec does not name them.",
    )
    p_verify.add_argument(
        "--run-dir",
        default=None,
        help="Run directory with the spec and the recorded checks; without it nothing can be verified.",
    )
    _add_json_flag(p_verify)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))

    try:
        if args.command == "init":
            spec_dict = _load_optional_json(args.spec_json, args.spec_file, "spec")
            result = init_run(
                run_dir=args.run_dir,
                part_name=args.part_name,
                source_files=args.source_files,
                spec_dict=spec_dict,
                spec_path=args.spec_path,
                builder=args.builder,
                update=args.update,
            )
            _emit(result, as_json, _fmt_init)
            return 0

        if args.command == "log":
            deviation_metrics = _load_optional_json(args.deviation_json, args.deviation_file, "deviation")
            judge_verdict = _parse_judge_verdict(args.judge_verdict)
            result = log_iteration(
                run_dir=args.run_dir,
                version_tag=args.version_tag,
                base_input=args.base_input,
                operations_summary=args.operations_summary,
                qa_passed=args.qa_passed,
                deviation_metrics=deviation_metrics,
                judge_verdict=judge_verdict,
                notes=args.notes,
                fresh_rebuild=args.fresh_rebuild,
                mesh_path=args.mesh_path,
            )
            _emit(result, as_json, _fmt_log)
            return 0

        if args.command == "status":
            result = get_ledger_status(run_dir=args.run_dir)
            _emit(result, as_json, _fmt_status)
            return 0

        if args.command == "verify-bundle":
            result = verify_deliverables_bundle(
                output_dir=args.output_dir,
                prefix=args.prefix,
                require_step=args.require_step,
                require_light=args.require_light,
                require_renders=args.require_renders,
                run_dir=args.run_dir,
            )
            _emit(result, as_json, _fmt_verify)
            return 0 if result["ok"] else 1

        parser.error(f"Unknown command: {args.command}")
        return 2
    except Exception as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
