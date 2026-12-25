# SPDX-License-Identifier: AGPL-3.0-or-later
"""One command per part: build, check, fit, slice, render, shop files, log. Stops at the first blocking failure.

Every step goes through the same recorded tools an agent would call by hand, so the bundle gate sees the same
evidence. A step is skipped only when the run's ledger holds a pass for exactly the files, settings, spec values and
toolkit version of now (`ledger.reusable_result`).
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

import numpy as np

from meshkit.bundle import DELIVERABLE_FILES, _trace, deliverable_path, producer
from meshkit.evidence import file_record, file_sha256, set_aside, set_verdict
from meshkit.io_utils import load_trimesh, to_json_safe
from meshkit.ledger import (
    GATE_TOOLS,
    _read_ledger_events,
    _read_meta,
    get_ledger_status,
    init_run,
    latest_unchanged,
    log_iteration,
    record_check,
    reusable_result,
)
from meshkit.spec import load_spec, open_questions

WEB_PREVIEW_FACES = 100_000
_BESIDE_SCRIPT = {".py", ".json", ".sc", ".sh", ".csv", ".npz", ".npy"}


class Stop(Exception):
    """A step failed; the message is the blocking reason."""


def _same_content(a: Path, b: Path) -> bool:
    """Equal files, or equal geometry: every 3MF export has its own timestamps and random ids."""
    if file_sha256(a) == file_sha256(b):
        return True
    if a.suffix.lower() not in {".3mf", ".stl"}:
        return False
    try:
        ma, mb = (load_trimesh(p, process=False) for p in (a, b))
    except Exception:
        return False
    return np.array_equal(ma.vertices, mb.vertices) and np.array_equal(ma.faces, mb.faces)


def _build_inputs(spec: dict[str, Any], cwd: Path, outputs: list[Path]) -> list[dict[str, Any]]:
    """Files the build depends on: file arguments, data and modules beside them, declared inputs and the sources."""
    args = [cwd / a for a in spec["build"]["command"]]
    files = {p.resolve() for p in args[1:] if p.is_file()}
    if args[0].is_file() and args[0].suffix:
        files.add(args[0].resolve())
    for folder in {p.parent for p in files}:
        files |= {p.resolve() for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _BESIDE_SCRIPT}
    files |= {Path(p) for p in [*spec["build"].get("inputs", []), *spec["sources"]]}
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise Stop(f"build: input files do not exist: {', '.join(sorted(missing))}")
    return [file_record(p) for p in sorted(files - {o.resolve() for o in outputs})]


def _build(spec: dict[str, Any], spec_path: Path, run_dir: Path) -> str:
    """Run the part's own build command. Returns 'ran', 'skipped' or 'unchanged' (same geometry as before)."""
    mesh = Path(spec["build"]["output"])
    out_dir = mesh.parent
    if not spec["build"].get("command"):
        if not mesh.is_file():
            raise Stop(f"build: {mesh} does not exist and the spec has no build.command to make it")
        return "no build command; using the file as it is"
    cad = [deliverable_path(out_dir, spec["prefix"], k) for k in ("step", "sc") if k in spec["deliverables"]]
    targets = [mesh, *cad]
    cwd = spec_path.parent
    command = [sys.executable if i == 0 and a in ("python", "python3") else a for i, a in enumerate(spec["build"]["command"])]
    inputs = _build_inputs(spec, cwd, targets)
    params = {"command": spec["build"]["command"]}
    if "inputs" in spec["build"] and latest_unchanged(run_dir, "build", inputs, {str(mesh.resolve())}, params, ""):
        return "skipped"

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".meshkit_build_") as td:
        kept: dict[Path, Path] = {}
        for t in targets:
            if t.is_file():
                kept[t] = Path(td) / t.name
                os.replace(t, kept[t])

        def fail(reason: str) -> None:
            for t in targets:
                if t.is_file():  # half-finished output of the failed build
                    os.replace(t, t.with_name(t.name + ".failed"))
            for t, old in kept.items():
                os.replace(old, t.with_name(t.name + ".stale"))
            record_check(run_dir, "build", None, inputs, [], params, "", reason)
            raise Stop(f"build: {reason}")

        try:
            # Python trusts a cached .pyc whose source has the same size and mtime second, so an edit made within a
            # second of the last one would build from the old code (-B and PYTHONDONTWRITEBYTECODE still read it). A
            # fresh cache folder per build covers imported helpers too, and writes nothing into the part folder.
            with tempfile.TemporaryDirectory(prefix="meshkit_pyc_") as pycache:
                env = {**os.environ, "PYTHONPYCACHEPREFIX": pycache}
                proc = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
        except OSError as exc:
            fail(f"{command[0]} could not be started: {exc}")
        if proc.returncode != 0:
            fail(f"the command ended with code {proc.returncode}: {(proc.stderr or proc.stdout).strip()[-600:]}")
        if not mesh.is_file() or mesh.stat().st_size == 0:
            fail(f"the command ended normally but did not write {mesh.name}")
        sc = deliverable_path(out_dir, spec["prefix"], "sc")
        if "sc" in spec["deliverables"] and not sc.is_file():
            fail(f"the spec asks for an editable .sc, but the command did not write {sc.name}")

        events = _read_ledger_events(run_dir)
        unchanged = mesh in kept and _same_content(mesh, kept[mesh])
        for t, old in kept.items():
            if t.is_file() and _same_content(t, old):
                os.replace(old, t)
            elif not t.is_file() and unchanged:
                os.replace(old, t)  # e.g. a STEP exported from this same mesh by step_export
            elif producer(events, file_sha256(old)) is None:
                os.replace(old, t.with_name(t.name + ".stale"))  # not ours: keep it, but not under the current name
    record_check(run_dir, "build", {}, inputs, [file_record(t) for t in targets if t.is_file() and _written(t, events, unchanged)], params, "")
    return "ran, geometry unchanged" if unchanged else "ran"


def _written(t: Path, events: list[dict[str, Any]], unchanged: bool) -> bool:
    """A file the build itself wrote, as opposed to a STEP that step_export made from the same mesh earlier."""
    made = producer(events, file_sha256(t))
    return not (unchanged and made is not None and made["tool"] != "build")


def _clear_outdated(spec: dict[str, Any], out_dir: Path, run_dir: Path, mesh: Path) -> list[str]:
    """Rename deliverables that belong to an older mesh. A file nobody recorded is the user's: stop instead."""
    events = _read_ledger_events(run_dir)
    mesh_sha = file_sha256(mesh)
    foreign, outdated = [], []
    for groups in DELIVERABLE_FILES.values():
        for names, _ in groups:
            for n in names:
                p = out_dir / n.format(p=spec["prefix"])
                if not p.is_file() or p.resolve() == mesh.resolve() or n == "{p}.stl" or n == "{p}.3mf":
                    continue
                sha = file_sha256(p)
                if producer(events, sha) is None:
                    foreign.append(p.name)
                elif _trace(events, spec, sha, mesh_sha) is not None:
                    outdated.append(p)
    if foreign:
        raise Stop(
            f"{', '.join(foreign)} in {out_dir} was not written by this run, or was changed by hand since (for example in Bambu Studio). "
            "finish would replace it: move it elsewhere first, and log it with print_log_add if it was printed."
        )
    for p in outdated:
        set_aside(p)
    return [p.name for p in outdated]


def finish_part(
    spec_path: str | Path, run_dir: str | Path, builder: str, ops: str = "", version: str | None = None
) -> dict[str, Any]:
    """Run every step the spec asks for and return a compact summary. See the module docstring for what is skipped."""
    from meshkit.tools import TOOLS, call_tool

    spec_path, run = Path(spec_path).expanduser().resolve(), Path(run_dir).resolve()
    if not str(builder or "").strip():
        raise ValueError("builder is required: the independent reviewer must be someone else.")
    spec = load_spec(spec_path)
    if not spec.get("build"):
        raise ValueError("The spec has no build section, so finish does not know which mesh to make. Add build: {command, inputs, output}.")
    mesh = Path(spec["build"]["output"])
    out_dir, prefix, wanted = mesh.parent, spec["prefix"], spec["deliverables"]

    questions = open_questions(spec)
    first_time = not (run / "ledger.jsonl").is_file()
    # A run started by hand with ledger_init may list other source files (a build script, say); keep them.
    sources = spec["sources"] if first_time else _read_meta(run).get("source_files", [])
    init_run(run, spec["part_name"], sources, spec_path=spec_path, builder=builder)
    steps: dict[str, str] = {}
    blocking: list[str] = []
    warnings: list[str] = []
    numbers: dict[str, Any] = {}
    ran_gate = False

    if questions:
        blocking = [
            "Nothing was built yet: put these points to the user and record each answer in the spec (tag measured, or "
            "confirmed_by_user {value, said}), then run finish again. " + " ".join(questions)
        ]
        return _summary(spec, run, out_dir, steps, blocking, warnings, numbers, questions, None)

    def step(name: str, tool: str, **kwargs: Any) -> dict[str, Any] | None:
        nonlocal ran_gate
        fn = TOOLS[tool].fn
        old = reusable_result(run, fn, kwargs)
        if old is not None:
            steps[name] = "skipped: unchanged since it passed"
            warnings.extend(f"{name}: {w}" for w in old["warnings"])
            return None
        ran_gate = ran_gate or tool in GATE_TOOLS
        try:
            rep = call_tool(tool, **kwargs, run_dir=str(run))
        except Exception as exc:
            steps[name] = "failed"
            raise Stop(f"{name}: {type(exc).__name__}: {exc}"[:800]) from exc
        warnings.extend(f"{name}: {w}" for w in rep.get("warnings") or [])
        if rep.get("passed") is False:
            steps[name] = "failed"
            raise Stop(f"{name}: " + " | ".join(rep.get("blocking") or [rep.get("error") or f"{tool} failed"]))
        steps[name] = "ran"
        return rep

    def target(kind: str) -> str:
        return str(deliverable_path(out_dir, prefix, kind))

    try:
        try:
            steps["build"] = _build(spec, spec_path, run)
        except Stop:
            steps["build"] = "failed"
            raise
        outdated = _clear_outdated(spec, out_dir, run, mesh)
        if outdated:
            steps["set aside as .stale"] = ", ".join(outdated)
        m, bodies = str(mesh), {} if spec["expected_bodies"] == 1 else {"expected_bodies": spec["expected_bodies"]}
        step("check", "qa_preflight", path=m, closeup_png=str(run / f"{prefix}_defects.png"))
        if spec["fit_checks"]:
            step("fit", "qa_fit", path=m)
        if "light" in wanted:
            step("light", "qa_simplify", path=m, out_path=target("light"), **bodies)
        if "step" in wanted and not _made_by_build(target("step"), run):
            step("step", "step_export", path=m, out_path=target("step"), **bodies)
        if "plate" in wanted or "product_info" in wanted:
            to_slice, posed = m, {}
            if spec.get("fence"):
                to_slice, posed = str(run / f"{prefix}_with_fence.3mf"), {"pose_from_spec": False}
                step("fence", "support_fence", path=m, out_path=to_slice)
            rep = step("slice", "bambu_slice", paths=[to_slice], out_3mf=target("plate"), **posed)
            if rep:
                numbers.update({k: rep[k] for k in ("time_h", "used")})
        step("review sheet", "render_sheet", path=m, out_png=str(run / f"{prefix}_review.png"), views="corners", flat=True)
        part_color = (spec.get("material") or {}).get("color")
        col_kw = {"color": part_color} if part_color else {}
        if "renders" in wanted:
            step("renders", "render_studio", path=m, out_prefix=str(out_dir / prefix), **col_kw)
        if "preview_png" in wanted:
            step("preview", "render_shop_preview", path=m, out_png=target("preview_png"), **col_kw)
        if "preview_stl" in wanted:
            faces = len(load_trimesh(m, process=False, merge_vertices=True).faces)
            size = {"target_faces": WEB_PREVIEW_FACES, "max_dev_mm": 0.3} if faces > WEB_PREVIEW_FACES else {}
            step("web mesh", "qa_simplify", path=m, out_path=target("preview_stl"), **size, **bodies)
        if "product_info" in wanted:
            bare = []
            if spec["support"]["strategy"] != "none" or spec.get("fence"):
                bare = [str(run / f"{prefix}_bare_plate.3mf")]
                step("weigh", "bambu_slice", paths=[m], out_3mf=bare[0], bare=True)
            rep = step(
                "shop", "shop_deliverables", mesh_paths=[m], plate_paths=[target("plate")], bare_paths=bare or None,
                out_txt=target("product_info"), out_cost_json=str(out_dir / f"{prefix} - cost.json"),
            )  # fmt: skip
            if rep:
                numbers.update({k: rep[k] for k in ("price_usd", "weight_g")})
    except Stop as exc:
        blocking.append(str(exc))
    if not blocking:  # every output was renewed, so the renamed older ones have done their job
        events = _read_ledger_events(run)
        for p in out_dir.glob("*.stale"):
            if p.name.startswith(prefix) and producer(events, file_sha256(p)):
                p.unlink()

    # A build that never ran has no checks to judge; its failure is already in the ledger.
    logged = None
    if ran_gate or (blocking and steps.get("build") != "failed" and "check" in steps):
        logged = log_iteration(
            run,
            version or f"v{get_ledger_status(run)['iteration_count'] + 1}",
            _base_input(spec, spec_path),
            ops or "finish",
            qa_passed=not blocking,
            fresh_rebuild=_is_fresh(spec, spec_path, run),
            builder=builder,
            mesh_path=mesh if mesh.is_file() else None,
        )
    return _summary(spec, run, out_dir, steps, blocking, warnings, numbers, questions, logged)


def _made_by_build(path: str, run: Path) -> bool:
    if not Path(path).is_file():
        return False
    made = producer(_read_ledger_events(run), file_sha256(path))
    return made is not None and made["tool"] == "build"


def _base_input(spec: dict[str, Any], spec_path: Path) -> str:
    inputs = spec["build"].get("inputs") or spec["sources"]
    if inputs:
        return inputs[0]
    files = [spec_path.parent / a for a in spec["build"].get("command") or [] if (spec_path.parent / a).is_file()]
    return str(files[0] if files else spec["build"]["output"])


def _is_fresh(spec: dict[str, Any], spec_path: Path, run: Path) -> bool:
    """False when the build starts from a mesh that an earlier step of this run wrote: that is a stacked patch."""
    if not spec["build"].get("command"):
        return False
    made = {r["sha256"] for e in _read_ledger_events(run) if e.get("event") == "check" for r in e["outputs"]}
    return not any(Path(p).is_file() and file_sha256(p) in made for p in spec["build"].get("inputs", []))


def _summary(
    spec: dict[str, Any],
    run: Path,
    out_dir: Path,
    steps: dict[str, str],
    blocking: list[str],
    warnings: list[str],
    numbers: dict[str, Any],
    questions: list[str],
    logged: dict[str, Any] | None,
) -> dict[str, Any]:
    if not blocking:
        next_step = f"review_packet {run} {out_dir} --out-json {run / 'review.json'}, then give it to a fresh reviewer."
    elif logged and logged["escalate_fresh_rebuild"]:
        next_step = logged["escalation_reason"]
    else:
        next_step = "Fix the blocking reason in the build script or the spec, then run finish again."
    rep: dict[str, Any] = {"part": spec["part_name"], "out_dir": str(out_dir), "steps": steps}
    if logged:
        rep["version"] = logged["version_tag"]
    rep.update(numbers)
    if questions:
        rep["ask_user"] = questions
    rep["next_step"] = next_step
    return to_json_safe(set_verdict(rep, blocking, list(dict.fromkeys(warnings))))
