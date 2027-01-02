# SPDX-License-Identifier: AGPL-3.0-or-later
"""Preview, accept and undo edits to a project's scan mesh (docs/MESH_EDIT.md).

Accepted edits live in `<project>/mesh_edit/`, outside `output/`, because a rebuild replaces that whole folder.
`output/edited_part_mm.stl` is a copy of the newest one, for printing, extensions and the CAD agent.

State functions here are plain blocking code run in a thread, with one lock per project. Routes broadcast afterwards;
`seq` lets a page drop a message that arrives late.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Optional, Sequence, Set

import numpy as np
import trimesh
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from backend import mesh_edit, mesh_edit_ai
from backend.cad_agent import _decode_png_base64, _require_cad_agent_mutation_gate
from backend.mesh_edit import MeshEditError
from backend.part_models import (
    CALIBRATED_STL,
    EDITED_STL,
    MESH_EDIT_DIR,
    MESH_EDIT_STATE,
    STITCHED_STL,
    has_real_size,
    pick_part_model,
)
from backend.part_names import project_name, with_part_name

logger = logging.getLogger(__name__)

MAX_SELECTIONS = 8
MAX_INSTRUCTIONS = 2000
MAX_TURNS = 12
SIZED_OPS = ("hole", "add_shape")
BUSY = ("planning", "working")

NO_SIZE = "This scan has no real size yet. Set one known dimension first."
STALE = "The model changed since you made this selection. Select the spot again."
GONE_PREVIEW = "This preview is no longer current."

router = APIRouter(prefix="/api/sessions/{session_id}/mesh-edit", tags=["mesh-edit"])

_session_dir: Callable[[str], Path]
_broadcast: Callable[[str, Dict[str, Any]], Awaitable[None]]


def bind(*, session_dir: Callable[[str], Path], broadcast: Callable[[str, Dict[str, Any]], Awaitable[None]]) -> None:
    """Connect this module to the server, which owns project folders and WebSockets."""
    global _session_dir, _broadcast
    _session_dir, _broadcast = session_dir, broadcast


class _Superseded(Exception):
    """The edit being worked on was discarded, replaced, or its project was deleted."""


# ── State on disk ────────────────────────────────────────────────────────────

_LOCKS_GUARD = threading.Lock()
_LOCKS: Dict[Path, threading.RLock] = {}
_WORK_LOCKS: Dict[Path, threading.Lock] = {}
_TASKS: Dict[str, asyncio.Task] = {}
_LIVE_EDITS: Set[str] = set()


def _lock_for(sdir: Path) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(sdir, threading.RLock())


def _work_lock_for(sdir: Path) -> threading.Lock:
    with _LOCKS_GUARD:
        return _WORK_LOCKS.setdefault(sdir, threading.Lock())


def _store(sdir: Path) -> Path:
    return sdir / MESH_EDIT_DIR


def _signature(path: Path) -> Optional[List[Any]]:
    try:
        st = path.stat()
    except OSError:
        return None
    return [path.name, st.st_mtime_ns, st.st_size]


def _scan_signature(sdir: Path) -> List[List[Any]]:
    """Identify the scan that edits belong to. CAD Cleanup improves the same scan, so its file doesn't count."""
    out = sdir / "output"
    return [sig for name in (CALIBRATED_STL, STITCHED_STL) if (sig := _signature(out / name))]


def _current_model(sdir: Path) -> Optional[Path]:
    """The mesh an edit starts from: never rebuilt CAD."""
    model = pick_part_model(sdir / "output", include_cad=False)
    return model.path if model else None


def _new_state() -> Dict[str, Any]:
    return {
        "seq": 0,
        "version": 0,
        "edits": [],
        "pending": None,
        "notice": None,
        "previous": None,
        "scan": None,
        "model": None,
    }


def _copy_into_place(src: Path, dst: Path) -> None:
    tmp = dst.with_name(f".{dst.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copyfile(src, tmp)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def _publish(sdir: Path, state: Dict[str, Any]) -> None:
    """Make `output/` match the newest accepted edit, or remove the edited part when there is none."""
    target = sdir / "output" / EDITED_STL
    if state["edits"]:
        _copy_into_place(_store(sdir) / state["edits"][-1]["file"], target)
    else:
        target.unlink(missing_ok=True)
    model = _current_model(sdir)
    state["model"] = _signature(model) if model else None


def _drop_pending(sdir: Path, state: Dict[str, Any]) -> None:
    pending, state["pending"] = state["pending"], None
    if pending:
        _LIVE_EDITS.discard(pending["edit_id"])
        for name in (f"{pending['edit_id']}.stl", f"{pending['edit_id']}.png"):
            (_store(sdir) / name).unlink(missing_ok=True)


def _explain_dropped_preview(state: Dict[str, Any]) -> None:
    if state["pending"]:
        state["notice"] = state["notice"] or "The model changed, so the preview was removed. Select the spot again."


def _sync(sdir: Path, state: Dict[str, Any]) -> None:
    """Notice what changed outside this module: a new scan, a fresh cleanup, or a server restart."""
    scan = _scan_signature(sdir)
    model = _current_model(sdir)
    first_look = state["scan"] is None
    if scan and scan != state["scan"]:
        if state["edits"]:
            kept = f"previous_{state['version']}.stl"
            (_store(sdir) / state["edits"][-1]["file"]).replace(_store(sdir) / kept)
            for edit in state["edits"][:-1]:
                (_store(sdir) / edit["file"]).unlink(missing_ok=True)
            state["edits"] = []
            state["previous"] = kept
            state["notice"] = "The scan changed, so your earlier edits no longer fit it. The edited part is kept as a download."
        state["scan"] = scan
        _explain_dropped_preview(state)
        _finish_model_change(sdir, state, count=not first_look)
    elif (_signature(model) if model else None) != state["model"] and scan:
        # With edits, the copy in output/ was lost or replaced; without, the scan was cleaned up.
        _explain_dropped_preview(state)
        _finish_model_change(sdir, state, count=not first_look)

    pending = state["pending"]
    if pending and pending["status"] in BUSY and pending["edit_id"] not in _LIVE_EDITS:
        pending.update(status="failed", error="Studio was restarted before this edit was done. Try again.")


def _finish_model_change(sdir: Path, state: Dict[str, Any], *, count: bool = True) -> None:
    _drop_pending(sdir, state)
    _publish(sdir, state)
    if count:
        state["version"] += 1


@contextmanager
def _open_state(sdir: Path) -> Iterator[Dict[str, Any]]:
    """Lock, load and check a project's edit state; save it, with a higher `seq`, if it changed."""
    with _lock_for(sdir):
        if not (sdir / "session.json").is_file():
            raise HTTPException(status_code=404, detail="Session not found")
        path = _store(sdir) / MESH_EDIT_STATE
        try:
            before = path.read_text(encoding="utf-8")
            state = {**_new_state(), **json.loads(before)}
        except FileNotFoundError:
            before, state = "", _new_state()
        empty = not before and not _scan_signature(sdir)
        _sync(sdir, state)
        yield state
        if empty or json.dumps(state) == before:
            return
        state["seq"] += 1
        path.parent.mkdir(exist_ok=True)
        tmp = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)


def _read_session(sdir: Path) -> Dict[str, Any]:
    return json.loads((sdir / "session.json").read_text(encoding="utf-8"))


def _public_state(sdir: Path, state: Dict[str, Any]) -> Dict[str, Any]:
    base = f"/api/sessions/{sdir.name}"
    model = _current_model(sdir)
    pending = state["pending"]
    shown = None
    if pending:
        ready = pending["status"] == "ready"
        shown = {k: pending.get(k) for k in ("edit_id", "status", "summary", "question", "error", "operations", "report")}
        shown["preview_url"] = f"{base}/mesh-edit/preview/{pending['edit_id']}.stl" if ready else None
    return {
        "seq": state["seq"],
        "version": state["version"],
        "model_url": f"{base}/artifacts/{model.name}" if model else None,
        "previous_model_url": f"{base}/mesh-edit/previous.stl" if state["previous"] else None,
        "notice": state["notice"],
        "has_real_size": has_real_size(_read_session(sdir)),
        "can_undo": bool(state["edits"]),
        "history": [{"version": e["version"], "summary": e["summary"]} for e in state["edits"]],
        "pending": shown,
    }


def _change(sdir: Path, change: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """Apply one change under the lock and return the state to show."""
    with _open_state(sdir) as state:
        if change:
            change(state)
    return _public_state(sdir, state)


async def _emit_mesh_edit_blackboard(session_id: str, shown: Dict[str, Any]) -> None:
    """Emit Mesh Edit lifecycle events and `mesh_edit_preview` gate cards to the project blackboard."""
    try:
        from backend import chat_stream
    except Exception:
        return
    pending = shown.get("pending") if isinstance(shown, dict) else None
    if not isinstance(pending, dict):
        return
    edit_id = str(pending.get("edit_id") or "").strip()
    status = str(pending.get("status") or "").strip().lower()
    if not edit_id or not status:
        return

    summary = str(pending.get("summary") or "").strip()
    if status in ("planning", "working"):
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"mesh_edit:{edit_id}:work",
                "source": "mesh_edit",
                "run_id": edit_id,
                "sender": "Mesh Edit",
                "type": "tool_call",
                "stage": status,
                "status": "running",
                "ok": None,
                "tool": "mesh_edit_preview",
                "args_summary": summary or ("Planning mesh edit…" if status == "planning" else "Applying mesh edit…"),
                "text": summary or ("Planning mesh edit…" if status == "planning" else "Applying mesh edit…"),
            },
            broadcast=True,
        )
    elif status == "question":
        q_txt = str(pending.get("question") or "Mesh Edit needs clarification.").strip()
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"mesh_edit:{edit_id}:question",
                "source": "mesh_edit",
                "run_id": edit_id,
                "sender": "Mesh Edit",
                "type": "assistant",
                "stage": "question",
                "status": "waiting_input",
                "tone": "warn",
                "text": q_txt,
            },
            broadcast=True,
        )
    elif status == "failed":
        err_txt = str(pending.get("error") or "Mesh edit failed.").strip()
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"mesh_edit:{edit_id}:work",
                "source": "mesh_edit",
                "run_id": edit_id,
                "sender": "Mesh Edit",
                "type": "tool_call",
                "stage": "error",
                "status": "error",
                "ok": False,
                "tool": "mesh_edit_preview",
                "result_summary": err_txt[:200],
                "text": err_txt,
                "tone": "error",
            },
            broadcast=True,
        )
    elif status == "ready":
        preview_url = pending.get("preview_url")
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"mesh_edit:{edit_id}:work",
                "source": "mesh_edit",
                "run_id": edit_id,
                "sender": "Mesh Edit",
                "type": "tool_call",
                "stage": "ready",
                "status": "ok",
                "ok": True,
                "tool": "mesh_edit_preview",
                "result_summary": summary or "Preview ready",
            },
            broadcast=True,
        )
        gate_id = f"mesh_edit:{edit_id}"
        actions = [
            {"id": "accept", "label": "Accept", "cls": "emerald"},
            {"id": "discard", "label": "Discard", "cls": "ghost"},
        ]
        if bool(shown.get("can_undo")):
            actions.append({"id": "undo", "label": "Undo", "cls": "amber"})
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"gate:{gate_id}",
                "source": "mesh_edit",
                "run_id": edit_id,
                "sender": "Mesh Edit",
                "type": "gate",
                "stage": "preview_ready",
                "status": "pending",
                "text": summary or "Mesh edit preview is ready to inspect.",
                "tone": "info",
                "gate": {
                    "gate_id": gate_id,
                    "gate_kind": "mesh_edit_preview",
                    "status": "pending",
                    "blocking": True,
                    "title": "Mesh Edit Preview Ready",
                    "detail": summary or "Inspect the modified scan mesh preview and accept or discard.",
                    "inspect_target": {"stage": 1, "layer": "raw"},
                    "preview_url": preview_url,
                    "actions": actions,
                    "meta": {"edit_id": edit_id, "preview_url": preview_url},
                },
            },
            broadcast=True,
        )


def peek_session_state(session_id: str) -> Optional[Dict[str, Any]]:
    """Lightweight read of current mesh-edit public state for Project Blackboard activity computation."""
    try:
        sdir = _session_dir(session_id)
        if not (sdir / "session.json").is_file():
            return None
        return _change(sdir)
    except Exception:
        return None


async def _change_and_tell(
    session_id: str, sdir: Path, change: Optional[Callable[[Dict[str, Any]], None]] = None
) -> Dict[str, Any]:
    shown = await asyncio.to_thread(_change, sdir, change)
    await _broadcast(session_id, {"type": "mesh_edit_updated", "mesh_edit": shown})
    await _emit_mesh_edit_blackboard(session_id, shown)
    return shown


# ── Summaries and sizes ──────────────────────────────────────────────────────


def _mm(value: float) -> str:
    return f"{round(float(value), 2):g}"


def _sizes_only(op: Dict[str, Any]) -> Dict[str, Any]:
    """Keep what a history line needs. Places are already part of the saved mesh."""
    return {k: op[k] for k in ("op", "shape", "diameter_mm", "depth_mm", "size_mm") if k in op}


def _describe_op(op: Dict[str, Any]) -> str:
    kind = op["op"]
    if kind == "remove_region":
        return "removed the circled area"
    if kind == "smooth_region":
        return "smoothed the circled area"
    if kind == "cut_plane":
        return "flat cut"
    if kind == "clean_up":
        return "cleaned up"
    if kind == "hole":
        depth = op.get("depth_mm")
        return f"{_mm(op['diameter_mm'])} mm hole, " + (f"{_mm(depth)} mm deep" if depth else "all the way through")
    *base, height = op["size_mm"]
    return f"{' × '.join(_mm(v) for v in base)} mm {op['shape']} added, {_mm(height)} mm high"


def summarize(operations: Sequence[Dict[str, Any]]) -> str:
    text = "; ".join(_describe_op(op) for op in operations)
    return text[:1].upper() + text[1:]


def _scale_op(op: Dict[str, Any], scale: float) -> Dict[str, Any]:
    out = dict(op)
    for key in ("diameter_mm", "depth_mm"):
        if out.get(key):
            out[key] *= scale
    if out.get("size_mm"):
        out["size_mm"] = [v * scale for v in out["size_mm"]]
    return out


def _add_edit(
    sdir: Path, state: Dict[str, Any], src: Path, operations: List[Dict[str, Any]], dimensions_mm: Dict[str, float]
) -> None:
    """Move a finished mesh into the store as the newest edit. The caller checked that it fits the current model."""
    version = state["version"] + 1
    name = f"edit_{version}.stl"
    src.replace(_store(sdir) / name)
    sizes = [_sizes_only(op) for op in operations]
    state["edits"].append(
        {"version": version, "file": name, "operations": sizes, "summary": summarize(sizes), "dimensions_mm": dimensions_mm}
    )
    _finish_model_change(sdir, state)


# ── Called by the server when the scan changes ───────────────────────────────


async def scan_changed(session_id: str) -> None:
    """Tell pages about a rebuilt, replaced or stitched scan, and set older edits aside."""
    await _change_and_tell(session_id, _session_dir(session_id))


def _edit_to_clean(sdir: Path) -> Optional[List[Any]]:
    """Identify the accepted edited part, or None when the scan has no edits."""
    if not (_store(sdir) / MESH_EDIT_STATE).is_file():
        return None
    with _open_state(sdir) as state:
        return state["model"] if state["edits"] else None


async def clean_up_edit(session_id: str, clean: Callable[[Path, Path], Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Run `clean(source, result)` on the edited part as one more edit that can be undone.

    Returns None when there are no edits, so the caller cleans the scan itself.
    """
    sdir = _session_dir(session_id)
    made_from = await asyncio.to_thread(_edit_to_clean, sdir)
    if made_from is None:
        return None

    def change(state: Dict[str, Any]) -> None:
        if state["model"] != made_from:
            raise HTTPException(status_code=409, detail="The model changed while it was being cleaned up. Run CAD Cleanup again.")
        _explain_dropped_preview(state)
        _add_edit(sdir, state, cleaned, [{"op": "clean_up"}], report["dimensions_mm"])

    cleaned = _store(sdir) / f"draft_{uuid.uuid4().hex[:12]}.stl"
    try:
        report = await asyncio.to_thread(clean, sdir / "output" / EDITED_STL, cleaned)
        await _change_and_tell(session_id, sdir, change)
        return report
    finally:
        cleaned.unlink(missing_ok=True)


def _scaled_copy(path: Path, transform: Dict[str, Any]) -> Path:
    mesh = trimesh.load(str(path), force="mesh", process=False)
    old, new = np.asarray(transform["old_origin"]), np.asarray(transform["new_origin"])
    mesh.vertices = (np.asarray(mesh.vertices) - old) * transform["scale"] + new
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    mesh.export(str(tmp), file_type="stl")
    return tmp


def rescale_with_edits(sdir: Path, rescale: Callable[[Optional[Path]], Dict[str, Any]]) -> Dict[str, Any]:
    """Run `rescale(edited_part)` on the scan, then scale every accepted edit the same way.

    Both happen under one lock, so nobody can see the new scan without its edits and take them for outdated.
    `rescale` returns a dict with a `transform`, which this function takes out.
    """
    with _open_state(sdir) as state:
        result = rescale(sdir / "output" / EDITED_STL if state["edits"] else None)
        transform = result.pop("transform")
        scaled: Dict[Path, Path] = {}
        try:
            for edit in state["edits"]:
                path = _store(sdir) / edit["file"]
                scaled[path] = _scaled_copy(path, transform)
            for path, tmp in scaled.items():
                tmp.replace(path)
        finally:
            for tmp in scaled.values():
                tmp.unlink(missing_ok=True)
        scale = transform["scale"]
        for edit in state["edits"]:
            edit["operations"] = [_scale_op(op, scale) for op in edit["operations"]]
            edit["summary"] = summarize(edit["operations"])
            edit["dimensions_mm"] = {k: round(v * scale, 2) for k, v in edit["dimensions_mm"].items()}
        if any(op["op"] in SIZED_OPS for edit in state["edits"] for op in edit["operations"]):
            state["notice"] = (
                "Your edits were resized with the scan, so holes and added shapes changed size too. Check their new sizes."
            )
        state["scan"] = _scan_signature(sdir)
        _explain_dropped_preview(state)
        _finish_model_change(sdir, state)
        return result


def _stop_work(session_id: str) -> None:
    task = _TASKS.pop(session_id, None)
    if task is not None:
        task.cancel()


def forget_session(session_id: str) -> None:
    """Stop work for a project that is being deleted. Its files go with the project folder."""
    _stop_work(session_id)
    sdir = _session_dir(session_id)
    with _LOCKS_GUARD:
        _LOCKS.pop(sdir, None)
        _WORK_LOCKS.pop(sdir, None)


# ── Making a preview ─────────────────────────────────────────────────────────


def _update_pending(sdir: Path, edit_id: str, **fields: Any) -> Dict[str, Any]:
    def change(state: Dict[str, Any]) -> None:
        if not state["pending"] or state["pending"]["edit_id"] != edit_id:
            raise _Superseded
        state["pending"].update(fields)
        if fields.get("status") not in BUSY:
            _LIVE_EDITS.discard(edit_id)

    try:
        return _change(sdir, change)
    except HTTPException as exc:
        raise _Superseded from exc


async def _show_progress(session_id: str, sdir: Path, edit_id: str, **fields: Any) -> None:
    shown = await asyncio.to_thread(_update_pending, sdir, edit_id, **fields)
    await _broadcast(session_id, {"type": "mesh_edit_updated", "mesh_edit": shown})
    await _emit_mesh_edit_blackboard(session_id, shown)


def _prepare_request(sdir: Path, model: Path, pending: Dict[str, Any]) -> mesh_edit_ai.EditRequest:
    bounds = trimesh.load(str(model), force="mesh", process=False).bounds
    image = _store(sdir) / f"{pending['edit_id']}.png"
    return mesh_edit_ai.EditRequest(
        turns=pending["turns"],
        size_mm=(bounds[1] - bounds[0]).tolist(),
        bounds=bounds.tolist(),
        has_real_size=has_real_size(_read_session(sdir)),
        selections=pending["selections"],
        facts=[mesh_edit.describe_selection(model, sel) for sel in pending["selections"]],
        image=image if image.is_file() else None,
    )


def _apply(sdir: Path, edit_id: str, model: Path, dst: Path, operations: List[Dict[str, Any]]) -> Dict[str, Any]:
    # One mesh at a time per project: an edit that was already replaced while waiting is skipped.
    with _work_lock_for(sdir):
        _update_pending(sdir, edit_id, status="working")
        try:
            report = mesh_edit.apply_operations(model, dst, operations)
            # A thread can't be cancelled, so look again whether anyone still wants the result.
            _update_pending(sdir, edit_id, status="working")
            return report
        except _Superseded:
            dst.unlink(missing_ok=True)
            raise


async def _make_preview(
    session_id: str, sdir: Path, pending: Dict[str, Any], model: Path, provider: Optional[Dict[str, str]]
) -> None:
    edit_id = pending["edit_id"]
    # The result only gets its public name while this edit is still wanted.
    draft = _store(sdir) / f"draft_{edit_id}.stl"
    try:
        operations = pending["operations"]
        if provider is not None:
            request = await asyncio.to_thread(_prepare_request, sdir, model, pending)
            plan = await mesh_edit_ai.plan_edit(request, provider)
            if plan.question:
                await _show_progress(session_id, sdir, edit_id, status="question", question=plan.question)
                return
            operations = plan.operations
            if not request.has_real_size and _needs_real_size(operations):
                raise MeshEditError(NO_SIZE)
            await _show_progress(
                session_id, sdir, edit_id, status="working", operations=operations, summary=summarize(operations)
            )
        report = await asyncio.to_thread(_apply, sdir, edit_id, model, draft, operations)
        draft.replace(_store(sdir) / f"{edit_id}.stl")
        await _show_progress(session_id, sdir, edit_id, status="ready", report=report)
    except asyncio.CancelledError:
        (_store(sdir) / f"{edit_id}.stl").unlink(missing_ok=True)
        raise
    except _Superseded:
        (_store(sdir) / f"{edit_id}.stl").unlink(missing_ok=True)
    except Exception as exc:
        if isinstance(exc, MeshEditError):
            message = str(exc)
        else:
            logger.exception("Mesh edit %s failed", edit_id)
            message = "Studio could not make this edit. Try a slightly different area."
        try:
            await _show_progress(session_id, sdir, edit_id, status="failed", error=message)
        except _Superseded:
            pass
    finally:
        draft.unlink(missing_ok=True)
        _LIVE_EDITS.discard(edit_id)


def _needs_real_size(operations: Sequence[Dict[str, Any]]) -> bool:
    return any(op["op"] in SIZED_OPS for op in operations)


def _read_preview_request(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Check the body of a preview request. Raises HTTPException with a message for the user."""
    version = payload.get("base_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise HTTPException(status_code=400, detail="base_version is required.")
    instructions = str(payload.get("instructions") or "").strip()
    has_operations = payload.get("operations") is not None
    if has_operations == bool(instructions):
        raise HTTPException(status_code=400, detail="Say what to change, or choose an edit.")
    request: Dict[str, Any] = {"base_version": version, "operations": [], "turns": [], "selections": [], "png": None}
    if has_operations:
        try:
            request["operations"] = mesh_edit.validate_operations(payload["operations"])
        except MeshEditError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return request

    if len(instructions) > MAX_INSTRUCTIONS:
        raise HTTPException(status_code=400, detail=f"Keep the request under {MAX_INSTRUCTIONS} characters.")
    selections = payload.get("selections") or []
    if not isinstance(selections, list) or len(selections) > MAX_SELECTIONS:
        raise HTTPException(status_code=400, detail=f"Use at most {MAX_SELECTIONS} selections.")
    request["turns"] = [{"role": "user", "text": instructions}]
    try:
        request["selections"] = [mesh_edit.validate_selection(sel) for sel in selections]
    except MeshEditError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    request["reply_to"] = payload.get("reply_to")
    raw_png = str(payload.get("image_png_base64") or "").strip()
    request["png"] = _decode_png_base64(raw_png) if raw_png else None
    return request


def _start_edit(sdir: Path, request: Dict[str, Any], edit_id: str) -> Callable[[Dict[str, Any]], None]:
    def change(state: Dict[str, Any]) -> None:
        if _current_model(sdir) is None:
            raise HTTPException(status_code=404, detail="Build the 3D model first.")
        if request["base_version"] != state["version"]:
            raise HTTPException(status_code=409, detail=STALE)
        if _needs_real_size(request["operations"]) and not has_real_size(_read_session(sdir)):
            raise HTTPException(status_code=409, detail=NO_SIZE)
        turns, selections, png = request["turns"], request["selections"], request["png"]
        reply_to = request.get("reply_to")
        if reply_to:
            asked = state["pending"]
            if not asked or asked["edit_id"] != reply_to or asked["status"] != "question":
                raise HTTPException(status_code=409, detail="That question is no longer open. Send your request again.")
            turns = [*asked["turns"], {"role": "ai", "text": asked["question"]}, *turns][-MAX_TURNS:]
            selections = selections or asked["selections"]
            old_png = _store(sdir) / f"{reply_to}.png"
            if png is None and old_png.is_file():
                png = old_png.read_bytes()
        _drop_pending(sdir, state)
        if png:
            _store(sdir).mkdir(exist_ok=True)
            (_store(sdir) / f"{edit_id}.png").write_bytes(png)
        operations = request["operations"]
        state["notice"] = None
        state["pending"] = {
            "edit_id": edit_id,
            "status": "working" if operations else "planning",
            "summary": summarize(operations) if operations else None,
            "question": None,
            "error": None,
            "operations": operations,
            "report": None,
            "turns": turns,
            "selections": selections,
        }

    return change


# ── Routes ───────────────────────────────────────────────────────────────────


def _require_local_or_token(request: Request) -> None:
    """Same check as the CAD agent's changes, with a message that fits this screen."""
    try:
        _require_cad_agent_mutation_gate(request)
    except HTTPException as exc:
        if exc.status_code != 403:
            raise
        raise HTTPException(
            status_code=403,
            detail="Editing works only on the computer that runs Studio. To edit from here, set ORBITSCAN_API_TOKEN on that computer.",
        ) from exc


_GATE = [Depends(_require_local_or_token)]


def _checked_dir(session_id: str) -> Path:
    sdir = _session_dir(session_id)
    if not (sdir / "session.json").is_file():
        raise HTTPException(status_code=404, detail="Session not found")
    return sdir


@router.get("")
async def get_mesh_edit(session_id: str) -> Dict[str, Any]:
    return await asyncio.to_thread(_change, _checked_dir(session_id))


@router.post("/preview", status_code=202, dependencies=_GATE)
async def preview_mesh_edit(session_id: str, payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Start working out an edit. Nothing about the model changes until it is accepted."""
    sdir = _checked_dir(session_id)
    request = await asyncio.to_thread(_read_preview_request, payload)
    provider = None
    if request["turns"]:
        try:
            provider = mesh_edit_ai.load_provider()
        except mesh_edit_ai.ProviderNotReady as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    edit_id = f"e_{uuid.uuid4().hex[:12]}"
    _LIVE_EDITS.add(edit_id)
    started: Dict[str, Any] = {}

    def change(state: Dict[str, Any]) -> None:
        _start_edit(sdir, request, edit_id)(state)
        started.update(json.loads(json.dumps(state["pending"])), model=_current_model(sdir))

    try:
        shown = await _change_and_tell(session_id, sdir, change)
    except BaseException:
        _LIVE_EDITS.discard(edit_id)
        raise
    _stop_work(session_id)
    task = asyncio.create_task(_make_preview(session_id, sdir, started, started["model"], provider))
    _TASKS[session_id] = task
    task.add_done_callback(lambda done: _TASKS.pop(session_id) if _TASKS.get(session_id) is done else None)
    return shown


def _check_edit_id(state: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    pending = state["pending"]
    if not pending or pending["edit_id"] != payload.get("edit_id"):
        raise HTTPException(status_code=409, detail=GONE_PREVIEW)
    return pending


@router.post("/accept", dependencies=_GATE)
async def accept_mesh_edit(session_id: str, payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    sdir = _checked_dir(session_id)
    edit_id_ref = str(payload.get("edit_id") or "").strip()

    def change(state: Dict[str, Any]) -> None:
        pending = _check_edit_id(state, payload)
        preview = _store(sdir) / f"{pending['edit_id']}.stl"
        if pending["status"] != "ready" or not preview.is_file():
            raise HTTPException(status_code=409, detail="This preview is not ready yet.")
        state["notice"] = None
        _add_edit(sdir, state, preview, pending["operations"], pending["report"]["dimensions_after_mm"])

    shown = await _change_and_tell(session_id, sdir, change)
    if edit_id_ref:
        try:
            from backend import chat_stream

            await chat_stream.resolve_session_gate(
                session_id,
                f"mesh_edit:{edit_id_ref}",
                action_id="accept",
                resolved_label="Accepted",
            )
        except Exception:
            pass
    return shown


@router.post("/discard", dependencies=_GATE)
async def discard_mesh_edit(session_id: str, payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    sdir = _checked_dir(session_id)
    edit_id_ref = str(payload.get("edit_id") or "").strip()

    def change(state: Dict[str, Any]) -> None:
        _check_edit_id(state, payload)
        _drop_pending(sdir, state)

    shown = await _change_and_tell(session_id, sdir, change)
    _stop_work(session_id)
    if edit_id_ref:
        try:
            from backend import chat_stream

            await chat_stream.resolve_session_gate(
                session_id,
                f"mesh_edit:{edit_id_ref}",
                action_id="discard",
                resolved_label="Discarded",
            )
        except Exception:
            pass
    return shown


@router.post("/undo", dependencies=_GATE)
async def undo_mesh_edit(session_id: str) -> Dict[str, Any]:
    """Go back to the model before the newest accepted edit."""
    sdir = _checked_dir(session_id)

    def change(state: Dict[str, Any]) -> None:
        if not state["edits"]:
            raise HTTPException(status_code=409, detail="There is nothing to undo.")
        undone = state["edits"].pop()
        state["notice"] = None
        _finish_model_change(sdir, state)
        (_store(sdir) / undone["file"]).unlink(missing_ok=True)

    return await _change_and_tell(session_id, sdir, change)


@router.get("/preview/{edit_id}.stl")
async def get_preview_stl(session_id: str, edit_id: str) -> FileResponse:
    if not re.fullmatch(r"e_[0-9a-f]{12}", edit_id):
        raise HTTPException(status_code=404, detail=GONE_PREVIEW)
    path = _store(_checked_dir(session_id)) / f"{edit_id}.stl"
    if not path.is_file():
        raise HTTPException(status_code=404, detail=GONE_PREVIEW)
    return FileResponse(path, media_type="model/stl")


@router.get("/previous.stl")
async def get_previous_stl(session_id: str) -> FileResponse:
    """The edited part from before the scan was rebuilt or replaced."""
    sdir = _checked_dir(session_id)
    previous = (await asyncio.to_thread(_read_previous, sdir)) or ""
    path = _store(sdir) / previous
    if not previous or not path.is_file():
        raise HTTPException(status_code=404, detail="There is no earlier edited part.")
    return FileResponse(path, media_type="model/stl", filename=with_part_name("edited_part_before_new_scan_mm.stl", project_name(sdir)))


def _read_previous(sdir: Path) -> Optional[str]:
    with _open_state(sdir) as state:
        return state["previous"]
