# SPDX-License-Identifier: AGPL-3.0-or-later
"""The run ledger: an append-only history of iterations, tool verdicts with file hashes, and reviews."""

from __future__ import annotations

from datetime import datetime, timezone
import functools
import inspect
import json
import os
from pathlib import Path
import typing
from typing import Any, Callable, Iterable

from meshkit.evidence import file_record, file_sha256, gate, split_files, toolkit_hash, unify_verdict
from meshkit.io_utils import to_json_safe
from meshkit.spec import load_spec, open_questions, spec_key

META_FILENAME = "run_meta.json"
LEDGER_FILENAME = "ledger.jsonl"

STACKED_DEPTH_ESCALATION_THRESHOLD = 3
CONSECUTIVE_QA_FAILURE_THRESHOLD = 2
PARAMETRIC_REBUILD_QA_FAILURE_THRESHOLD = 5


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_path_str(path_val: str | Path) -> str:
    raw = str(path_val).strip()
    if not raw:
        return ""
    return os.path.normpath(os.path.expanduser(raw))


def _normalize_source_files(source_files: str | Path | Iterable[str | Path]) -> list[str]:
    if isinstance(source_files, (str, Path)):
        items: Iterable[str | Path] = [source_files]
    else:
        items = source_files

    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        norm = _normalize_path_str(item)
        if norm and norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    return normalized


def _path_matches_any_source(base_input: str | Path | None, source_files: list[str]) -> bool:
    if base_input is None:
        return False
    norm_base = _normalize_path_str(base_input)
    if not norm_base:
        return False

    try:
        resolved_base = str(Path(norm_base).resolve())
    except OSError:
        resolved_base = norm_base

    for src in source_files:
        norm_src = _normalize_path_str(src)
        if norm_base == norm_src:
            return True
        try:
            if resolved_base == str(Path(norm_src).resolve()):
                return True
        except OSError:
            continue
    return False


def _read_meta(run_path: Path) -> dict[str, Any]:
    meta_path = run_path / META_FILENAME
    if not meta_path.is_file():
        raise FileNotFoundError(
            f"Run metadata not found at {meta_path}. Initialize the run first with init_run()."
        )
    with meta_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _read_ledger_events(run_path: Path) -> list[dict[str, Any]]:
    ledger_path = run_path / LEDGER_FILENAME
    if not ledger_path.is_file():
        raise FileNotFoundError(
            f"Ledger file not found at {ledger_path}. Initialize the run first with init_run()."
        )
    events: list[dict[str, Any]] = []
    with ledger_path.open("r", encoding="utf-8") as fh:
        for line_no, raw_line in enumerate(fh, start=1):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                events.append(json.loads(stripped))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed JSONL at {ledger_path}:{line_no}: {exc}") from exc
    return events


def _build_escalation_reason(
    stacked_depth: int,
    consecutive_qa_failures: int,
    *,
    qa_failure_threshold: int = CONSECUTIVE_QA_FAILURE_THRESHOLD,
) -> str | None:
    reasons: list[str] = []
    if stacked_depth >= STACKED_DEPTH_ESCALATION_THRESHOLD:
        reasons.append(
            f"stacked_depth reached {stacked_depth} (>= {STACKED_DEPTH_ESCALATION_THRESHOLD} "
            "consecutive derived-output edits)"
        )
    if consecutive_qa_failures >= qa_failure_threshold:
        reasons.append(
            f"consecutive_qa_failures reached {consecutive_qa_failures} "
            f"(>= {qa_failure_threshold} consecutive QA failures)"
        )
    if not reasons:
        return None
    trigger_text = " and ".join(reasons)
    if stacked_depth == 0:
        return (
            f"Escalation triggered: {trigger_text}. Re-examine the parametric CAD script and "
            "spec assumptions against the original scan/CAD source files before another build pass."
        )
    return (
        f"Escalation triggered: {trigger_text}. Stop stacking mesh patches on derived outputs; "
        "consolidate all geometry edits into a single clean rebuild script starting from the "
        "original scan/CAD source files."
    )


def append_event(run_dir: str | Path, event: dict[str, Any]) -> dict[str, Any]:
    """Append one event to the ledger. Nothing in the toolkit ever rewrites or removes an event."""
    event = to_json_safe({"event": event.pop("event"), "timestamp": _utc_now_iso(), **event})
    with (Path(run_dir) / LEDGER_FILENAME).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event) + "\n")
    return event


def init_run(
    run_dir: str | Path,
    part_name: str,
    source_files: str | Path | Iterable[str | Path],
    spec_dict: dict[str, Any] | None = None,
    spec_path: str | Path | None = None,
    builder: str | None = None,
    update: bool = False,
) -> dict[str, Any]:
    """Start a run, or resume it when the same run already exists. History is never erased.

    A second call with different data is refused unless `update` is true, which records the change as an event.
    `spec_path` points to the part spec (see meshkit.spec); it is validated here and its open questions are
    returned so they reach the user before anything is built.
    """
    run_path = Path(run_dir)
    meta_path = run_path / META_FILENAME
    ledger_path = run_path / LEDGER_FILENAME
    questions: list[str] = []
    if spec_path is not None:
        spec = load_spec(spec_path)
        questions = open_questions(spec)

    data = to_json_safe(
        {
            "part_name": str(part_name),
            "source_files": _normalize_source_files(source_files),
            "spec_dict": spec_dict if spec_dict is not None else {},
            **({"spec_path": str(Path(spec_path).expanduser().resolve())} if spec_path is not None else {}),
        }
    )
    resumed = ledger_path.is_file() and ledger_path.stat().st_size > 0
    if resumed:
        meta = _read_meta(run_path)
        _read_ledger_events(run_path)  # a damaged ledger is an error, not a reason to start over
        changed = {k: {"old": meta.get(k), "new": v} for k, v in data.items() if v not in (meta.get(k), {}) }
        if changed and not update:
            raise ValueError(
                f"{run_path} already holds a run with different {', '.join(changed)}. Use another run_dir, or repeat with "
                "update=true to record the change; the history is kept either way."
            )
        meta.update({k: c["new"] for k, c in changed.items()})
        _write_meta(meta_path, meta)
        event = {"event": "update" if changed else "resume", **({"changed": changed} if changed else {})}
    else:
        run_path.mkdir(parents=True, exist_ok=True)
        meta = {**data, "created_at": _utc_now_iso()}
        _write_meta(meta_path, meta)
        event = {"event": "init", **data}
    append_event(run_path, {**event, **({"asked": questions} if questions else {}), **({"builder": builder} if builder else {})})

    return to_json_safe(
        {
            "run_dir": str(run_path),
            "meta_path": str(meta_path),
            "ledger_path": str(ledger_path),
            **meta,
            "resumed": resumed,
            "ask_user_before_building": questions,
        }
    )


def _write_meta(meta_path: Path, meta: dict[str, Any]) -> None:
    tmp = meta_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, meta_path)


def run_spec(run_dir: str | Path) -> dict[str, Any] | None:
    """The validated part spec of a run, read from its file as it is now; None when the run has no spec file."""
    path = _read_meta(Path(run_dir)).get("spec_path")
    return load_spec(path) if path else None


def builders(events: Iterable[dict[str, Any]]) -> list[str]:
    """Everyone recorded as having built or logged this part."""
    return sorted({str(e["builder"]).strip() for e in events if e.get("builder") and str(e["builder"]).strip()})


# ---------------------------------------------------------------------------
# Tool results
# ---------------------------------------------------------------------------

# Results of these tools decide whether an iteration passed and count towards escalation.
GATE_TOOLS = ("qa_preflight", "qa_audit", "qa_fit", "qa_mating_fit", "bambu_slice")
MESH_TOOLS = ("qa_preflight", "qa_audit")  # checks of the mesh itself; ledger_log --mesh narrows only these


def record_check(
    run_dir: str | Path,
    tool: str,
    result: dict[str, Any] | None,
    inputs: Iterable[dict[str, Any]],
    outputs: Iterable[dict[str, Any]],
    params: dict[str, Any],
    key: str,
    error: str | None = None,
) -> dict[str, Any]:
    """Append a tool's own verdict, with the hashes of the files it read and wrote."""
    verdict = gate(result or {})
    passed = error is None and verdict is not False
    blocking = [error] if error else list((result or {}).get("blocking") or [])
    if not passed and not blocking:
        blocking = [str((result or {}).get("error") or f"{tool} reported a failure")]
    return append_event(
        run_dir,
        {
            "event": "check",
            "tool": tool,
            "passed": passed,
            "blocking": blocking,
            "warnings": list((result or {}).get("warnings") or []),
            "exceptions": list((result or {}).get("declared_exceptions") or []),
            "params": params,
            "inputs": list(inputs),
            "outputs": list(outputs),
            "spec_key": key,
            "toolkit": toolkit_hash(),
        },
    )


def reusable_result(run_dir: str | Path, fn: Callable[..., dict[str, Any]], kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """The recorded pass that makes running this tool again pointless, or None.

    Only the newest result for exactly these files, settings, spec values and toolkit version counts, and only when
    everything it read and wrote is still on disk unchanged.
    """
    sig = inspect.signature(fn)
    spec = run_spec(run_dir) if "spec_path" in sig.parameters else None
    in_paths, out_paths, params = split_files(kwargs)
    params = to_json_safe({k: v for k, v in params.items() if v != sig.parameters[k].default})
    inputs = [file_record(p) for p in in_paths]
    outputs = {file_record(p)["path"] for p in out_paths}
    return latest_unchanged(run_dir, fn.__name__, inputs, outputs, params, spec_key(spec, fn.__name__))


def latest_unchanged(
    run_dir: str | Path, tool: str, inputs: list[dict[str, Any]], outputs: set[str], params: dict[str, Any], key: str
) -> dict[str, Any] | None:
    n = len(inputs)
    same = [
        e
        for e in _read_ledger_events(Path(run_dir))
        if e.get("event") == "check" and e["tool"] == tool and e["params"] == params
        and [r["path"] for r in e["inputs"][:n]] == [r["path"] for r in inputs]
        and (not outputs or not e["outputs"] or outputs & {r["path"] for r in e["outputs"]})
    ]
    if not same:
        return None
    e = same[-1]
    files = [*e["inputs"], *e["outputs"]]
    if not e["passed"] or e["spec_key"] != key or e["toolkit"] != toolkit_hash():
        return None
    # Outputs that were asked for but never written (a close-up sheet without defects) are not in the record.
    if [r["sha256"] for r in inputs] != [r["sha256"] for r in e["inputs"][:n]] or any(file_record(r["path"]) != r for r in files):
        return None
    written = {r["path"] for r in e["outputs"]}
    return e if all(p in written or not Path(p).exists() for p in outputs) else None


def recorded(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Give a tool a `run_dir` option that records its verdict and file hashes in the run's ledger.

    A tool with a `spec_path` option uses the run's spec when none is given. Files a tool uses beyond its path
    arguments are named in its result as `input_files` / `output_files`.
    """
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args: Any, run_dir: str | None = None, **kwargs: Any) -> dict[str, Any]:
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        call = dict(bound.arguments)
        if run_dir is None:
            return fn(**call)
        meta = _read_meta(Path(run_dir))
        if "spec_path" in sig.parameters and call["spec_path"] is None:
            call["spec_path"] = meta.get("spec_path")
        spec = load_spec(call["spec_path"]) if call.get("spec_path") else None
        in_paths, out_paths, params = split_files(call)
        params = {k: v for k, v in params.items() if v != sig.parameters[k].default}
        # Hash inputs before the run: a file that changes while the tool works must not inherit the result.
        before = [file_record(p) for p in in_paths]
        key = spec_key(spec, fn.__name__)
        try:
            result = unify_verdict(fn(**call))
        except Exception as exc:
            record_check(run_dir, fn.__name__, None, before, [], params, key, f"{type(exc).__name__}: {exc}"[:600])
            raise
        before += [file_record(p) for p in result.get("input_files") or [] if str(Path(p).expanduser().resolve()) not in {r["path"] for r in before}]
        after = {r["path"]: r for r in (file_record(p) for p in [*out_paths, *(result.get("output_files") or [])])}
        event = record_check(run_dir, fn.__name__, result, before, [r for r in after.values() if r["sha256"]], params, key)
        result["recorded_in"] = str(Path(run_dir) / LEDGER_FILENAME)
        if fn.__name__ in GATE_TOOLS and not event["passed"]:
            status = get_ledger_status(run_dir)
            if status["escalate_fresh_rebuild"]:
                result["escalation"] = status["escalation_reason"]
        return result

    # Real types, not strings: the MCP schema is read from this signature outside this module.
    hints = {**typing.get_type_hints(fn), "run_dir": str | None}
    option = inspect.Parameter("run_dir", inspect.Parameter.KEYWORD_ONLY, default=None)
    params = [p.replace(annotation=hints[p.name]) for p in [*sig.parameters.values(), option]]
    wrapper.__signature__ = sig.replace(parameters=params, return_annotation=hints["return"])  # type: ignore[attr-defined]
    wrapper.__annotations__ = hints
    return wrapper


def _failed_attempts(events: list[dict[str, Any]]) -> int:
    """Distinct failed attempts by gate tools since the last iteration that passed.

    Checking the same file again with the same spec is one attempt. A pass clears the attempts on that file only, so a
    pass on some other file clears nothing; a file saved under a new name each time still counts once per name.
    """
    last_ok = max((i for i, e in enumerate(events) if e.get("event") == "iteration" and e.get("qa_passed")), default=-1)
    per_file: dict[tuple[str, str], set[str]] = {}
    for e in events[last_ok + 1 :]:
        if e.get("event") != "check" or e.get("tool") not in GATE_TOOLS:
            continue
        files = [r for r in e["inputs"] if r.get("sha256")]
        if not files or (e["tool"] not in MESH_TOOLS and not Path(files[0]["path"]).exists()):
            continue
        group = per_file.setdefault((e["tool"], files[0]["path"]), set())
        if e["passed"]:
            group.clear()
        else:
            group.add("|".join(sorted(r["sha256"] for r in files)) + e.get("spec_key", ""))
    per_tool: dict[str, int] = {}
    for (tool, _), group in per_file.items():
        per_tool[tool] = per_tool.get(tool, 0) + len(group)
    return max(per_tool.values(), default=0)


def _tool_verdict(events: list[dict[str, Any]], mesh_path: str | Path | None = None) -> tuple[bool | None, list[str]]:
    """What the gate tools say: the latest result per tool and file over the whole run.

    A failure stands until a newer result on the same file passes, or (gates other than the mesh checks) the file is gone; a pass on another file does not clear it. When the
    iteration names its mesh, the mesh checks (qa_preflight, qa_audit) count only on that mesh as it is now (the way out
    of an abandoned scratch file); the other gates keep their latest result on every file, so a failed slice of the
    fenced copy or the plate still counts. No mesh check on that mesh means no verdict.
    """
    checks = [e for e in events if e.get("event") == "check" and e.get("tool") in GATE_TOOLS and e["inputs"]]
    if mesh_path is not None:
        sha = file_sha256(mesh_path) if Path(mesh_path).is_file() else None
        on_mesh = [e for e in checks if e["tool"] in MESH_TOOLS and sha and e["inputs"][0].get("sha256") == sha]
        if not on_mesh:
            return None, []
        checks = [e for e in checks if e["tool"] not in MESH_TOOLS or e in on_mesh]
    # A gate result on a derived file that no longer exists (the fence or plate was dropped) is history, not a verdict;
    # verify_bundle still refuses a missing deliverable.
    checks = [e for e in checks if e["tool"] in MESH_TOOLS or Path(e["inputs"][0]["path"]).exists()]
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for e in checks:
        latest[(e["tool"], e["inputs"][0]["path"])] = e
    if not latest:
        return None, []
    failed = [f"{t} on {Path(p).name}: {e['blocking'][0]}" for (t, p), e in latest.items() if not e["passed"]]
    return not failed, failed


def log_iteration(
    run_dir: str | Path,
    version_tag: str,
    base_input: str | Path,
    operations_summary: str,
    qa_passed: bool | None = None,
    deviation_metrics: dict[str, Any] | None = None,
    judge_verdict: Any = None,
    notes: str = "",
    fresh_rebuild: bool = False,
    builder: str | None = None,
    mesh_path: str | Path | None = None,
    parametric_rebuild: bool = False,
) -> dict[str, Any]:
    """Append an iteration entry to ledger.jsonl and evaluate fresh-rebuild escalation rules.

    The verdict comes from the recorded tool results: every file's latest result, or only the results on `mesh_path`
    (this iteration's output, as it is now) when it is given. `qa_passed` only matters when no tool was recorded, and
    then the entry says `qa_source: claimed`; it can make a verdict worse but never better than the tools say. Logging
    again without a new check does not count another failure.
    """
    run_path = Path(run_dir)
    meta = _read_meta(run_path)
    events = _read_ledger_events(run_path)

    iterations = [e for e in events if e.get("event") == "iteration"]
    prev = iterations[-1] if iterations else None

    source_files = _normalize_source_files(meta.get("source_files", []))
    norm_base = _normalize_path_str(base_input) if base_input is not None else ""

    rebuilt_from_clean_source = bool(fresh_rebuild) or _path_matches_any_source(norm_base, source_files)

    prev_stacked_depth = int(prev.get("stacked_depth", 0)) if prev else 0
    stacked_depth = 0 if rebuilt_from_clean_source else prev_stacked_depth + 1

    tools_say, tool_failures = _tool_verdict(events, mesh_path)
    if tools_say is None and mesh_path is not None:
        raise ValueError(f"No tool result is recorded on {mesh_path} as it is now. Run qa_preflight on it with run_dir first.")
    if tools_say is None and qa_passed is None:
        raise ValueError("No tool result is recorded for this iteration. Run qa_preflight with run_dir first, or state qa_passed.")
    verdict = bool(qa_passed) if tools_say is None else bool(tools_say and qa_passed is not False)
    prev_failures = int(prev.get("consecutive_qa_failures", 0)) if prev else 0
    if verdict:
        consecutive_qa_failures = 0
    elif tools_say is None:  # only claims, no tool results to count attempts from
        consecutive_qa_failures = prev_failures + 1
    else:  # distinct failed attempts; logging again without a new check adds none
        consecutive_qa_failures = max(1, _failed_attempts(events))

    qa_failure_threshold = (
        PARAMETRIC_REBUILD_QA_FAILURE_THRESHOLD
        if (rebuilt_from_clean_source and parametric_rebuild)
        else CONSECUTIVE_QA_FAILURE_THRESHOLD
    )
    escalation_reason = _build_escalation_reason(
        stacked_depth,
        consecutive_qa_failures,
        qa_failure_threshold=qa_failure_threshold,
    )
    return append_event(
        run_path,
        {
            "event": "iteration",
            "iteration_index": len(iterations) + 1,
            "version_tag": str(version_tag),
            "base_input": norm_base,
            **({"mesh": {"path": str(mesh_path), "sha256": file_sha256(mesh_path)}} if mesh_path is not None else {}),
            "operations_summary": operations_summary,
            "qa_passed": verdict,
            "qa_source": "claimed" if tools_say is None else "tools",
            **({"claimed_qa_passed": bool(qa_passed)} if tools_say is not None and qa_passed is not None and bool(qa_passed) != tools_say else {}),
            **({"tool_failures": tool_failures} if tool_failures else {}),
            "deviation_metrics": deviation_metrics,
            "judge_verdict": judge_verdict,
            "notes": str(notes) if notes is not None else "",
            "fresh_rebuild": bool(fresh_rebuild),
            "parametric_rebuild": bool(parametric_rebuild),
            "rebuilt_from_clean_source": rebuilt_from_clean_source,
            "stacked_depth": stacked_depth,
            "consecutive_qa_failures": consecutive_qa_failures,
            "escalate_fresh_rebuild": escalation_reason is not None,
            "escalation_reason": escalation_reason,
            **({"builder": builder} if builder else {}),
        },
    )


def get_ledger_status(run_dir: str | Path) -> dict[str, Any]:
    """Summarize a run: iterations, escalation status, latest verdicts, and the latest result per tool and file."""
    run_path = Path(run_dir)
    meta = _read_meta(run_path)
    events = _read_ledger_events(run_path)

    iterations = [e for e in events if e.get("event") == "iteration"]
    latest = iterations[-1] if iterations else None
    depth = int(latest.get("stacked_depth", 0)) if latest else 0
    failures = max(int(latest.get("consecutive_qa_failures", 0)) if latest else 0, _failed_attempts(events))
    is_clean_parametric = bool(
        latest and latest.get("rebuilt_from_clean_source") and latest.get("parametric_rebuild")
    )
    qa_failure_threshold = (
        PARAMETRIC_REBUILD_QA_FAILURE_THRESHOLD
        if is_clean_parametric
        else CONSECUTIVE_QA_FAILURE_THRESHOLD
    )
    reason = _build_escalation_reason(depth, failures, qa_failure_threshold=qa_failure_threshold)

    checks: dict[tuple[str, str], dict[str, Any]] = {}
    for e in events:
        if e.get("event") == "check":
            name = Path(e["inputs"][0]["path"]).name if e["inputs"] else ""
            checks[(e["tool"], name)] = {
                "tool": e["tool"],
                "file": name,
                "passed": e["passed"],
                "blocking": e["blocking"][:3],
                "timestamp": e["timestamp"],
            }
    reviews = [e for e in events if e.get("event") == "review"]
    return to_json_safe(
        {
            "run_dir": str(run_path),
            "part_name": meta.get("part_name"),
            "source_files": meta.get("source_files", []),
            "spec_path": meta.get("spec_path"),
            "spec_dict": meta.get("spec_dict", {}),
            "created_at": meta.get("created_at"),
            "builders": builders(events),
            "iteration_count": len(iterations),
            "latest_version": latest.get("version_tag") if latest else None,
            "stacked_depth": depth,
            "consecutive_qa_failures": failures,
            "escalate_fresh_rebuild": reason is not None,
            "escalation_reason": reason,
            "latest_qa_passed": latest.get("qa_passed") if latest else None,
            "latest_qa_source": latest.get("qa_source", "claimed") if latest else None,
            "latest_judge_verdict": latest.get("judge_verdict") if latest else None,
            "latest_checks": list(checks.values()),
            "latest_review": {k: reviews[-1][k] for k in ("reviewer", "verdict", "timestamp")} if reviews else None,
            "latest_iteration": latest,
            "iterations": iterations,
        }
    )
