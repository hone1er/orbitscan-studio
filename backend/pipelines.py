# SPDX-License-Identifier: AGPL-3.0-or-later
"""Customizable Multi-Extension Pipeline Choreography Engine for OrbitScan Studio.

Provides:
- Atomic JSON persistence for pipeline definitions (`scans/_pipelines.json`) and
  recent execution history (`scans/_pipeline_runs.json`, last 50 runs) serialized
  with per-event-loop `asyncio.Lock`.
- Sequential multi-step workflow execution (1..12 steps) across any HTTP extension,
  supporting static fields, dot-path `input_mappings`, upstream artifact forwarding,
  upstream mesh promotion (`.stl`/`.3mf`/`.obj`), trigger gates (`pipeline_start`,
  `prev_completed`, `prev_artifact_ready`, `prev_any_finished`), async polling,
  fallback `outputs` normalization, and interactive `waiting_input` pause/resume.
- FastAPI router mounted at `/api/pipelines`.
"""

from __future__ import annotations

import asyncio
import base64
from collections import Counter
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.parse
import uuid
import weakref

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import Response

from backend import extensions
from backend.part_names import project_name
from backend.security import ensure_within_dir

ROOT_DIR = Path(__file__).resolve().parent.parent
SCANS_DIR = ROOT_DIR / "scans"

MAX_PIPELINE_STEPS = 12
MAX_RUN_HISTORY = 50
DEFAULT_STEP_TIMEOUT_S = 420.0  # Print Prep slices several poses and consults an advisor
MIN_STEP_TIMEOUT_S = 5.0
MAX_STEP_TIMEOUT_S = 600.0
POLL_INTERVAL_S = 0.5

IN_PROGRESS_STATUSES = frozenset({"queued", "running", "pending", "in_progress", "processing", "started"})
PAUSED_STATUSES = frozenset({"need_help", "needs_input", "waiting", "waiting_input", "paused"})
SUCCESS_STATUSES = frozenset({"completed", "done", "success", "handoff", "ready"})
FAILED_STATUSES = frozenset({"failed", "error", "aborted", "cancelled"})

VALID_PIPELINE_TRIGGERS = frozenset({"manual", "on_scan_complete", "on_cad_complete"})
VALID_STEP_TRIGGERS = frozenset({"pipeline_start", "prev_completed", "prev_artifact_ready", "prev_any_finished"})
MESH_EXTENSIONS = frozenset({".stl", ".3mf", ".obj"})

PIPELINE_OVERRIDE_MODES: Tuple[str, ...] = ("auto", "none", "custom")
AUTO_PRINT_OVERRIDE_ID = "__auto_print__"
MAX_PIPELINE_OVERRIDE_IDS = 50
_MAX_OVERRIDE_ID_LEN = 128
_PIPELINE_OVERRIDE_KEYS = frozenset({"mode", "include_ids", "exclude_ids"})

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MISSING = object()

_STORE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_RUNS: Dict[str, Dict[str, Any]] = {}
_RUN_TASKS: Dict[str, asyncio.Task] = {}
_WS_BROADCASTER: Optional[Callable[..., Any]] = None


def set_ws_broadcaster(fn: Optional[Callable[..., Any]]) -> None:
    """Register Studio's WebSocket broadcaster so pipeline runs stream live updates to clients."""
    global _WS_BROADCASTER
    _WS_BROADCASTER = fn


async def _broadcast_ws(session_id: Optional[str], payload: Dict[str, Any]) -> None:
    fn = _WS_BROADCASTER
    if fn is None or not session_id:
        return
    try:
        await fn(str(session_id), payload)
    except Exception:
        pass

router = APIRouter(prefix="/api/pipelines", tags=["pipelines"])


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _pipelines_path() -> Path:
    return SCANS_DIR / "_pipelines.json"


def _runs_path() -> Path:
    return SCANS_DIR / "_pipeline_runs.json"


def _get_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _STORE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _STORE_LOCKS[loop] = lock
    return lock


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def _validate_pipeline_id(raw_id: Any) -> str:
    val = str(raw_id or "").strip()
    if not val:
        return f"pipe_{uuid.uuid4().hex[:8]}"
    if not _SAFE_ID_RE.match(val):
        raise HTTPException(
            status_code=400,
            detail="Pipeline id must match ^[A-Za-z0-9_-]{1,64}$",
        )
    return val


def _validate_step_id(raw_id: Any, index: int) -> str:
    val = str(raw_id or "").strip()
    if not val:
        return f"step_{index + 1}"
    if not _SAFE_ID_RE.match(val):
        raise HTTPException(
            status_code=400,
            detail=f"Step {index + 1} step_id must match ^[A-Za-z0-9_-]{{1,64}}$",
        )
    return val


def _normalize_artifact_filter(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",") if p.strip()]
    elif isinstance(raw, list):
        parts = [str(p).strip() for p in raw if str(p).strip()]
    else:
        raise HTTPException(status_code=400, detail="artifact_filter must be a list of file extensions")
    out: List[str] = []
    seen: set[str] = set()
    for p in parts:
        ext = p.lower()
        if not ext.startswith("."):
            ext = f".{ext}"
        if not re.match(r"^\.[a-z0-9]{1,16}$", ext):
            raise HTTPException(status_code=400, detail=f"Invalid artifact extension filter: {p}")
        if ext not in seen:
            seen.add(ext)
            out.append(ext)
    return out


def _normalize_input_mappings(raw: Any, step_index: int) -> List[Dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail=f"Step {step_index + 1} input_mappings must be a list")
    mappings: List[Dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        source = str(item.get("source") or "").strip()
        target_field = str(item.get("target_field") or "").strip()
        mode = str(item.get("mode") or "field").strip().lower()
        if not source or not target_field:
            raise HTTPException(
                status_code=400,
                detail=f"Step {step_index + 1} input_mappings entries require non-empty source and target_field",
            )
        if mode not in ("field", "artifact"):
            raise HTTPException(
                status_code=400,
                detail=f"Step {step_index + 1} mapping mode must be 'field' or 'artifact'",
            )
        mappings.append({
            "source": source,
            "target_field": target_field,
            "mode": mode,
        })
    return mappings


def normalize_pipeline_payload(raw: Dict[str, Any], *, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="Pipeline payload must be a JSON object")

    pipeline_id = _validate_pipeline_id(raw.get("id"))
    name = str(raw.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Pipeline name is required")
    description = str(raw.get("description") or "").strip()

    raw_trig = raw.get("trigger")
    if raw_trig is None:
        trig_type = "manual"
    elif isinstance(raw_trig, str):
        trig_type = raw_trig.strip() or "manual"
    elif isinstance(raw_trig, dict):
        trig_type = str(raw_trig.get("type") or "manual").strip()
    else:
        raise HTTPException(status_code=400, detail="Invalid pipeline trigger specification")
    if trig_type not in VALID_PIPELINE_TRIGGERS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported pipeline trigger '{trig_type}'. Allowed: {', '.join(sorted(VALID_PIPELINE_TRIGGERS))}",
        )

    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not (1 <= len(raw_steps) <= MAX_PIPELINE_STEPS):
        raise HTTPException(
            status_code=400,
            detail=f"Pipeline must contain between 1 and {MAX_PIPELINE_STEPS} steps",
        )

    steps: List[Dict[str, Any]] = []
    seen_step_ids: set[str] = set()
    for idx, rs in enumerate(raw_steps):
        if not isinstance(rs, dict):
            raise HTTPException(status_code=400, detail=f"Step {idx + 1} must be an object")
        step_id = _validate_step_id(rs.get("step_id"), idx)
        if step_id in seen_step_ids:
            raise HTTPException(status_code=400, detail=f"Duplicate step_id '{step_id}'")
        seen_step_ids.add(step_id)

        raw_ext_id = str(rs.get("extension_id") or "").strip().lower()
        if not raw_ext_id:
            raise HTTPException(status_code=400, detail=f"Step {idx + 1} extension_id is required")
        ext_id = extensions._safe_id(raw_ext_id, "extension_id")

        default_trigger = "pipeline_start" if idx == 0 else "prev_completed"
        trigger_on = str(rs.get("trigger_on") or default_trigger).strip()
        if trigger_on not in VALID_STEP_TRIGGERS:
            raise HTTPException(
                status_code=400,
                detail=f"Step {idx + 1} invalid trigger_on '{trigger_on}'",
            )

        include_session_stl = bool(rs.get("include_session_stl", idx == 0))
        include_photos = bool(rs.get("include_photos", True))
        forward_upstream_artifacts = bool(rs.get("forward_upstream_artifacts", idx >= 1))
        promote_upstream_mesh = bool(rs.get("promote_upstream_mesh", True))
        artifact_filter = _normalize_artifact_filter(rs.get("artifact_filter"))
        fields = dict(rs.get("fields")) if isinstance(rs.get("fields"), dict) else {}
        input_mappings = _normalize_input_mappings(rs.get("input_mappings"), idx)

        try:
            raw_timeout = float(rs.get("timeout_s", DEFAULT_STEP_TIMEOUT_S))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Step {idx + 1} timeout_s must be a number") from exc
        timeout_s = max(MIN_STEP_TIMEOUT_S, min(MAX_STEP_TIMEOUT_S, raw_timeout))

        steps.append({
            "step_id": step_id,
            "extension_id": ext_id,
            "label": str(rs.get("label") or "").strip(),
            "trigger_on": trigger_on,
            "include_session_stl": include_session_stl,
            "include_photos": include_photos,
            "forward_upstream_artifacts": forward_upstream_artifacts,
            "promote_upstream_mesh": promote_upstream_mesh,
            "artifact_filter": artifact_filter,
            "fields": fields,
            "input_mappings": input_mappings,
            "timeout_s": timeout_s,
        })

    now_iso = _now_iso()
    created_at = str(existing.get("created_at") or now_iso) if existing else now_iso
    return {
        "id": pipeline_id,
        "name": name,
        "description": description,
        "trigger": {"type": trig_type},
        "steps": steps,
        "created_at": created_at,
        "updated_at": now_iso,
    }


def _load_pipelines_sync() -> List[Dict[str, Any]]:
    p = _pipelines_path()
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("pipelines"), list):
            return [x for x in raw["pipelines"] if isinstance(x, dict) and x.get("id")]
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict) and x.get("id")]
    except Exception:
        pass
    return []


def _save_pipelines_sync(pipelines: List[Dict[str, Any]]) -> None:
    _atomic_write_json(_pipelines_path(), {"pipelines": pipelines})


def _load_runs_sync() -> List[Dict[str, Any]]:
    p = _runs_path()
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("runs"), list):
            return [x for x in raw["runs"] if isinstance(x, dict) and x.get("run_id")]
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict) and x.get("run_id")]
    except Exception:
        pass
    return []


def _save_runs_sync(runs: List[Dict[str, Any]]) -> None:
    """Keep the newest runs of each project, so a busy project never pushes out another one's history."""
    per_project: Counter = Counter()
    kept = []
    for run in runs:
        per_project[run.get("session_id")] += 1
        if per_project[run.get("session_id")] <= MAX_RUN_HISTORY:
            kept.append(run)
    _atomic_write_json(_runs_path(), {"runs": kept})


async def forget_session_runs(session_id: str) -> None:
    """Drop the run history of a deleted project."""
    for rid, run in list(_RUNS.items()):
        if run.get("session_id") == session_id and rid not in _RUN_TASKS:
            _RUNS.pop(rid, None)
    async with _get_lock():
        runs = _load_runs_sync()
        kept = [r for r in runs if r.get("session_id") != session_id]
        if len(kept) != len(runs):
            _save_runs_sync(kept)


async def list_pipelines() -> List[Dict[str, Any]]:
    async with _get_lock():
        return _load_pipelines_sync()


async def get_pipeline(pipeline_id: str) -> Optional[Dict[str, Any]]:
    clean_id = _validate_pipeline_id(pipeline_id)
    async with _get_lock():
        for pl in _load_pipelines_sync():
            if pl.get("id") == clean_id:
                return pl
    return None


async def save_pipeline(raw: Dict[str, Any]) -> Dict[str, Any]:
    async with _get_lock():
        items = _load_pipelines_sync()
        raw_id = str(raw.get("id") or "").strip() if isinstance(raw, dict) else ""
        existing = next((x for x in items if raw_id and x.get("id") == raw_id), None)
        normalized = normalize_pipeline_payload(raw, existing=existing)
        updated = [x for x in items if x.get("id") != normalized["id"]]
        updated.insert(0, normalized)
        _save_pipelines_sync(updated)
        return normalized


async def delete_pipeline(pipeline_id: str) -> bool:
    clean_id = _validate_pipeline_id(pipeline_id)
    async with _get_lock():
        items = _load_pipelines_sync()
        kept = [x for x in items if x.get("id") != clean_id]
        if len(kept) == len(items):
            return False
        _save_pipelines_sync(kept)
        # Prune non-running historical runs for the deleted pipeline so ghost runs do not linger in the UI
        disk_runs = _load_runs_sync()
        kept_runs = [
            r for r in disk_runs
            if r.get("pipeline_id") != clean_id or r.get("status") == "running"
        ]
        if len(kept_runs) != len(disk_runs):
            _save_runs_sync(kept_runs)
        for rid, run_obj in list(_RUNS.items()):
            if run_obj.get("pipeline_id") == clean_id and run_obj.get("status") != "running":
                _RUNS.pop(rid, None)
        return True


async def _emit_pipeline_blackboard_event(
    run: Dict[str, Any],
    *,
    event_kind: str,
    step_res: Optional[Dict[str, Any]] = None,
) -> None:
    """Emit pipeline step milestones and `pipeline_gate` gate cards onto the session blackboard."""
    session_id = str(run.get("session_id") or "").strip()
    run_id = str(run.get("id") or "").strip()
    if not session_id or not run_id:
        return
    try:
        from backend import chat_stream
    except Exception:
        return

    pl_name = str(run.get("pipeline_name") or run.get("pipeline_id") or "Pipeline").strip()
    step_id = str((step_res or {}).get("step_id") or "")
    ext_id = str((step_res or {}).get("extension_id") or "")
    step_msg = str((step_res or {}).get("message") or (step_res or {}).get("error") or "").strip()

    if event_kind == "waiting_input" and step_res is not None:
        gate_id = f"pipeline:{run_id}:{step_id or 'step'}"
        questions = step_res.get("open_questions") if isinstance(step_res.get("open_questions"), list) else []
        detail_txt = step_msg or ("; ".join(str(q) for q in questions if q) if questions else f"{pl_name} paused for input.")
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"gate:{gate_id}",
                "source": "pipeline",
                "run_id": run_id,
                "sender": pl_name,
                "type": "gate",
                "stage": step_id or "waiting_input",
                "status": "pending",
                "text": detail_txt,
                "tone": "warn",
                "gate": {
                    "gate_id": gate_id,
                    "gate_kind": "pipeline_gate",
                    "status": "pending",
                    "blocking": True,
                    "title": f"{pl_name} · {ext_id or step_id or 'Step'} needs input",
                    "detail": detail_txt,
                    "inspect_target": None,
                    "actions": [
                        {"id": "approve", "label": "Approve & Continue", "cls": "emerald"},
                        {"id": "reject", "label": "Reject", "cls": "ghost"},
                    ],
                    "meta": {
                        "run_id": run_id,
                        "step_id": step_id,
                        "extension_id": ext_id,
                        "job_id": step_res.get("job_id"),
                    },
                },
            },
            broadcast=True,
        )
        return

    if event_kind in ("step_started", "step_completed", "step_failed") and step_res is not None:
        st_map = {"step_started": "running", "step_completed": "ok", "step_failed": "error"}
        ok_map = {"step_started": None, "step_completed": True, "step_failed": False}
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"pl_step:{run_id}:{step_id or ext_id}",
                "source": "pipeline",
                "run_id": run_id,
                "sender": pl_name,
                "type": "milestone",
                "stage": step_id or ext_id or "step",
                "status": st_map[event_kind],
                "ok": ok_map[event_kind],
                "tool": ext_id or None,
                "text": f"{pl_name} · {ext_id or step_id}: {step_msg or event_kind.replace('_', ' ')}",
                "tone": "error" if event_kind == "step_failed" else ("ok" if event_kind == "step_completed" else "info"),
                "artifacts": step_res.get("artifacts") if isinstance(step_res.get("artifacts"), list) else [],
            },
            broadcast=True,
        )
        return

    if event_kind in ("completed", "failed"):
        ok_val = event_kind == "completed"
        await chat_stream.record_session_chat_event(
            session_id,
            {
                "id": f"pl_run:{run_id}:done",
                "source": "pipeline",
                "run_id": run_id,
                "sender": pl_name,
                "type": "milestone",
                "stage": event_kind,
                "status": "ok" if ok_val else "error",
                "ok": ok_val,
                "text": (
                    f"Pipeline '{pl_name}' completed."
                    if ok_val
                    else f"Pipeline '{pl_name}' failed: {run.get('error') or 'step error'}"
                ),
                "tone": "ok" if ok_val else "error",
            },
            broadcast=True,
        )


async def _persist_run_snapshot(
    run: Dict[str, Any],
    *,
    broadcast_event: Optional[str] = None,
) -> None:
    snap = deepcopy(run)
    _RUNS[snap["run_id"]] = snap
    if len(_RUNS) > MAX_RUN_HISTORY * 2:
        # Keep in-memory cache bounded cleanly
        oldest_keys = list(_RUNS.keys())[:-MAX_RUN_HISTORY]
        for k in oldest_keys:
            if k not in _RUN_TASKS:
                _RUNS.pop(k, None)
    async with _get_lock():
        disk_runs = _load_runs_sync()
        kept = [r for r in disk_runs if r.get("run_id") != snap["run_id"]]
        kept.insert(0, snap)
        _save_runs_sync(kept)
    if broadcast_event:
        await _broadcast_ws(
            snap.get("session_id"),
            {
                "type": "pipeline_run_updated",
                "event": broadcast_event,
                "trigger_event": snap.get("trigger_event"),
                "run": deepcopy(snap),
            },
        )


async def list_runs(limit: int = MAX_RUN_HISTORY, session_id: Optional[str] = None) -> List[Dict[str, Any]]:
    async with _get_lock():
        disk_runs = _load_runs_sync()
    merged: Dict[str, Dict[str, Any]] = {}
    for r in disk_runs:
        merged[r["run_id"]] = r
    for rid, r in _RUNS.items():
        merged[rid] = deepcopy(r)
    ordered = sorted(
        (r for r in merged.values() if session_id is None or r.get("session_id") == session_id),
        key=lambda r: (str(r.get("created_at") or ""), str(r.get("run_id") or "")),
        reverse=True,
    )
    return ordered[: max(1, min(MAX_RUN_HISTORY, int(limit)))]


async def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    clean_id = _validate_pipeline_id(run_id)
    if clean_id in _RUNS:
        return deepcopy(_RUNS[clean_id])
    async with _get_lock():
        for r in _load_runs_sync():
            if r.get("run_id") == clean_id:
                return r
    return None


def _resolve_dot_path(context: Dict[str, Any], path: str) -> Any:
    """Safely resolve a dot-path over dicts and integer-indexed lists; returns _MISSING if absent."""
    parts = [p for p in str(path or "").strip().split(".") if p]
    if not parts:
        return _MISSING
    cur: Any = context
    for part in parts:
        if part.startswith("_"):
            return _MISSING
        if isinstance(cur, dict):
            if part not in cur:
                return _MISSING
            cur = cur[part]
        elif isinstance(cur, (list, tuple)):
            if not part.isdigit():
                return _MISSING
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                return _MISSING
            cur = cur[idx]
        else:
            return _MISSING
    return cur


def _load_session_context(session_id: Optional[str]) -> Dict[str, Any]:
    if not session_id:
        return {"id": None, "name": None, "dimensions_mm": None}
    safe_sid = extensions._safe_id(session_id, "session_id")
    try:
        sdir = ensure_within_dir(SCANS_DIR, SCANS_DIR / safe_sid)
        meta_path = sdir / "session.json"
        if meta_path.is_file():
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            dims = None
            for k in ("cad_cleanup", "dual_pass_stitch", "metrology"):
                if isinstance(data.get(k), dict) and data[k].get("dimensions_mm") is not None:
                    dims = data[k].get("dimensions_mm")
                    break
            return {
                "id": safe_sid,
                "name": data.get("name") or safe_sid,
                "dimensions_mm": dims,
            }
    except Exception:
        pass
    return {"id": safe_sid, "name": safe_sid, "dimensions_mm": None}


def _filter_artifacts(artifacts: List[Dict[str, Any]], artifact_filter: List[str]) -> List[Dict[str, Any]]:
    if not artifact_filter:
        return [a for a in artifacts if isinstance(a, dict) and (a.get("relpath") or a.get("name"))]
    allowed = set(artifact_filter)
    out: List[Dict[str, Any]] = []
    for a in artifacts:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or a.get("relpath") or "").strip()
        if not name:
            continue
        if Path(name).suffix.lower() in allowed:
            out.append(a)
    return out


def _normalize_step_outputs(
    job_id: Optional[str],
    status: str,
    detail: Dict[str, Any],
    raw_result: Dict[str, Any],
    artifacts: List[Dict[str, Any]],
) -> Dict[str, Any]:
    if isinstance(detail.get("outputs"), dict):
        return dict(detail["outputs"])
    if isinstance(raw_result.get("outputs"), dict):
        return dict(raw_result["outputs"])
    art_names = [str(a.get("name") or a.get("relpath") or "") for a in artifacts if a.get("name") or a.get("relpath")]
    return {
        "job_id": job_id,
        "status": status,
        "message": str(detail.get("message") or raw_result.get("message") or ""),
        "primary_artifact": art_names[0] if art_names else None,
        "artifacts": art_names,
    }


def _build_step_result_skeleton(step: Dict[str, Any], index: int) -> Dict[str, Any]:
    return {
        "step_index": index,
        "step_id": step["step_id"],
        "extension_id": step["extension_id"],
        "label": step.get("label") or step["extension_id"],
        "trigger_on": step["trigger_on"],
        "status": "pending",
        "raw_status": None,
        "stage": None,
        "job_id": None,
        "message": "",
        "inputs_sent": {},
        "outputs": {},
        "artifacts": [],
        "events_emitted": [],
        "error": None,
        "started_at": None,
        "finished_at": None,
    }


def _skip_step_result(res: Dict[str, Any], reason: str) -> Dict[str, Any]:
    now_iso = _now_iso()
    res["status"] = "skipped"
    res["raw_status"] = "skipped"
    res["message"] = reason
    res["error"] = reason
    res["started_at"] = res["started_at"] or now_iso
    res["finished_at"] = now_iso
    res["events_emitted"].append("step.skipped")
    return res


def _sanitize_step_artifacts(
    ext_id: str,
    job_id: Optional[str],
    raw_artifacts: Any,
) -> List[Dict[str, Any]]:
    if not isinstance(raw_artifacts, list):
        return []
    clean_job: Optional[str] = None
    if job_id:
        try:
            clean_job = extensions._safe_id(str(job_id), "job_id")
        except HTTPException:
            clean_job = None
    safe_list: List[Dict[str, Any]] = []
    for art in raw_artifacts:
        if not isinstance(art, dict):
            continue
        rel = str(art.get("relpath") or art.get("name") or "").strip()
        if not rel:
            continue
        try:
            safe_rel = extensions._safe_artifact_relpath(rel)
        except HTTPException:
            continue
        entry: Dict[str, Any] = {
            **art,
            "name": str(art.get("name") or Path(safe_rel).name),
            "relpath": safe_rel,
        }
        if clean_job:
            entry["proxy_url"] = (
                f"/api/extensions/{ext_id}/jobs/{clean_job}/artifacts/{urllib.parse.quote(safe_rel, safe='/')}"
            )
        else:
            entry.pop("proxy_url", None)
        safe_list.append(entry)
    return safe_list


def _finalize_step_detail(
    step_res: Dict[str, Any],
    job_id: Optional[str],
    cur_status: str,
    detail: Dict[str, Any],
    raw_result: Dict[str, Any],
) -> None:
    ext_id = str(step_res.get("extension_id") or "")
    artifacts = _sanitize_step_artifacts(ext_id, str(job_id) if job_id else None, detail.get("artifacts"))
    step_res["raw_status"] = cur_status
    step_res["job_id"] = job_id
    step_res["artifacts"] = artifacts
    step_res["message"] = str(detail.get("message") or raw_result.get("message") or step_res.get("message") or "")
    step_res["outputs"] = _normalize_step_outputs(job_id, cur_status, detail, raw_result, artifacts)
    step_res["status"] = "completed"
    step_res["finished_at"] = _now_iso()
    if "step.completed" not in step_res["events_emitted"]:
        step_res["events_emitted"].append("step.completed")
    if artifacts and "step.artifact_ready" not in step_res["events_emitted"]:
        step_res["events_emitted"].append("step.artifact_ready")


async def _poll_until_settled(
    ext_id: str,
    job_id: str,
    initial_status: str,
    initial_detail: Optional[Dict[str, Any]],
    timeout_s: float,
    *,
    on_progress: Optional[Callable[[Dict[str, Any]], Any]] = None,
) -> Tuple[str, Dict[str, Any], Optional[str]]:
    """Poll extension job until it leaves IN_PROGRESS_STATUSES or timeout_s expires."""
    cur_status = initial_status
    detail: Dict[str, Any] = dict(initial_detail) if isinstance(initial_detail, dict) else {}
    last_seen = (
        cur_status,
        str(detail.get("stage") or ""),
        str(detail.get("message") or ""),
    )
    deadline = time.monotonic() + float(timeout_s)

    while cur_status in IN_PROGRESS_STATUSES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return cur_status, detail, f"Step timed out after {timeout_s:.1f}s while status='{cur_status}'"
        await asyncio.sleep(min(POLL_INTERVAL_S, max(0.05, remaining)))
        try:
            detail = await extensions.fetch_extension_job_detail(ext_id, job_id)
        except HTTPException as exc:
            return "failed", detail, str(exc.detail)
        except Exception as exc:
            return "failed", detail, str(exc)
        cur_status = str(detail.get("status") or cur_status).strip().lower()
        cur_seen = (
            cur_status,
            str(detail.get("stage") or ""),
            str(detail.get("message") or ""),
        )
        if on_progress is not None and cur_status in IN_PROGRESS_STATUSES and cur_seen != last_seen:
            last_seen = cur_seen
            try:
                maybe_awaitable = on_progress(detail)
                if asyncio.iscoroutine(maybe_awaitable):
                    await maybe_awaitable
            except Exception:
                pass

    return cur_status, detail, None


async def _fetch_upstream_artifacts(
    prev_res: Dict[str, Any],
    artifact_filter: List[str],
    *,
    extra_names: Optional[List[str]] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """Fetch matching artifacts from previous step's extension job within MAX_PIPELINE_ARTIFACTS_BYTES."""
    prev_ext_id = str(prev_res.get("extension_id") or "")
    prev_job_id = str(prev_res.get("job_id") or "")
    raw_arts = [a for a in (prev_res.get("artifacts") or []) if isinstance(a, dict)]
    if not prev_ext_id or not prev_job_id or not raw_arts:
        return [], 0

    selected = _filter_artifacts(raw_arts, artifact_filter)
    selected_rels = {str(a.get("relpath") or a.get("name")) for a in selected}
    if extra_names:
        for a in raw_arts:
            nm = str(a.get("name") or "")
            rl = str(a.get("relpath") or nm)
            if (nm in extra_names or rl in extra_names) and rl not in selected_rels:
                selected.append(a)
                selected_rels.add(rl)

    fetched: List[Dict[str, Any]] = []
    total_bytes = 0
    for art in selected:
        raw_rel = str(art.get("relpath") or art.get("name") or "").strip()
        if not raw_rel:
            continue
        safe_rel = extensions._safe_artifact_relpath(raw_rel)
        remaining = extensions.MAX_PIPELINE_ARTIFACTS_BYTES - total_bytes
        if remaining <= 0:
            raise HTTPException(
                status_code=413,
                detail="Upstream artifacts exceed 80 MB pipeline transfer limit.",
            )
        content, _ct, safe_name = await extensions.fetch_extension_job_artifact(
            prev_ext_id,
            prev_job_id,
            safe_rel,
            max_bytes=remaining,
        )
        total_bytes += len(content)
        if total_bytes > extensions.MAX_PIPELINE_ARTIFACTS_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Upstream artifacts exceed 80 MB pipeline transfer limit.",
            )
        fetched.append({
            "name": str(art.get("name") or safe_name),
            "relpath": safe_rel,
            "kind": str(art.get("kind") or "artifact"),
            "size_bytes": len(content),
            "base64": base64.b64encode(content).decode("ascii"),
            "source_step_id": prev_res.get("step_id"),
            "source_extension_id": prev_ext_id,
        })
    return fetched, total_bytes


async def _notify_pipeline_started(run: Dict[str, Any]) -> None:
    """Deliver a deduplicated start notification whenever a pipeline begins running."""
    try:
        from backend import notifier

        run_id = str(run.get("run_id") or "")
        raw_sid = run.get("session_id")
        session_id = str(raw_sid or run_id)
        pipeline_name = str(run.get("pipeline_name") or run.get("pipeline_id") or "Pipeline")
        part_name = str(_load_session_context(raw_sid).get("name") or session_id)
        trig = str(run.get("trigger_event") or "manual").strip()
        trig_label = {
            "on_cad_complete": "after CAD completed",
            "on_scan_complete": "after scan completed",
            "manual": "manually",
        }.get(trig, f"on {trig}")
        step_chain = " -> ".join(
            str(s.get("extension_id") or s.get("step_id") or "step")
            for s in (run.get("step_results") or [])
            if isinstance(s, dict)
        )
        body = f"{pipeline_name} started {trig_label}" + (f": {step_chain}." if step_chain else ".")
        await notifier.notify_event(
            "queue_started",
            session_id,
            f"Pipeline Started: {part_name}",
            body[:320],
            dedupe_key=f"pipeline:{run_id}:started",
            skip_osascript=bool(os.environ.get("PYTEST_CURRENT_TEST")),
        )
    except Exception:
        pass


async def _notify_pipeline_outcome(
    run: Dict[str, Any],
    *,
    paused_step: Optional[Dict[str, Any]] = None,
) -> None:
    """Deliver deduplicated notifications on pipeline pause, completion (print started/uploaded), or failure."""
    try:
        from backend import notifier

        run_id = str(run.get("run_id") or "")
        raw_sid = run.get("session_id")
        session_id = str(raw_sid or run_id)
        pipeline_name = str(run.get("pipeline_name") or run.get("pipeline_id") or "Pipeline")
        part_name = str(_load_session_context(raw_sid).get("name") or session_id)
        skip_osa = bool(os.environ.get("PYTEST_CURRENT_TEST"))
        status = str(run.get("status") or "").strip().lower()

        if status == "waiting_input":
            sr = paused_step if isinstance(paused_step, dict) else {}
            step_id = str(sr.get("step_id") or "step")
            step_label = str(sr.get("label") or sr.get("extension_id") or step_id)
            oq = sr.get("open_questions")
            first_q = str(oq[0]).strip() if isinstance(oq, list) and oq and str(oq[0]).strip() else ""
            msg = first_q or str(sr.get("message") or "Waiting for your input in OrbitScan Studio.")
            await notifier.notify_event(
                "need_help",
                session_id,
                f"OrbitScan Action Needed: {part_name}",
                f"{step_label}: {msg}"[:320],
                dedupe_key=f"pipeline:{run_id}:waiting:{step_id}:{run.get('paused_job_id') or '0'}",
                skip_osascript=skip_osa,
            )
            return

        if status == "completed":
            step_results = [s for s in (run.get("step_results") or []) if isinstance(s, dict)]
            printer_out: Optional[Dict[str, Any]] = None
            for sr in reversed(step_results):
                out = sr.get("outputs") if isinstance(sr.get("outputs"), dict) else {}
                if out.get("print_started") is True or out.get("uploaded") is True:
                    printer_out = out
                    break
            if printer_out is not None:
                printer = str(printer_out.get("printer_name") or "printer").strip() or "printer"
                fil = str(printer_out.get("selected_filament") or printer_out.get("material") or "").strip()
                if printer_out.get("print_started") is True:
                    title = f"Print Started on {printer}: {part_name}"
                    body = f"{pipeline_name} finished — print started on {printer}" + (f" ({fil})" if fil else "") + "."
                elif printer_out.get("start_blocked_reason"):
                    title = f"Start the print yourself: {part_name}"
                    body = str(printer_out["start_blocked_reason"])
                else:
                    title = f"Uploaded to {printer}: {part_name}"
                    body = f"{pipeline_name} finished — sliced file uploaded to {printer}."
                await notifier.notify_event(
                    "printer_dispatch",
                    session_id,
                    title,
                    body[:320],
                    dedupe_key=f"pipeline:{run_id}:completed",
                    skip_osascript=skip_osa,
                )
            else:
                await notifier.notify_event(
                    "extension_complete",
                    session_id,
                    f"OrbitScan Pipeline Complete: {part_name}",
                    f"{pipeline_name} completed ({len(step_results)} step(s))."[:320],
                    dedupe_key=f"pipeline:{run_id}:completed",
                    skip_osascript=skip_osa,
                )
            return

        if status == "failed":
            err_msg = str(run.get("error") or "Pipeline failed")
            await notifier.notify_event(
                "extension_error",
                session_id,
                f"OrbitScan Pipeline Failed: {part_name}",
                f"{pipeline_name}: {err_msg}"[:320],
                dedupe_key=f"pipeline:{run_id}:failed",
                skip_osascript=skip_osa,
            )
    except Exception:
        pass


async def _execute_steps_from(
    run: Dict[str, Any],
    pipeline: Dict[str, Any],
    start_index: int,
    *,
    fields_by_step: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    steps = pipeline["steps"]
    step_results: List[Dict[str, Any]] = run["step_results"]
    session_id = run.get("session_id")
    session_ctx = _load_session_context(session_id)
    trigger_ctx = {"event": run.get("trigger_event") or pipeline.get("trigger", {}).get("type", "manual")}
    fields_override_map = fields_by_step if isinstance(fields_by_step, dict) else {}

    for i in range(start_index, len(steps)):
        step = steps[i]
        step_res = step_results[i]

        # 1. Trigger gate checks
        if i == 0:
            if step["trigger_on"] != "pipeline_start":
                reason = "Step 1 requires trigger_on='pipeline_start'"
                _skip_step_result(step_res, reason)
                for j in range(1, len(steps)):
                    _skip_step_result(step_results[j], "Skipped because Step 1 was skipped")
                run["status"] = "completed"
                run["finished_at"] = _now_iso()
                run["updated_at"] = _now_iso()
                await _persist_run_snapshot(run)
                return run
        else:
            prev_res = step_results[i - 1]
            trig = step["trigger_on"]
            if trig == "prev_completed":
                if prev_res.get("status") != "completed":
                    _skip_step_result(
                        step_res,
                        f"Skipped because previous step '{prev_res.get('step_id')}' ended with status '{prev_res.get('status')}'",
                    )
                    await _persist_run_snapshot(run)
                    continue
            elif trig == "prev_artifact_ready":
                if prev_res.get("status") != "completed":
                    _skip_step_result(
                        step_res,
                        f"Skipped because previous step '{prev_res.get('step_id')}' ended with status '{prev_res.get('status')}'",
                    )
                    await _persist_run_snapshot(run)
                    continue
                matching = _filter_artifacts(prev_res.get("artifacts") or [], step.get("artifact_filter") or [])
                if not matching:
                    _skip_step_result(step_res, "Previous step produced no matching artifacts")
                    await _persist_run_snapshot(run)
                    continue
            elif trig == "prev_any_finished":
                if prev_res.get("status") not in {"completed", "failed", "skipped"}:
                    _skip_step_result(step_res, "Previous step has not finished")
                    await _persist_run_snapshot(run)
                    continue

        step_res["status"] = "running"
        step_res["started_at"] = step_res["started_at"] or _now_iso()
        run["current_step_index"] = i
        run["updated_at"] = _now_iso()
        await _persist_run_snapshot(run)

        try:
            prev_res = step_results[i - 1] if i > 0 else None
            # Resolve fields: static step defaults + run-time fields_by_step + input_mappings
            resolved_fields: Dict[str, Any] = dict(step.get("fields") or {})
            for override_key in (step["step_id"], str(i)):
                extra = fields_override_map.get(override_key)
                if isinstance(extra, dict):
                    resolved_fields.update(extra)

            dot_ctx: Dict[str, Any] = {
                "session": session_ctx,
                "trigger": trigger_ctx,
            }
            if prev_res is not None:
                dot_ctx["prev"] = {
                    "outputs": prev_res.get("outputs") or {},
                    "message": prev_res.get("message"),
                    "job_id": prev_res.get("job_id"),
                    "status": prev_res.get("status"),
                    "artifacts": prev_res.get("artifacts") or [],
                }

            artifact_mode_names: List[str] = []
            artifact_mode_mappings: List[Dict[str, Any]] = []
            for mapping in step.get("input_mappings") or []:
                val = _resolve_dot_path(dot_ctx, mapping["source"])
                if val is _MISSING or val is None:
                    # Preserve existing static fields[target_field]
                    continue
                if mapping["mode"] == "field":
                    resolved_fields[mapping["target_field"]] = val
                elif mapping["mode"] == "artifact":
                    art_ref = val.get("relpath") or val.get("name") if isinstance(val, dict) else str(val).strip()
                    if art_ref:
                        artifact_mode_names.append(art_ref)
                        artifact_mode_mappings.append({
                            "target_field": mapping["target_field"],
                            "art_ref": art_ref,
                        })

            artifacts_in: List[Dict[str, Any]] = []
            if prev_res is not None and (step.get("forward_upstream_artifacts") or artifact_mode_names):
                art_filter = step.get("artifact_filter") or []
                artifacts_in, _ = await _fetch_upstream_artifacts(
                    prev_res,
                    art_filter if step.get("forward_upstream_artifacts") else [],
                    extra_names=artifact_mode_names or None,
                )
                if not step.get("forward_upstream_artifacts") and artifact_mode_names:
                    # Only keep explicitly mapped artifacts
                    ref_set = set(artifact_mode_names)
                    artifacts_in = [
                        a for a in artifacts_in if a["name"] in ref_set or a["relpath"] in ref_set
                    ]

            promoted_mesh: Optional[Dict[str, str]] = None
            # Artifact-mode mappings can explicitly choose an artifact and populate target_field
            for am in artifact_mode_mappings:
                matched_art = next(
                    (
                        a for a in artifacts_in
                        if a["name"] == am["art_ref"]
                        or a["relpath"] == am["art_ref"]
                        or a["name"] == Path(am["art_ref"]).name
                    ),
                    None,
                )
                if matched_art is not None:
                    tf = am["target_field"]
                    if tf not in ("stl_filename", "stl_base64", "model_base64", "artifacts_in"):
                        resolved_fields[tf] = matched_art["name"]
                    if Path(matched_art["name"]).suffix.lower() in MESH_EXTENSIONS and promoted_mesh is None:
                        promoted_mesh = {
                            "stl_filename": matched_art["name"],
                            "stl_base64": matched_art["base64"],
                            "model_base64": matched_art["base64"],
                        }

            if promoted_mesh is None and step.get("promote_upstream_mesh") and artifacts_in:
                for a in artifacts_in:
                    if Path(a["name"]).suffix.lower() in MESH_EXTENSIONS:
                        promoted_mesh = {
                            "stl_filename": a["name"],
                            "stl_base64": a["base64"],
                            "model_base64": a["base64"],
                        }
                        break

            upstream_payload: Optional[Dict[str, Any]] = None
            if prev_res is not None:
                upstream_payload = {
                    "step_id": prev_res.get("step_id"),
                    "extension_id": prev_res.get("extension_id"),
                    "job_id": prev_res.get("job_id"),
                    "status": prev_res.get("status"),
                    "message": prev_res.get("message") or "",
                    "outputs": dict(prev_res.get("outputs") or {}),
                    "artifacts": [
                        {
                            "name": a.get("name"),
                            "relpath": a.get("relpath"),
                            "kind": a.get("kind"),
                            "size_bytes": a.get("size_bytes"),
                        }
                        for a in (prev_res.get("artifacts") or [])
                    ],
                }

            dispatch_payload: Dict[str, Any] = {
                "fields": resolved_fields,
                "include_photos": bool(step.get("include_photos", True)),
                "include_session_stl": bool(step.get("include_session_stl", i == 0)),
            }
            if session_id:
                dispatch_payload["session_id"] = session_id
            elif session_ctx.get("dimensions_mm") is not None:
                dispatch_payload["dimensions_mm"] = session_ctx["dimensions_mm"]
            if upstream_payload is not None:
                dispatch_payload["upstream"] = upstream_payload
            if artifacts_in:
                dispatch_payload["artifacts_in"] = artifacts_in
            if promoted_mesh is not None:
                dispatch_payload.update(promoted_mesh)

            step_res["inputs_sent"] = {
                "fields": resolved_fields,
                "include_session_stl": dispatch_payload["include_session_stl"],
                "include_photos": dispatch_payload["include_photos"],
                "promoted_mesh_filename": promoted_mesh["stl_filename"] if promoted_mesh else None,
                "artifacts_in_names": [a["name"] for a in artifacts_in],
                "upstream_step_id": prev_res.get("step_id") if prev_res else None,
            }

            step_res["status"] = "running"
            step_res["stage"] = "Starting"
            step_res["message"] = f"Dispatching to {step['extension_id']}..."
            run["updated_at"] = _now_iso()
            await _persist_run_snapshot(run, broadcast_event="step_started")
            await _emit_pipeline_blackboard_event(run, event_kind="step_started", step_res=step_res)

            dispatch_payload["_from_pipeline"] = True
            dispatch_res = await extensions.dispatch_extension_run(step["extension_id"], dispatch_payload)
            raw_result = dispatch_res.get("result") if isinstance(dispatch_res.get("result"), dict) else {}
            job_id = dispatch_res.get("job_id")
            cur_status = str(dispatch_res.get("status") or raw_result.get("status") or "queued").strip().lower()
            detail: Dict[str, Any] = (
                dict(raw_result["job"])
                if isinstance(raw_result.get("job"), dict)
                else dict(raw_result)
            )
            step_res["job_id"] = job_id

            async def _on_step_progress(d: Dict[str, Any], _sr: Dict[str, Any] = step_res) -> None:
                _sr["raw_status"] = str(d.get("status") or _sr.get("raw_status") or "running").strip().lower()
                if d.get("stage"):
                    _sr["stage"] = str(d["stage"])
                if d.get("message"):
                    _sr["message"] = str(d["message"])
                run["updated_at"] = _now_iso()
                await _persist_run_snapshot(run, broadcast_event="step_progress")

            if cur_status in IN_PROGRESS_STATUSES and job_id:
                step_res["raw_status"] = cur_status
                if detail.get("stage"):
                    step_res["stage"] = str(detail["stage"])
                if detail.get("message"):
                    step_res["message"] = str(detail["message"])
                await _persist_run_snapshot(run, broadcast_event="step_progress")
                cur_status, detail, poll_err = await _poll_until_settled(
                    step["extension_id"],
                    str(job_id),
                    cur_status,
                    detail,
                    step["timeout_s"],
                    on_progress=_on_step_progress,
                )
                if poll_err:
                    step_res["status"] = "failed"
                    step_res["raw_status"] = cur_status
                    step_res["error"] = poll_err
                    step_res["message"] = poll_err
                    step_res["finished_at"] = _now_iso()
                    step_res["events_emitted"].append("step.failed")
                    await _persist_run_snapshot(run, broadcast_event="step_failed")
                    continue

            if cur_status in PAUSED_STATUSES:
                if job_id:
                    try:
                        detail = await extensions.fetch_extension_job_detail(step["extension_id"], str(job_id))
                    except Exception:
                        pass
                step_res["status"] = "waiting_input"
                step_res["raw_status"] = cur_status
                step_res["artifacts"] = _sanitize_step_artifacts(
                    step["extension_id"],
                    str(job_id) if job_id else None,
                    detail.get("artifacts"),
                )
                step_res["message"] = str(
                    detail.get("message") or raw_result.get("message") or "Extension paused waiting for input"
                )
                oq = detail.get("open_questions") or raw_result.get("open_questions") or []
                if isinstance(oq, list):
                    step_res["open_questions"] = [str(q) for q in oq if str(q).strip()]
                fails = detail.get("failures") or raw_result.get("failures") or []
                if isinstance(fails, list):
                    step_res["failures"] = [str(f) for f in fails if str(f).strip()]
                warns = detail.get("warnings") or raw_result.get("warnings") or []
                if isinstance(warns, list):
                    step_res["warnings"] = [str(w) for w in warns if str(w).strip()]
                step_res["outputs"] = _normalize_step_outputs(
                    job_id, cur_status, detail, raw_result, step_res["artifacts"]
                )
                if "step.waiting_input" not in step_res["events_emitted"]:
                    step_res["events_emitted"].append("step.waiting_input")

                run["status"] = "waiting_input"
                run["paused_step_index"] = i
                run["paused_job_id"] = job_id
                run["updated_at"] = _now_iso()
                await _persist_run_snapshot(run, broadcast_event="waiting_input")
                await _emit_pipeline_blackboard_event(run, event_kind="waiting_input", step_res=step_res)
                await _notify_pipeline_outcome(run, paused_step=step_res)
                return run

            if cur_status in FAILED_STATUSES or not dispatch_res.get("ok", True):
                err_msg = str(
                    detail.get("error")
                    or detail.get("message")
                    or raw_result.get("error")
                    or raw_result.get("message")
                    or f"Extension exited with status '{cur_status}'"
                )
                step_res["status"] = "failed"
                step_res["raw_status"] = cur_status
                step_res["error"] = err_msg
                step_res["message"] = err_msg
                step_res["finished_at"] = _now_iso()
                step_res["events_emitted"].append("step.failed")
                await _persist_run_snapshot(run, broadcast_event="step_failed")
                await _emit_pipeline_blackboard_event(run, event_kind="step_failed", step_res=step_res)
                continue

            # Terminal success: fetch job detail if not already fetched via polling
            if job_id and (
                not isinstance(detail.get("artifacts"), list)
                or (not isinstance(detail.get("outputs"), dict) and not isinstance(raw_result.get("outputs"), dict))
            ):
                try:
                    fetched_detail = await extensions.fetch_extension_job_detail(step["extension_id"], str(job_id))
                    if isinstance(fetched_detail, dict):
                        detail = fetched_detail
                except Exception:
                    pass
            elif job_id and isinstance(detail.get("artifacts"), list):
                detail["artifacts"] = _sanitize_step_artifacts(
                    step["extension_id"],
                    str(job_id),
                    detail["artifacts"],
                )

            _finalize_step_detail(step_res, job_id, cur_status, detail, raw_result)
            await _persist_run_snapshot(run, broadcast_event="step_completed")
            await _emit_pipeline_blackboard_event(run, event_kind="step_completed", step_res=step_res)

        except HTTPException as exc:
            step_res["status"] = "failed"
            step_res["raw_status"] = "error"
            step_res["error"] = str(exc.detail)
            step_res["message"] = str(exc.detail)
            step_res["finished_at"] = _now_iso()
            step_res["events_emitted"].append("step.failed")
            await _persist_run_snapshot(run, broadcast_event="step_failed")
        except Exception as exc:
            step_res["status"] = "failed"
            step_res["raw_status"] = "error"
            step_res["error"] = str(exc)
            step_res["message"] = str(exc)
            step_res["finished_at"] = _now_iso()
            step_res["events_emitted"].append("step.failed")
            await _persist_run_snapshot(run, broadcast_event="step_failed")

    failed_step = next((s for s in step_results if s.get("status") == "failed"), None)
    if failed_step is not None:
        run["status"] = "failed"
        run["error"] = failed_step.get("error") or f"Step '{failed_step.get('step_id')}' failed"
    else:
        run["status"] = "completed"
        run["error"] = None
    run["paused_step_index"] = None
    run["paused_job_id"] = None
    run["finished_at"] = _now_iso()
    run["updated_at"] = _now_iso()
    final_ev = "failed" if failed_step is not None else "completed"
    await _persist_run_snapshot(run, broadcast_event=final_ev)
    await _emit_pipeline_blackboard_event(run, event_kind=final_ev)
    await _notify_pipeline_outcome(run)
    return run


async def execute_pipeline_by_id(
    pipeline_id: str,
    *,
    session_id: Optional[str] = None,
    fields_by_step: Optional[Dict[str, Any]] = None,
    wait: bool = True,
    trigger_event: Optional[str] = None,
) -> Dict[str, Any]:
    pipeline = await get_pipeline(pipeline_id)
    if pipeline is None:
        raise HTTPException(status_code=404, detail=f"Pipeline '{pipeline_id}' not found")

    clean_sid = extensions._safe_id(session_id, "session_id") if session_id else None
    if clean_sid:
        from backend.checkpoints import (
            CHECKPOINT_SPEC_BY_ID,
            CheckpointRequiredError,
            build_checkpoint_blocked_payload,
            has_stage_output,
            is_checkpoint_blocking,
        )

        sdir_chk = extensions.ensure_within_dir(extensions.SCANS_DIR, extensions.SCANS_DIR / clean_sid)
        meta_chk = extensions.ensure_within_dir(sdir_chk, sdir_chk / "session.json")
        if meta_chk.is_file() and not meta_chk.is_symlink():
            sdata_chk = json.loads(meta_chk.read_text(encoding="utf-8"))
            gate_to_block: Optional[str] = None
            if trigger_event == "on_scan_complete":
                if is_checkpoint_blocking(sdata_chk, "mesh_approval"):
                    gate_to_block = "mesh_approval"
            else:
                if is_checkpoint_blocking(sdata_chk, "cad_approval"):
                    gate_to_block = "cad_approval"
                elif not has_stage_output(sdata_chk, "cad_approval") and is_checkpoint_blocking(
                    sdata_chk, "mesh_approval"
                ):
                    gate_to_block = "mesh_approval"
            if gate_to_block is not None:
                from backend import server as _server

                reason = CHECKPOINT_SPEC_BY_ID[gate_to_block]["default_block_reason"]
                await _server._pause_at_checkpoint(
                    clean_sid,
                    gate_to_block,
                    reason=reason,
                    pending_action={
                        "kind": "pipeline_run",
                        "pipeline_id": pipeline["id"],
                        "fields_by_step": fields_by_step,
                        "trigger_event": trigger_event,
                        "label": f"Run pipeline: {pipeline.get('name') or pipeline['id']}",
                    },
                    notify=False,
                )
                raise CheckpointRequiredError(
                    build_checkpoint_blocked_payload(sdata_chk, gate_to_block, reason=reason)
                )
    run_id = f"prun_{uuid.uuid4().hex[:10]}"
    now_iso = _now_iso()
    run: Dict[str, Any] = {
        "run_id": run_id,
        "pipeline_id": pipeline["id"],
        "pipeline_name": pipeline["name"],
        "session_id": clean_sid,
        "trigger_event": str(trigger_event or pipeline.get("trigger", {}).get("type") or "manual"),
        "status": "running",
        "current_step_index": 0,
        "paused_step_index": None,
        "paused_job_id": None,
        "error": None,
        "created_at": now_iso,
        "updated_at": now_iso,
        "finished_at": None,
        "pipeline_snapshot": deepcopy(pipeline),
        "step_results": [_build_step_result_skeleton(s, idx) for idx, s in enumerate(pipeline["steps"])],
    }
    await _persist_run_snapshot(run, broadcast_event="started")
    await _notify_pipeline_started(run)

    if wait:
        return await _execute_steps_from(run, pipeline, 0, fields_by_step=fields_by_step)

    task = asyncio.create_task(
        _execute_steps_from(run, pipeline, 0, fields_by_step=fields_by_step),
        name=f"orbitscan-pipeline-{run_id}",
    )
    _RUN_TASKS[run_id] = task
    task.add_done_callback(lambda _t, rid=run_id: _RUN_TASKS.pop(rid, None))
    return deepcopy(run)


def _normalize_override_id_list(raw: Any, field_name: str, *, strict: bool) -> List[str]:
    if raw is None or not isinstance(raw, list):
        if strict:
            raise ValueError(f"pipeline_overrides.{field_name} must be a list of non-empty strings")
        return []
    if strict and len(raw) > MAX_PIPELINE_OVERRIDE_IDS:
        raise ValueError(
            f"pipeline_overrides.{field_name} may contain at most {MAX_PIPELINE_OVERRIDE_IDS} entries"
        )
    out: List[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            if strict:
                raise ValueError(f"pipeline_overrides.{field_name} entries must be non-empty strings")
            continue
        cleaned = item.strip()
        if not cleaned or len(cleaned) > _MAX_OVERRIDE_ID_LEN or any(ch in cleaned for ch in ("\x00", "\r", "\n")):
            if strict:
                raise ValueError(f"pipeline_overrides.{field_name} entries must be non-empty strings")
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
            if len(out) >= MAX_PIPELINE_OVERRIDE_IDS:
                break
    return out


def normalize_pipeline_overrides(raw: Any, *, strict: bool = False) -> Dict[str, Any]:
    """Normalize per-project ``pipeline_overrides`` (``auto`` | ``none`` | ``custom``).

    When ``strict=True``, rejects non-dicts, unknown keys, invalid modes, non-list
    or oversized (>50) id arrays, and non-string/empty id entries with ``ValueError``.
    """
    if strict:
        if not isinstance(raw, dict):
            raise ValueError("pipeline_overrides must be an object")
        unknown = [k for k in raw.keys() if not isinstance(k, str) or k not in _PIPELINE_OVERRIDE_KEYS]
        if unknown:
            raise ValueError(
                f"Unknown pipeline_overrides key(s): {', '.join(str(k) for k in unknown)}; "
                "allowed: mode, include_ids, exclude_ids"
            )
        if "mode" in raw:
            raw_mode = raw["mode"]
            if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in PIPELINE_OVERRIDE_MODES:
                raise ValueError(
                    f"pipeline_overrides.mode must be one of: {', '.join(PIPELINE_OVERRIDE_MODES)}"
                )
            mode = raw_mode.strip().lower()
        else:
            mode = "auto"
        include_ids = (
            _normalize_override_id_list(raw["include_ids"], "include_ids", strict=True)
            if "include_ids" in raw
            else []
        )
        exclude_ids = (
            _normalize_override_id_list(raw["exclude_ids"], "exclude_ids", strict=True)
            if "exclude_ids" in raw
            else []
        )
        return {
            "mode": mode,
            "include_ids": include_ids,
            "exclude_ids": exclude_ids,
        }

    src = raw if isinstance(raw, dict) else {}
    raw_mode = src.get("mode")
    mode = (
        raw_mode.strip().lower()
        if isinstance(raw_mode, str) and raw_mode.strip().lower() in PIPELINE_OVERRIDE_MODES
        else "auto"
    )
    return {
        "mode": mode,
        "include_ids": _normalize_override_id_list(src.get("include_ids"), "include_ids", strict=False),
        "exclude_ids": _normalize_override_id_list(src.get("exclude_ids"), "exclude_ids", strict=False),
    }


def effective_pipeline_overrides(auto_pipeline: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Resolve canonical ``pipeline_overrides`` from ``auto_pipeline`` with legacy ``skip_auto_pipelines`` fallback."""
    ap = auto_pipeline if isinstance(auto_pipeline, dict) else {}
    raw_po = ap.get("pipeline_overrides")
    if isinstance(raw_po, dict):
        return normalize_pipeline_overrides(raw_po, strict=False)
    return {
        "mode": "none" if ap.get("skip_auto_pipelines") is True else "auto",
        "include_ids": [],
        "exclude_ids": [],
    }


def is_auto_print_excluded(auto_pipeline: Optional[Dict[str, Any]]) -> bool:
    """Return True when pre-flight overrides disable direct automatic printer dispatch."""
    ap = auto_pipeline if isinstance(auto_pipeline, dict) else {}
    if ap.get("skip_auto_pipelines") is True:
        return True
    po = effective_pipeline_overrides(ap)
    return po["mode"] == "none" or (
        po["mode"] == "custom" and AUTO_PRINT_OVERRIDE_ID in po["exclude_ids"]
    )


def should_pipeline_run_for_event(
    pipeline: Dict[str, Any],
    event: str,
    *,
    auto_pipeline: Optional[Dict[str, Any]] = None,
    caller_exclude_ids: Optional[set[str]] = None,
) -> bool:
    """Return True when ``pipeline`` should fire for ``event`` under the project's ``pipeline_overrides``."""
    pl_id = str(pipeline.get("id") or "")
    if not pl_id or (caller_exclude_ids and pl_id in caller_exclude_ids):
        return False
    ap = auto_pipeline if isinstance(auto_pipeline, dict) else {}
    if ap.get("skip_auto_pipelines") is True:
        return False
    po = effective_pipeline_overrides(ap)
    mode = po["mode"]
    if mode == "none":
        return False
    trig_type = str((pipeline.get("trigger") or {}).get("type") or "manual").strip()
    if mode == "auto":
        return trig_type == event
    # mode == "custom"
    override_exclude = set(po["exclude_ids"])
    if pl_id in override_exclude:
        return False
    if trig_type == event:
        return True
    override_include = set(po["include_ids"])
    if pl_id in override_include:
        auto_cad = ap.get("auto_cad") is True
        is_final_stage = (event == "on_cad_complete") or (event == "on_scan_complete" and not auto_cad)
        if trig_type == "manual" and is_final_stage:
            return True
    return False


async def trigger_pipelines_for_event(
    trigger_event: str,
    session_id: Optional[str],
    *,
    wait: bool = False,
    exclude_ids: Optional[set[str]] = None,
) -> List[Dict[str, Any]]:
    """Find and dispatch all saved pipelines eligible for ``trigger_event`` under project overrides."""
    event = str(trigger_event or "").strip()
    if event not in VALID_PIPELINE_TRIGGERS or event == "manual":
        return []
    auto_pipeline: Optional[Dict[str, Any]] = None
    if session_id:
        try:
            clean_sid = extensions._safe_id(session_id, "session_id")
            sdir_chk = ensure_within_dir(SCANS_DIR, SCANS_DIR / clean_sid)
            meta_chk = ensure_within_dir(sdir_chk, sdir_chk / "session.json")
            if meta_chk.is_file() and not meta_chk.is_symlink():
                sdata_chk = json.loads(meta_chk.read_text(encoding="utf-8"))
                raw_ap = sdata_chk.get("auto_pipeline")
                if isinstance(raw_ap, dict):
                    auto_pipeline = raw_ap
                    po = effective_pipeline_overrides(raw_ap)
                    if po["mode"] == "none" or raw_ap.get("skip_auto_pipelines") is True:
                        return []
        except Exception:
            pass
    skip = set(exclude_ids or ())
    saved = await list_pipelines()
    dispatched: List[Dict[str, Any]] = []
    for pl in saved:
        pl_id = str(pl.get("id") or "")
        if not should_pipeline_run_for_event(
            pl,
            event,
            auto_pipeline=auto_pipeline,
            caller_exclude_ids=skip,
        ):
            continue
        try:
            run = await execute_pipeline_by_id(
                pl_id,
                session_id=session_id,
                wait=wait,
                trigger_event=event,
            )
            dispatched.append(run)
        except Exception as exc:
            dispatched.append({
                "run_id": f"err_{uuid.uuid4().hex[:8]}",
                "pipeline_id": pl_id,
                "pipeline_name": pl.get("name"),
                "session_id": session_id,
                "trigger_event": event,
                "status": "failed",
                "error": str(exc),
            })
    if dispatched and session_id:
        await _broadcast_ws(
            session_id,
            {"type": "pipelines_triggered", "trigger_event": event, "runs": deepcopy(dispatched)},
        )
    return dispatched


async def resume_pipeline_run(
    run_id: str,
    *,
    reply_message: Optional[str] = None,
    decision: Optional[str] = None,
    fields_by_step: Optional[Dict[str, Any]] = None,
    wait: bool = True,
) -> Dict[str, Any]:
    run = await get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Pipeline run '{run_id}' not found")
    if run.get("status") != "waiting_input":
        raise HTTPException(status_code=409, detail=f"Pipeline run '{run_id}' is not paused waiting for input")

    pipeline = run.get("pipeline_snapshot")
    if not isinstance(pipeline, dict):
        pipeline = await get_pipeline(str(run.get("pipeline_id") or ""))
    if not isinstance(pipeline, dict):
        raise HTTPException(status_code=404, detail="Pipeline definition for run no longer exists")

    idx = run.get("paused_step_index")
    if not isinstance(idx, int) or idx < 0 or idx >= len(pipeline["steps"]):
        raise HTTPException(status_code=409, detail="Paused step index is invalid")

    step = pipeline["steps"][idx]
    step_res = run["step_results"][idx]
    job_id = str(run.get("paused_job_id") or step_res.get("job_id") or "").strip()
    if not job_id:
        raise HTTPException(status_code=409, detail="Paused step has no job_id to resume")

    clean_reply = str(reply_message or "").strip()
    clean_dec = str(decision or "").strip().lower() or None
    if clean_reply or clean_dec:
        await extensions.reply_extension_job(step["extension_id"], job_id, clean_reply, decision=clean_dec)
    if run.get("session_id"):
        try:
            from backend import chat_stream

            await chat_stream.resolve_session_gate(
                str(run["session_id"]),
                f"pipeline:{run_id}:{step_res.get('step_id') or 'step'}",
                action_id=clean_dec or "reply",
                resolved_label=(
                    "Approved" if clean_dec == "approve" else ("Rejected" if clean_dec == "reject" else "Replied")
                ),
            )
        except Exception:
            pass

    async def _finish_resume() -> Dict[str, Any]:
        run["status"] = "running"
        run["updated_at"] = _now_iso()
        await _persist_run_snapshot(run, broadcast_event="resumed")

        detail = await extensions.fetch_extension_job_detail(step["extension_id"], job_id)
        cur_status = str(detail.get("status") or "").strip().lower()
        if cur_status in IN_PROGRESS_STATUSES:
            cur_status, detail, poll_err = await _poll_until_settled(
                step["extension_id"],
                job_id,
                cur_status,
                detail,
                step["timeout_s"],
            )
            if poll_err:
                step_res["status"] = "failed"
                step_res["raw_status"] = cur_status
                step_res["error"] = poll_err
                step_res["message"] = poll_err
                step_res["finished_at"] = _now_iso()
                step_res["events_emitted"].append("step.failed")
                run["paused_step_index"] = None
                run["paused_job_id"] = None
                await _persist_run_snapshot(run)
                return await _execute_steps_from(run, pipeline, idx + 1, fields_by_step=fields_by_step)

        if cur_status in PAUSED_STATUSES:
            step_res["status"] = "waiting_input"
            step_res["raw_status"] = cur_status
            step_res["message"] = str(detail.get("message") or "Still waiting for input")
            raw_oq = detail.get("open_questions")
            step_res["open_questions"] = (
                [str(q) for q in raw_oq if str(q).strip()]
                if isinstance(raw_oq, list)
                else []
            )
            raw_fails = detail.get("failures")
            step_res["failures"] = (
                [str(f) for f in raw_fails if str(f).strip()]
                if isinstance(raw_fails, list)
                else []
            )
            raw_warns = detail.get("warnings")
            step_res["warnings"] = (
                [str(w) for w in raw_warns if str(w).strip()]
                if isinstance(raw_warns, list)
                else []
            )
            run["status"] = "waiting_input"
            run["updated_at"] = _now_iso()
            await _persist_run_snapshot(run, broadcast_event="waiting_input")
            await _notify_pipeline_outcome(run, paused_step=step_res)
            return run

        if cur_status in FAILED_STATUSES:
            err_msg = str(detail.get("error") or detail.get("message") or f"Extension failed ({cur_status})")
            step_res["status"] = "failed"
            step_res["raw_status"] = cur_status
            step_res["error"] = err_msg
            step_res["message"] = err_msg
            step_res["finished_at"] = _now_iso()
            step_res["events_emitted"].append("step.failed")
        else:
            _finalize_step_detail(step_res, job_id, cur_status or "completed", detail, detail)

        run["paused_step_index"] = None
        run["paused_job_id"] = None
        await _persist_run_snapshot(run)
        return await _execute_steps_from(run, pipeline, idx + 1, fields_by_step=fields_by_step)

    if wait:
        return await _finish_resume()

    task = asyncio.create_task(_finish_resume(), name=f"orbitscan-pipeline-resume-{run_id}")
    _RUN_TASKS[run_id] = task
    task.add_done_callback(lambda _t, rid=run_id: _RUN_TASKS.pop(rid, None))
    return deepcopy(run)


@router.get("")
async def api_list_pipelines(session_id: Optional[str] = None) -> Dict[str, Any]:
    """Saved pipelines are shared; `session_id` limits the run history to one project."""
    pipelines = await list_pipelines()
    runs = await list_runs(session_id=session_id)
    return {"pipelines": pipelines, "runs": runs}


@router.post("")
async def api_save_pipeline(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    pipeline = await save_pipeline(payload)
    return {"ok": True, "pipeline": pipeline}


@router.get("/runs")
async def api_list_pipeline_runs() -> Dict[str, Any]:
    return {"runs": await list_runs()}


@router.get("/runs/{run_id}")
async def api_get_pipeline_run(run_id: str) -> Dict[str, Any]:
    run = await get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    return run


@router.get("/runs/{run_id}/steps/{step_id}/artifacts/{name:path}")
async def api_pipeline_run_step_artifact(
    run_id: str,
    step_id: str,
    name: str,
    inline: Optional[str] = None,
) -> Response:
    clean_run_id = str(run_id or "").strip()
    clean_step_id = str(step_id or "").strip()
    if not clean_run_id or not _SAFE_ID_RE.match(clean_run_id):
        raise HTTPException(status_code=400, detail="Invalid run_id")
    if not clean_step_id or not _SAFE_ID_RE.match(clean_step_id):
        raise HTTPException(status_code=400, detail="Invalid step_id")
    run = await get_run(clean_run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Pipeline run not found")
    step_res = next(
        (
            sr
            for sr in (run.get("step_results") or [])
            if isinstance(sr, dict) and sr.get("step_id") == clean_step_id
        ),
        None,
    )
    if step_res is None:
        raise HTTPException(status_code=404, detail="Pipeline step not found")
    ext_id = str(step_res.get("extension_id") or "").strip()
    job_id = str(step_res.get("job_id") or "").strip()
    if not ext_id or not job_id:
        raise HTTPException(status_code=404, detail="Pipeline step has no extension job artifacts")
    content, safe_ct, safe_name = await extensions.fetch_extension_job_artifact(ext_id, job_id, name)
    return extensions.safe_inline_artifact_response(
        content,
        safe_name,
        inline=extensions.parse_inline_query_param(inline),
        default_media_type=safe_ct,
        part_name=await asyncio.to_thread(project_name, extensions.SCANS_DIR / Path(str(run.get("session_id") or "-")).name),
    )


@router.post("/runs/{run_id}/resume")
async def api_resume_pipeline_run(
    run_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    payload = payload or {}
    reply_message = payload.get("reply_message")
    if reply_message is None:
        reply_message = payload.get("message")
    decision = str(payload.get("decision") or "").strip().lower() or None
    fields_by_step = payload.get("fields_by_step") if isinstance(payload.get("fields_by_step"), dict) else None
    wait = bool(payload.get("wait", True))
    return await resume_pipeline_run(
        run_id,
        reply_message=str(reply_message) if reply_message is not None else None,
        decision=decision,
        fields_by_step=fields_by_step,
        wait=wait,
    )


@router.delete("/{pipeline_id}")
async def api_delete_pipeline(pipeline_id: str) -> Dict[str, Any]:
    deleted = await delete_pipeline(pipeline_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Pipeline not found")
    return {"ok": True, "deleted": pipeline_id}


@router.post("/{pipeline_id}/run")
async def api_run_pipeline(
    pipeline_id: str,
    payload: Optional[Dict[str, Any]] = Body(default=None),
) -> Dict[str, Any]:
    payload = payload or {}
    session_id = str(payload.get("session_id") or "").strip() or None
    fields_by_step = payload.get("fields_by_step") if isinstance(payload.get("fields_by_step"), dict) else None
    wait = bool(payload.get("wait", True))
    trigger_event = str(payload.get("trigger_event") or "").strip() or None
    return await execute_pipeline_by_id(
        pipeline_id,
        session_id=session_id,
        fields_by_step=fields_by_step,
        wait=wait,
        trigger_event=trigger_event,
    )
