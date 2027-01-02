# SPDX-License-Identifier: AGPL-3.0-or-later
"""OrbitScan CAD Agent — Persistent job state, config storage, paths, locks, and workspace artifact helpers."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from fastapi import HTTPException, Request

from backend.cad_adapters import ADAPTER_SPECS, resolve_default_cad_adapter
from backend.job_runner import heavy_job_runner, is_process_alive
from backend.part_models import pick_part_model
from backend.security import ensure_within_dir, get_api_token

def _sync_pkg_attr(name: str, value: Any) -> None:
    """Keep backend.cad_agent facade & submodules synchronized on scalar rebinds."""
    pkg = sys.modules.get("backend.cad_agent")
    if pkg is not None:
        setattr(pkg, name, value)


ROOT_DIR = Path(__file__).resolve().parent.parent.parent

SCANS_DIR = ROOT_DIR / "scans"

heavy_job_runner.set_scans_dir_getter(lambda: SCANS_DIR)

_WS_BROADCASTER: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None
_WS_LAST_SENT: Dict[str, Tuple[float, Tuple[Any, ...]]] = {}
_WS_THROTTLE_S: float = 0.5
_WS_IMMEDIATE_STATUSES = frozenset({
    "queued",
    "paused",
    "handoff_ready",
    "completed",
    "failed",
    "cancelled",
    "interrupted",
})


def set_ws_broadcaster(
    broadcaster: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]],
) -> None:
    """Register the async WebSocket broadcast callback ``(scan_id, payload) -> None``."""
    global _WS_BROADCASTER
    _WS_BROADCASTER = broadcaster
    _sync_pkg_attr("_WS_BROADCASTER", broadcaster)


_MAX_CHAT_EVENTS = 300
_HOME_PATH_RE = re.compile(r"/(?:Users|home)/[^/\s\"']+/")
_REVIEW_TOOLS = frozenset({"review_packet", "review_record", "independent_review"})


def _infer_cad_event_source(job: Dict[str, Any], event: Dict[str, Any]) -> str:
    raw_src = str(event.get("source") or "").strip().lower()
    if raw_src in ("cad", "review"):
        return raw_src
    stage = str(event.get("stage") or "").strip().lower()
    sender = str(event.get("sender") or "").strip().lower()
    tool = str(event.get("tool") or "").strip().lower()
    if stage == "independent_review" or "reviewer" in sender or tool in _REVIEW_TOOLS:
        return "review"
    if str(job.get("stage") or "").strip().lower() == "independent_review" and event.get("type") != "user":
        return "review"
    return "cad"


def _mirror_cad_event_to_blackboard(job: Dict[str, Any], cleaned: Dict[str, Any]) -> None:
    """Mirror a CAD/Reviewer event into `chat_stream` (write-only; reviewer never reads builder chat)."""
    scan_id = str(job.get("scan_id") or "").strip()
    if not scan_id:
        return
    try:
        from backend import chat_stream

        mirrored = dict(cleaned)
        mirrored["source"] = _infer_cad_event_source(job, cleaned)
        if job.get("id") and not mirrored.get("run_id"):
            mirrored["run_id"] = str(job["id"])
        chat_stream.record_session_chat_event_sync(scan_id, mirrored, broadcast=True)
    except Exception:
        logger.debug("Blackboard mirror skipped for CAD job %s", job.get("id"), exc_info=True)


def emit_cad_gate_events_for_job(job: Dict[str, Any]) -> None:
    """Emit canonical gate cards (`cad_question`, `cad_exec_consent`, `cad_usage_limit`) for a CAD job."""
    if not isinstance(job, dict):
        return
    scan_id = str(job.get("scan_id") or "").strip()
    job_id = str(job.get("id") or "").strip()
    if not scan_id or not job_id:
        return
    try:
        from backend import chat_stream
    except Exception:
        return

    st_low = str(job.get("status") or "").strip().lower()
    if st_low == "waiting_input" and job.get("waiting_for_part_flip") is not True:
        q_text = str(job.get("pending_question") or "CAD Agent is waiting for your reply.").strip()
        gate_id = f"cad_question:{job_id}"
        chat_stream.record_session_chat_event_sync(
            scan_id,
            {
                "id": f"gate:{gate_id}",
                "source": "cad",
                "run_id": job_id,
                "sender": "CAD Agent",
                "type": "gate",
                "stage": str(job.get("stage") or "waiting_input"),
                "status": "pending",
                "text": q_text,
                "tone": "warn",
                "gate": {
                    "gate_id": gate_id,
                    "gate_kind": "cad_question",
                    "status": "pending",
                    "blocking": True,
                    "title": "CAD Agent needs your input",
                    "detail": q_text,
                    "inspect_target": {"stage": 3, "layer": "cad"},
                    "actions": [
                        {"id": "reply", "label": "Continue", "cls": "primary"},
                        {"id": "cancel", "label": "Cancel Job", "cls": "ghost"},
                    ],
                    "meta": {"job_id": job_id},
                },
            },
            broadcast=True,
        )

    if str(job.get("handoff_reason") or "").strip().lower() == "exec_consent_required":
        detail_txt = str(
            job.get("handoff_detail")
            or "Enable 1-Click Local Agent Execution in OrbitScan Settings to launch this CAD agent automatically."
        ).strip()
        gate_id = f"cad_exec_consent:{job_id}"
        chat_stream.record_session_chat_event_sync(
            scan_id,
            {
                "id": f"gate:{gate_id}",
                "source": "cad",
                "run_id": job_id,
                "sender": "CAD Agent",
                "type": "gate",
                "stage": "handoff_ready",
                "status": "pending",
                "text": detail_txt,
                "tone": "warn",
                "gate": {
                    "gate_id": gate_id,
                    "gate_kind": "cad_exec_consent",
                    "status": "pending",
                    "blocking": True,
                    "title": "Local Agent Execution Required",
                    "detail": detail_txt,
                    "inspect_target": None,
                    "actions": [
                        {"id": "enable", "label": "Enable Local Agent Execution", "cls": "primary"},
                        {"id": "dismiss", "label": "Dismiss", "cls": "ghost"},
                    ],
                    "meta": {"job_id": job_id},
                },
            },
            broadcast=True,
        )

    ul = job.get("usage_limit")
    if st_low == "paused" and (str(job.get("pause_reason") or "").lower() == "usage_limit" or isinstance(ul, dict)):
        ul_msg = (
            str(ul.get("message") or job.get("error") or "AI provider usage limit reached.").strip()
            if isinstance(ul, dict)
            else str(job.get("error") or "AI provider usage limit reached.").strip()
        )
        gate_id = f"cad_usage_limit:{job_id}"
        chat_stream.record_session_chat_event_sync(
            scan_id,
            {
                "id": f"gate:{gate_id}",
                "source": "cad",
                "run_id": job_id,
                "sender": "CAD Agent",
                "type": "gate",
                "stage": "usage_limit",
                "status": "pending",
                "text": ul_msg,
                "tone": "warn",
                "gate": {
                    "gate_id": gate_id,
                    "gate_kind": "cad_usage_limit",
                    "status": "pending",
                    "blocking": True,
                    "title": "AI Provider Usage Limit Reached",
                    "detail": ul_msg,
                    "inspect_target": {"stage": 3, "layer": "cad"},
                    "actions": [
                        {"id": "resume", "label": "Resume / Retry", "cls": "primary"},
                        {"id": "cancel", "label": "Cancel Job", "cls": "ghost"},
                    ],
                    "meta": {"job_id": job_id},
                },
            },
            broadcast=True,
        )


def append_job_chat_event(
    job: Dict[str, Any],
    event: Dict[str, Any],
    *,
    max_events: int = _MAX_CHAT_EVENTS,
) -> Dict[str, Any]:
    """Append or update in-place a structured `job["chat_events"]` item keyed strictly by `event["id"]`."""
    if not isinstance(job, dict) or not isinstance(event, dict):
        return {}
    ev_id = str(event.get("id") or "").strip() or f"ev_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    cleaned: Dict[str, Any] = dict(event)
    cleaned["id"] = ev_id
    cleaned.setdefault("type", "assistant")
    cleaned.setdefault("ts", round(time.time(), 3))
    for tk in ("text", "args_summary", "result_summary", "label"):
        if isinstance(cleaned.get(tk), str):
            cleaned[tk] = _HOME_PATH_RE.sub("~/", cleaned[tk])

    events = job.get("chat_events")
    if not isinstance(events, list):
        events = []
        job["chat_events"] = events
    result_ev: Optional[Dict[str, Any]] = None
    for idx in range(len(events) - 1, -1, -1):
        existing = events[idx]
        if isinstance(existing, dict) and existing.get("id") == ev_id:
            merged = dict(existing)
            merged.update(cleaned)
            events[idx] = merged
            result_ev = merged
            break
    if result_ev is None:
        events.append(cleaned)
        if len(events) > max_events:
            del events[: len(events) - max_events]
        result_ev = cleaned
    _mirror_cad_event_to_blackboard(job, result_ev)
    return result_ev


def build_cad_job_ws_payload(job: Dict[str, Any]) -> Dict[str, Any]:
    """Build a strictly allowlisted, secret-free & path-free ``cad_job_updated`` WS payload."""
    job_id = str(job.get("id") or "")
    scan_id = str(job.get("scan_id") or "")
    status = str(job.get("status") or "")
    stage = str(job.get("stage") or "")
    status_low = status.lower()

    queue_pos: Optional[int] = None
    if status_low == "queued":
        raw_q = job.get("queue_position")
        if isinstance(raw_q, int) and not isinstance(raw_q, bool) and raw_q > 0:
            queue_pos = raw_q
        else:
            queue_pos = heavy_job_runner.get_queue_position(job_id)

    elapsed_val: Optional[int] = None
    last_act_age: Optional[float] = None
    now_ts = time.time()
    if status_low in ("running", "waiting_input"):
        raw_started = job.get("started_epoch")
        if raw_started is not None and not isinstance(raw_started, bool):
            try:
                started_f = float(raw_started)
                if math.isfinite(started_f):
                    elapsed_val = int(max(0.0, now_ts - started_f))
            except (TypeError, ValueError):
                elapsed_val = None
        raw_act = job.get("last_activity_epoch")
        if raw_act is not None and not isinstance(raw_act, bool):
            try:
                act_f = float(raw_act)
                if math.isfinite(act_f):
                    last_act_age = round(max(0.0, now_ts - act_f), 1)
            except (TypeError, ValueError):
                last_act_age = None
    else:
        raw_el = job.get("elapsed_seconds")
        if raw_el is not None and not isinstance(raw_el, bool):
            try:
                el_f = float(raw_el)
                if math.isfinite(el_f):
                    elapsed_val = int(max(0.0, el_f))
            except (TypeError, ValueError):
                elapsed_val = None
        raw_age = job.get("last_activity_age_seconds")
        if raw_age is not None and not isinstance(raw_age, bool):
            try:
                age_f = float(raw_age)
                if math.isfinite(age_f):
                    last_act_age = round(max(0.0, age_f), 1)
            except (TypeError, ValueError):
                last_act_age = None

    from backend.cad_agent.diagnostics import compute_job_ui_state

    return {
        "type": "cad_job_updated",
        "scan_id": scan_id,
        "job_id": job_id,
        "status": status,
        "ui_state": compute_job_ui_state(job),
        "stage": stage,
        "queue_position": queue_pos,
        "process_alive": bool(job.get("process_alive", False)),
        "elapsed_seconds": elapsed_val,
        "last_activity_age_seconds": last_act_age,
        "chat_event_count": len(job.get("chat_events") or []),
        "updated_at": _now_iso(),
    }


def emit_cad_job_updated(job: Dict[str, Any], *, force: bool = False) -> None:
    """Broadcast a lightweight ``cad_job_updated`` event (throttled >=0.5s for repeated stage ticks)."""
    broadcaster = _WS_BROADCASTER
    if broadcaster is None or not isinstance(job, dict):
        return
    scan_id = str(job.get("scan_id") or "").strip()
    job_id = str(job.get("id") or "").strip()
    if not scan_id or not job_id:
        return

    payload = build_cad_job_ws_payload(job)
    sig = (
        payload["status"],
        payload["stage"],
        payload["queue_position"],
        payload["process_alive"],
        payload["chat_event_count"],
    )
    now_m = time.monotonic()
    prev = _WS_LAST_SENT.get(job_id)
    is_immediate = force or payload["status"].lower() in _WS_IMMEDIATE_STATUSES or (prev is None) or (prev[1] != sig)
    if not is_immediate and prev is not None and (now_m - prev[0]) < _WS_THROTTLE_S:
        return

    _WS_LAST_SENT[job_id] = (now_m, sig)
    if len(_WS_LAST_SENT) > 128:
        _WS_LAST_SENT.pop(next(iter(_WS_LAST_SENT)))

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            await broadcaster(scan_id, payload)
        except Exception:
            logger.debug("WS cad_job_updated broadcast failed for %s", job_id, exc_info=True)

    loop.create_task(_send(), name=f"orbitscan-ws-cad-job-{job_id}")


def _submit_cad_heavy_job(
    *,
    job_id: str,
    scan_id: str,
    job: Dict[str, Any],
    job_dir: Path,
    coro_factory: Callable[[], Awaitable[Any]],
    task_name: str,
) -> asyncio.Task[Any]:
    """Submit a CAD job through the shared heavy-job queue and sync backward-compatible task mirrors."""
    global _ACTIVE_JOB_TASK

    def _on_queued(pos: int) -> None:
        job["status"] = "queued"
        job["stage"] = "queued"
        job["queue_position"] = pos
        job["latest_activity"] = f"Queued behind active heavy job (position #{pos})…"
        job["last_activity_at"] = _now_iso()
        job["last_activity_epoch"] = time.time()
        _save_job_state(job_dir, job)
        emit_cad_job_updated(job, force=True)

    def _on_queue_pos_change(pos: Optional[int]) -> None:
        job["queue_position"] = pos
        if pos is not None and str(job.get("status") or "").lower() == "queued":
            job["latest_activity"] = f"Queued behind active heavy job (position #{pos})…"
        emit_cad_job_updated(job, force=True)

    def _on_start() -> None:
        if str(job.get("status") or "").lower() == "queued":
            job["status"] = "running"
            job["started_epoch"] = time.time()
        job["queue_position"] = None
        job["last_activity_at"] = _now_iso()
        job["last_activity_epoch"] = time.time()
        emit_cad_job_updated(job, force=True)

    task = heavy_job_runner.submit(
        job_id=job_id,
        kind="cad_agent",
        scan_id=scan_id,
        coro_factory=coro_factory,
        on_queued=_on_queued,
        on_start=_on_start,
        on_queue_position_change=_on_queue_pos_change,
        task_name=task_name,
    )
    _JOB_TASKS[job_id] = task
    _ACTIVE_JOB_TASK = task
    _sync_pkg_attr("_ACTIVE_JOB_TASK", task)

    def _on_done(_t: asyncio.Task[Any], jid: str = job_id) -> None:
        global _ACTIVE_JOB_TASK
        _JOB_TASKS.pop(jid, None)
        if _ACTIVE_JOB_TASK is _t:
            next_live = next((t for t in _JOB_TASKS.values() if not t.done()), None)
            _ACTIVE_JOB_TASK = next_live
            _sync_pkg_attr("_ACTIVE_JOB_TASK", next_live)

    task.add_done_callback(_on_done)
    return task

SKILL_MD_PATH = ROOT_DIR / "skills" / "mesh-to-cad" / "SKILL.md"

SCAN_VIEWS_PNG = "scan_reference_views.png"

SCAN_SECTIONS_PNG = "scan_sections.png"

SCAN_PHOTOS_PNG = "scan_photos_sheet.png"

FACE_RELIEF_PNG = "face_relief_sheet.png"

DEFAULT_CAD_MAX_ATTEMPTS = 8

MIN_CAD_MAX_ATTEMPTS = 1

MAX_CAD_MAX_ATTEMPTS = 12

DEFAULT_CAD_REVISION_MAX_ATTEMPTS = 4

MIN_CAD_REVISION_MAX_ATTEMPTS = 1

MAX_CAD_REVISION_MAX_ATTEMPTS = MAX_CAD_MAX_ATTEMPTS

_MAX_IMAGE_FILE_BYTES = 50 * 1024 * 1024

_MAX_TOTAL_IMAGE_ATTACHMENT_BYTES = 12 * 1024 * 1024

_MAX_RECENT_MODELS_PER_PROVIDER = 8

_CONFIG_LOCK = threading.Lock()

_ASCII_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")

MAX_MARKUP_PNG_BYTES = 15 * 1024 * 1024

logger = logging.getLogger("backend.cad_agent")

_JOBS: Dict[str, Dict[str, Any]] = {}

_JOB_TASKS: Dict[str, asyncio.Task] = {}

_ACTIVE_JOB_TASK: Optional[asyncio.Task] = None

_PERSISTED_JOBS_LOADED: bool = False


async def cancel_jobs_for_scan(scan_id: str) -> int:
    """Cancel any active CAD agent jobs belonging to `scan_id` (used before deleting a session, M3)."""
    cancelled = 0
    for jid, job in list(_JOBS.items()):
        if str(job.get("scan_id") or "") != str(scan_id):
            continue
        if str(job.get("status") or "").lower() in ("running", "queued", "waiting_input"):
            job["status"] = "cancelled"
            job["failure_guidance"] = None
            job["stage"] = "cancelled"
            job["queue_position"] = None
            job["process_alive"] = False
            job["error"] = "Session deleted"
            emit_cad_job_updated(job, force=True)
            cancelled += 1
        await heavy_job_runner.cancel_job(jid)
        task = _JOB_TASKS.pop(jid, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        _JOBS.pop(jid, None)
    return cancelled


def _save_job_state(job_dir: Path, job: Dict[str, Any]) -> None:
    """Persist job state atomically to `job_dir/job_state.json` if the parent scan session still exists.

    Never raises: a job must be able to finish or clean up on a full disk. A failure is logged and kept on the job
    as `state_save_error` until a later save works.
    """
    tmp_path: Optional[Path] = None
    previous_error = job.pop("state_save_error", None)
    try:
        # Guard against resurrecting a deleted scan session directory (M3)
        session_dir = job_dir.parent.parent
        if not (session_dir / "session.json").is_file():
            return
        job_dir.mkdir(parents=True, exist_ok=True)
        state_path = ensure_within_dir(job_dir, job_dir / "job_state.json")
        tmp_path = state_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(job, indent=2, default=str), encoding="utf-8")
        tmp_path.replace(state_path)
    except Exception as exc:
        logger.exception("Could not save the state of CAD job %s", job.get("id"))
        # No path in the message: the page shows it, and paths can contain the user's name.
        reason = (exc.strerror if isinstance(exc, OSError) else None) or type(exc).__name__
        job["state_save_error"] = f"Could not save this job's progress: {reason}. It may be lost if Studio restarts."
        if previous_error is None and isinstance(job.get("log"), list):
            job["log"].append(job["state_save_error"])
        try:
            # The file on disk is now older than this job, so it must not be loaded over it.
            job["_disk_mtime"] = (job_dir / "job_state.json").stat().st_mtime
        except OSError:
            pass
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    emit_cad_gate_events_for_job(job)
    emit_cad_job_updated(job)


def active_job_ids() -> list[str]:
    """CAD jobs that a restart would interrupt, including ones an outside agent is working on."""
    _load_persisted_jobs()
    active = set(heavy_job_runner.active_ids_by_kind("cad_agent"))
    for jid, job in list(_JOBS.items()):
        task = _JOB_TASKS.get(jid)
        if task is not None and not task.done():
            active.add(jid)
            continue
        if str(job.get("status") or "").lower() == "handoff_ready":
            # An outside agent claims a job by writing to its file
            job = _get_or_load_job(jid) or job
        if str(job.get("status") or "").lower() in ("queued", "running", "waiting_input"):
            active.add(jid)
    return sorted(active)


def _load_persisted_jobs() -> None:
    """Populate `_JOBS` from persisted `scans/*/cad_job/*/job_state.json` files (once per process)."""
    global _PERSISTED_JOBS_LOADED
    if _PERSISTED_JOBS_LOADED:
        return
    _PERSISTED_JOBS_LOADED = True
    _sync_pkg_attr("_PERSISTED_JOBS_LOADED", True)
    if not SCANS_DIR.is_dir():
        return
    try:
        for state_file in sorted(SCANS_DIR.glob("*/cad_job/*/job_state.json")):
            if state_file.is_symlink() or not state_file.is_file():
                continue
            try:
                data = json.loads(state_file.read_text(encoding="utf-8"))
                jid = str(data.get("id") or state_file.parent.name)
                if jid and jid not in _JOBS and isinstance(data, dict):
                    # If the server restarted mid-run, check saved PID/PGID before marking interrupted
                    st_low = str(data.get("status") or "").lower()
                    if st_low in ("running", "waiting_input", "queued"):
                        saved_pid = data.get("pid")
                        saved_pgid = data.get("pgid")
                        cmd_hint = data.get("process_cmd_hint")
                        if (
                            st_low in ("running", "waiting_input")
                            and isinstance(saved_pid, int)
                            and is_process_alive(
                                saved_pid,
                                pgid=saved_pgid if isinstance(saved_pgid, int) else None,
                                cmd_hint=cmd_hint,
                            )
                        ):
                            data["process_alive"] = True
                            data["queue_position"] = None
                        else:
                            data["status"] = "interrupted"
                            data["process_alive"] = False
                            data["queue_position"] = None
                            data["pid"] = None
                            data["pgid"] = None
                    # Without this, the next look at the job would load "running" from the same file again
                    data["_disk_mtime"] = state_file.stat().st_mtime
                    _JOBS[jid] = data
            except Exception:
                logger.warning("Skipped an unreadable CAD job file: %s", state_file, exc_info=True)
    except Exception:
        logger.exception("Could not load saved CAD jobs")


def _get_or_load_job(job_id: str) -> Optional[Dict[str, Any]]:
    _load_persisted_jobs()
    clean_id = _safe_scan_id(job_id)
    in_mem = _JOBS.get(clean_id)
    # Check disk state so external MCP agents updating job_state.json stream live into the UI (R3 Item 3)
    if SCANS_DIR.is_dir():
        for state_file in SCANS_DIR.glob(f"*/cad_job/{clean_id}/job_state.json"):
            if state_file.is_file() and not state_file.is_symlink():
                try:
                    disk_mtime = state_file.stat().st_mtime
                    mem_mtime = float(in_mem.get("_disk_mtime", 0.0)) if isinstance(in_mem, dict) else -1.0
                    # Reload from disk if not in memory, OR if external process updated it while no local task owns it
                    local_task = _JOB_TASKS.get(clean_id)
                    local_running = local_task is not None and not local_task.done()
                    if in_mem is None or (not local_running and disk_mtime > mem_mtime + 1e-4):
                        data = json.loads(state_file.read_text(encoding="utf-8"))
                        if isinstance(data, dict):
                            data["_disk_mtime"] = disk_mtime
                            _JOBS[clean_id] = data
                            return data
                except Exception:
                    pass
    return in_mem


def _select_eval_scan_mesh(job_dir: Path, raw_mesh_path: Path) -> Path:
    """Prefer the cleaned/leveled scan produced in `job_dir/work/` over raw table-contaminated scans."""
    for rel in (
        "work/scan_canonical.stl",
        "work/scan_clean_aligned.stl",
        "work/scan_clean.stl",
        "work/scan_leveled.stl",
    ):
        cand = job_dir / rel
        if cand.is_file() and not cand.is_symlink() and cand.stat().st_size > 0:
            try:
                return ensure_within_dir(job_dir, cand)
            except ValueError:
                continue
    return raw_mesh_path


def _refresh_job_artifacts(job: Dict[str, Any], job_dir: Path, job_id: str) -> None:
    """Discover all user-facing deliverables in `job_dir` (excluding internal `.camera.json` / `job_state.json`)."""
    known_names = {a["name"] for a in job.get("artifacts", [])}
    deliverable_exts = {".stl", ".step", ".stp", ".3mf", ".sc", ".py", ".scad", ".png", ".json", ".md"}
    for fpath in sorted(job_dir.iterdir()):
        if fpath.is_symlink() or not fpath.is_file() or fpath.name.startswith("."):
            continue
        lname = fpath.name.lower()
        if lname.endswith(".camera.json") or lname == "job_state.json":
            continue
        if fpath.suffix.lower() not in deliverable_exts:
            continue
        if fpath.name not in known_names:
            job["artifacts"].append({
                "name": fpath.name,
                "url": f"/api/cad-agent/jobs/{job_id}/artifacts/{fpath.name}",
            })
            known_names.add(fpath.name)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _config_path() -> Path:
    return SCANS_DIR / "_cad_agent_config.json"


def _load_raw_config() -> Dict[str, Any]:
    from backend.cad_agent.providers import (
        PROVIDER_SPECS,
        _parse_auto_fallback_max_usd,
        _sanitize_auto_fallback_allowlist,
        _sanitize_recent_models,
        _validate_provider_url,
    )

    cfg_path = _config_path()
    default_adapter = resolve_default_cad_adapter()
    default_cfg: Dict[str, Any] = {
        "ai_provider": "external_agent",
        "model": PROVIDER_SPECS["external_agent"].default_model,
        "base_url": "",
        "api_key": "",
        "provider_credentials": {},
        "cad_adapter": default_adapter,
        "cad_settings": {},
        "recent_models": {},
        "allow_auto_fallback": False,
        "auto_fallback_allowlist": [],
        "auto_fallback_max_usd": 1.0,
        "allow_ai_rig_control": False,
    }
    if not cfg_path.is_file():
        return default_cfg
    try:
        loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            merged = dict(default_cfg)
            merged.update(loaded)
            if merged.get("ai_provider") not in PROVIDER_SPECS:
                merged["ai_provider"] = "external_agent"
            raw_adapter = str(merged.get("cad_adapter") or "").strip().lower()
            if not raw_adapter or raw_adapter == "auto" or raw_adapter not in ADAPTER_SPECS:
                merged["cad_adapter"] = resolve_default_cad_adapter(cad_settings=merged.get("cad_settings") if isinstance(merged.get("cad_settings"), dict) else None)
            else:
                merged["cad_adapter"] = raw_adapter
            if not isinstance(merged.get("cad_settings"), dict):
                merged["cad_settings"] = {}
            merged["recent_models"] = _sanitize_recent_models(merged.get("recent_models"))
            merged["allow_ai_rig_control"] = merged.get("allow_ai_rig_control") is True
            merged["allow_auto_fallback"] = merged.get("allow_auto_fallback") is True
            merged["auto_fallback_allowlist"] = _sanitize_auto_fallback_allowlist(
                merged.get("auto_fallback_allowlist"),
                strict=False,
            )
            try:
                merged["auto_fallback_max_usd"] = _parse_auto_fallback_max_usd(
                    merged.get("auto_fallback_max_usd", 1.0)
                )
            except ValueError:
                merged["auto_fallback_max_usd"] = 1.0
            raw_creds = merged.get("provider_credentials")
            clean_creds: Dict[str, Dict[str, str]] = {}
            if isinstance(raw_creds, dict):
                for k, v in raw_creds.items():
                    pid = str(k or "").strip().lower()
                    if pid not in PROVIDER_SPECS:
                        continue
                    # Only accept host-bound {"api_key": ..., "base_url": ...} dicts;
                    # ignore legacy bare strings so an unbound key can never leak to another host.
                    if isinstance(v, dict):
                        ckey = str(v.get("api_key") or "").strip()
                        curl_raw = str(v.get("base_url") or "").strip()
                        if ckey and curl_raw:
                            try:
                                c_valid_url = _validate_provider_url(pid, curl_raw)
                            except ValueError:
                                continue
                            if c_valid_url:
                                clean_creds[pid] = {"api_key": ckey, "base_url": c_valid_url}
            # Seed current active provider's saved key bound to its validated active base_url if missing
            cur_pid = str(merged.get("ai_provider") or "").strip().lower()
            cur_key = str(merged.get("api_key") or "").strip()
            if cur_pid in PROVIDER_SPECS and cur_key and cur_pid not in clean_creds:
                try:
                    cur_valid_url = _validate_provider_url(cur_pid, str(merged.get("base_url") or ""))
                except ValueError:
                    cur_valid_url = ""
                if cur_valid_url:
                    clean_creds[cur_pid] = {"api_key": cur_key, "base_url": cur_valid_url}
            merged["provider_credentials"] = clean_creds
            return merged
    except Exception:
        pass
    return default_cfg


def _write_config_atomic_0600(data: Dict[str, Any]) -> None:
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    cfg_path = _config_path()
    tmp_path = cfg_path.with_name(f"_cad_agent_config.{uuid.uuid4().hex[:8]}.tmp")
    raw_bytes = json.dumps(data, indent=2).encode("utf-8")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        fh = os.fdopen(fd, "wb")
    except Exception:
        os.close(fd)
        raise
    with fh:
        fh.write(raw_bytes)
    tmp_path.replace(cfg_path)
    try:
        os.chmod(cfg_path, 0o600)
    except OSError:
        pass

_SCAN_PHOTO_FILENAMES = frozenset({SCAN_PHOTOS_PNG, "detail_photos_sheet.jpg", "detail_photos_sheet.png"})


def _safe_scan_id(raw: str) -> str:
    clean = "".join(ch for ch in str(raw or "").strip() if ch.isalnum() or ch in ("-", "_"))
    if not clean or clean != str(raw or "").strip():
        raise HTTPException(status_code=400, detail="Invalid scan_id")
    return clean


def _resolve_scan_mesh(scan_id: str, *, prefer_cleaned: bool = False) -> Tuple[Path, Path, Dict[str, Any]]:
    safe_sid = _safe_scan_id(scan_id)
    raw_sdir = SCANS_DIR / safe_sid
    if SCANS_DIR.is_symlink() or raw_sdir.is_symlink():
        raise HTTPException(status_code=400, detail="Refusing symlinked scan directory")
    try:
        sdir = ensure_within_dir(SCANS_DIR, raw_sdir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid scan_id") from exc
    meta_path = sdir / "session.json"
    if meta_path.is_symlink() or not meta_path.is_file():
        raise HTTPException(status_code=404, detail=f"Scan session '{safe_sid}' not found")
    session_data = json.loads(meta_path.read_text(encoding="utf-8"))

    out_dir = sdir / "output"
    if out_dir.is_symlink():
        raise HTTPException(status_code=400, detail="Refusing symlinked output directory")
    if prefer_cleaned:
        model = pick_part_model(out_dir, include_cad=False, include_cleaned=True)
        if model is None:
            model = pick_part_model(out_dir, include_cad=False, include_cleaned=False)
    else:
        model = pick_part_model(out_dir, include_cad=False, include_cleaned=False)
        if model is None:
            model = pick_part_model(out_dir, include_cad=False, include_cleaned=True)
    if model is not None:
        if model.path.is_symlink():
            raise HTTPException(status_code=400, detail="Refusing symlinked scan mesh")
        return sdir, ensure_within_dir(SCANS_DIR, model.path), session_data

    raw_recon_dir = sdir / "recon_raw"
    if raw_recon_dir.is_symlink():
        raise HTTPException(status_code=400, detail="Refusing symlinked recon_raw directory")
    for sub in (out_dir, raw_recon_dir, raw_recon_dir / "obj"):
        if sub.is_dir() and not sub.is_symlink():
            for ext in ("*.stl", "*.obj", "*.ply"):
                matches = sorted(p for p in sub.glob(ext) if not p.is_symlink())
                if matches:
                    return sdir, ensure_within_dir(SCANS_DIR, matches[0]), session_data

    raise HTTPException(
        status_code=404,
        detail=f"No 3D mesh (.stl/.obj/.ply) found in scan '{safe_sid}'. Reconstruct a 3D model first.",
    )


def _require_cad_agent_mutation_gate(request: Request) -> None:
    """Enforce strict JSON Content-Type (415) + loopback-or-API-token gate (403) on mutating CAD Agent POST routes."""
    ct = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ct != "application/json":
        raise HTTPException(
            status_code=415,
            detail="Content-Type must be application/json on CAD Agent mutating endpoints.",
        )

    api_token = get_api_token()
    if not api_token:
        # Take client IP strictly from request.client.host — NEVER trust X-Forwarded-For / X-Real-IP!
        client_host = (request.client.host if request.client else "") or ""
        if client_host not in ("127.0.0.1", "::1"):
            raise HTTPException(
                status_code=403,
                detail="CAD Agent mutating endpoints require ORBITSCAN_API_TOKEN or a local loopback connection (127.0.0.1 / ::1).",
            )


def has_active_job_for_scan(scan_id: str) -> bool:
    return any(
        job.get("scan_id") == scan_id and str(job.get("status") or "").lower() in ("running", "waiting_input")
        for job in _JOBS.values()
    )


def _persist_session_cad_context(sdir: Path, cad_context: Optional[Dict[str, Any]]) -> None:
    """Persist normalized `cad_context` onto `session.json["last_cad_context"]` atomically."""
    if cad_context is None:
        return
    try:
        meta_path = ensure_within_dir(SCANS_DIR, sdir / "session.json")
        if meta_path.is_file() and not meta_path.is_symlink():
            sdata = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(sdata, dict):
                sdata["last_cad_context"] = cad_context
                tmp_meta = meta_path.with_suffix(".tmp")
                if tmp_meta.is_symlink():
                    return
                tmp_meta.write_text(json.dumps(sdata, indent=2), encoding="utf-8")
                tmp_meta.replace(meta_path)
    except Exception:
        pass


class _JobCancelledError(RuntimeError):
    """Raised when a running CAD Agent job or revision is cancelled by the user."""


def _count_workspace_files(job_dir: Path) -> int:
    """Count non-hidden regular files across job_dir, job_dir/work, and job_dir/run."""
    total = 0
    try:
        for sub in (job_dir, job_dir / "work", job_dir / "run"):
            if sub.is_dir():
                total += sum(
                    1
                    for p in sub.iterdir()
                    if p.is_file() and not p.is_symlink() and not p.name.startswith(".")
                )
    except OSError:
        pass
    return total


def _stash_pre_revision_stl(job_dir: Path, revision_num: int) -> Optional[Path]:
    """Move any existing `rebuilt_cad_mm.stl` aside into `work/` before a revision starts so a no-op
    agent can NEVER falsely succeed by reusing the stale pre-revision STL."""
    preferred = job_dir / "rebuilt_cad_mm.stl"
    if not preferred.exists() or preferred.is_symlink() or not preferred.is_file():
        return None
    work_dir = ensure_within_dir(job_dir, job_dir / "work")
    work_dir.mkdir(parents=True, exist_ok=True)
    backup = ensure_within_dir(work_dir, work_dir / f"backup_before_rev{revision_num}_rebuilt_cad_mm.stl")
    shutil.move(str(preferred), str(backup))
    return backup


def _restore_stashed_stl(job_dir: Path, backup_path: Optional[Path]) -> None:
    """Restore stashed pre-revision STL if a revision failed or was cancelled without writing a new one."""
    if backup_path is None or not backup_path.is_file() or backup_path.is_symlink():
        return
    preferred = job_dir / "rebuilt_cad_mm.stl"
    if not preferred.exists():
        shutil.copy2(str(backup_path), str(preferred))


def _decode_png_base64(raw: str) -> bytes:
    """Decode a PNG sent as base64 or as a data URL. Raises HTTPException when it isn't one."""
    if raw.startswith("data:"):
        _, comma, raw = raw.partition(",")
        if not comma:
            raise HTTPException(status_code=400, detail="Malformed data URL for the annotated image.")
    if len(raw) > 4 * (MAX_MARKUP_PNG_BYTES // 3 + 1):
        raise HTTPException(status_code=413, detail="Annotated PNG exceeds 15 MB limit.")
    try:
        png = base64.b64decode(raw, validate=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 image data: {exc}") from exc
    if len(png) > MAX_MARKUP_PNG_BYTES:
        raise HTTPException(status_code=413, detail="Annotated PNG exceeds 15 MB limit.")
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(status_code=400, detail="Annotated image must be a valid PNG.")
    return png


def _error_text(exc: BaseException) -> str:
    """Network errors often have no message of their own; a failed job must still say what went wrong."""
    return str(exc) or f"Connection problem ({type(exc).__name__})"

_CAD_OUTPUT_NAMES = (
    "rebuilt_cad_mm.stl", "rebuilt_cad_mm.step", "rebuilt_cad_mm.sc",
    "model_solidcraft.json", "model.scad", "model_freecad.py", "model_build123d.py", "model_custom.txt",
)


def _copy_cad_outputs(src: Path, dst: Path) -> None:
    """Copy one attempt's CAD files into dst without destroying the source attempt directory."""
    dst.mkdir(parents=True, exist_ok=True)
    for name in _CAD_OUTPUT_NAMES:
        src_f = src / name
        if src_f.is_symlink():
            raise ValueError("CAD execution produced a symlinked output file; rejected for security.")
        if src_f.is_file():
            shutil.copy2(str(src_f), str(dst / name))


def _find_latest_numbered_file(job_dir: Path, prefix: str, suffix: str) -> Optional[Path]:
    """Return the highest-numbered regular non-symlink file matching `<prefix><n><suffix>` in `job_dir`."""
    best_num = -1
    best_path: Optional[Path] = None
    pat = re.compile(rf"^{re.escape(prefix)}(\d+){re.escape(suffix)}$")
    if not job_dir.is_dir():
        return None
    try:
        for p in job_dir.iterdir():
            if not p.is_file() or p.is_symlink():
                continue
            m = pat.match(p.name)
            if m:
                n = int(m.group(1))
                if n > best_num:
                    best_num = n
                    best_path = p
    except OSError:
        pass
    return best_path


def _read_latest_cad_script_for_resume(job_dir: Path, cad_adapter: str) -> Tuple[Optional[str], Optional[str], bool, int]:
    """Read the newest CAD script from `job_dir` or the newest non-unused subdirectory under `job_dir/attempts/`."""
    fname, body, trunc, total = _read_existing_cad_script(job_dir, cad_adapter)
    if body:
        return fname, body, trunc, total
    attempts_dir = job_dir / "attempts"
    if attempts_dir.is_dir() and not attempts_dir.is_symlink():
        try:
            subs = sorted(
                (p for p in attempts_dir.iterdir() if p.is_dir() and not p.is_symlink() and "unused" not in p.name),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for sub in subs:
                fname, body, trunc, total = _read_existing_cad_script(sub, cad_adapter)
                if body:
                    return f"attempts/{sub.name}/{fname}", body, trunc, total
        except OSError:
            pass
    return None, None, False, 0


def _summarize_workspace_checkpoint(
    job_dir: Path, cad_adapter: str, *, include_scan_photos: bool = True
) -> Dict[str, Any]:
    """Summarize safe non-symlink workspace files and key progress artifacts inside `job_dir`."""
    rel_files: list[str] = []
    scan_dirs: list[Path] = [job_dir, job_dir / "work", job_dir / "run"]
    attempts_dir = job_dir / "attempts"
    if attempts_dir.is_dir() and not attempts_dir.is_symlink():
        scan_dirs.append(attempts_dir)
        try:
            for sub in sorted(attempts_dir.iterdir()):
                if sub.is_dir() and not sub.is_symlink():
                    scan_dirs.append(sub)
        except OSError:
            pass
    seen: set[str] = set()
    for d in scan_dirs:
        if not d.is_dir() or d.is_symlink():
            continue
        try:
            for p in sorted(d.iterdir()):
                if not p.is_file() or p.is_symlink() or p.name.startswith(".") or p.name == "job_state.json":
                    continue
                if not include_scan_photos and p.name.lower() in _SCAN_PHOTO_FILENAMES:
                    continue
                rel = p.relative_to(job_dir).as_posix()
                if rel not in seen:
                    seen.add(rel)
                    rel_files.append(rel)
                    if len(rel_files) >= 60:
                        break
        except OSError:
            continue
        if len(rel_files) >= 60:
            break

    script_name, _, _, _ = _read_latest_cad_script_for_resume(job_dir, cad_adapter)
    latest_cr = _find_latest_numbered_file(job_dir, "change_request_", ".md")
    stl_p = job_dir / "rebuilt_cad_mm.stl"
    has_stl = stl_p.is_file() and not stl_p.is_symlink() and stl_p.stat().st_size > 0
    return {
        "files": rel_files,
        "has_spec_json": (job_dir / "spec.json").is_file() and not (job_dir / "spec.json").is_symlink(),
        "has_ledger": (job_dir / "run" / "ledger.jsonl").is_file() and not (job_dir / "run" / "ledger.jsonl").is_symlink(),
        "existing_script": script_name,
        "has_rebuilt_stl": has_stl,
        "has_comparison_png": (job_dir / "cad_vs_scan_views.png").is_file() and not (job_dir / "cad_vs_scan_views.png").is_symlink(),
        "latest_change_request": latest_cr.name if latest_cr is not None else None,
    }


def _move_cad_outputs(src: Path, dst: Path) -> None:
    """Move one attempt's CAD files together, so the STL, STEP and source always belong to the same attempt."""
    dst.mkdir(parents=True, exist_ok=True)
    for name in _CAD_OUTPUT_NAMES:
        if (src / name).is_symlink():
            raise ValueError("CAD execution produced a symlinked output file; rejected for security.")
        if (src / name).is_file():
            (src / name).replace(dst / name)


def _read_existing_cad_script(job_dir: Path, cad_adapter: str) -> Tuple[Optional[str], Optional[str], bool, int]:
    """Read the most recent parametric CAD script from job_dir (no symlinks, up to 120 KB).

    Returns (filename, script_text, was_truncated, total_chars) so callers never silently truncate
    a large CAD script without warning the user and model.
    """
    max_chars = 120_000
    preferred = {
        "solidcraft": ["model_solidcraft.json"],
        "openscad": ["model.scad"],
        "freecad": ["model_freecad.py"],
        "build123d": ["model_build123d.py"],
        "custom_cli": ["model_custom.py", "model.py"],
    }.get(cad_adapter, [])
    candidates: list[Path] = [job_dir / name for name in preferred]
    for pat in ("model*.json", "model*.scad", "model*.py"):
        candidates.extend(sorted(job_dir.glob(pat)))
    seen: set[Path] = set()
    for p in candidates:
        if p in seen or p.is_symlink() or not p.is_file():
            continue
        seen.add(p)
        try:
            txt = p.read_text(encoding="utf-8", errors="replace").strip()
            if txt:
                total = len(txt)
                truncated = total > max_chars
                return p.name, (txt[:max_chars] if truncated else txt), truncated, total
        except Exception:
            continue
    return None, None, False, 0
