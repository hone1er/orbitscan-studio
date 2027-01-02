# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unified Agent Interaction & Project Blackboard HTTP Routes for OrbitScan Studio.

Provides three session-scoped endpoints registered under `TIER_PAIRED_DEVICE`:
- `GET  /api/sessions/{session_id}/chat-events?after_seq=0&limit=300`
- `POST /api/sessions/{session_id}/chat/send`
- `POST /api/sessions/{session_id}/chat/gates/{gate_id}/act`

Strict routing invariant: explicit non-brief targets in `/chat/send` NEVER
silently fall back to project notes (`cad_brief`) when inactive or failing;
they always return an explicit 4xx error.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from backend.auth_matrix import MASTER_ONLY_DENIED_DETAIL, PAIRED_DEVICE_CAD_EXEC_DENIED_DETAIL
from backend.chat_stream import (
    EXCLUDED_CAD_REVISION_STATUSES,
    MAX_PROJECT_CHAT_EVENTS,
    VALID_TARGET_KINDS,
    append_project_chat_event,
    broadcast_project_activity_state,
    broadcast_project_chat_event,
    build_project_activity_state,
    find_project_gate,
    get_events_after,
    resolve_project_gate,
    scrub_text,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["project-chat"])

_CLIENT_MSG_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")

_CTX: Dict[str, Any] = {}


def configure_context(
    *,
    get_hub: Callable[[], Any],
    load_session: Callable[[str], Dict[str, Any]],
    save_session: Callable[[str, Dict[str, Any]], None],
    approve_checkpoint: Optional[Callable[[str, str, Optional[Dict[str, Any]]], Awaitable[Dict[str, Any]]]] = None,
    reset_checkpoint: Optional[Callable[[str, str], Awaitable[Dict[str, Any]]]] = None,
    device_allows_cad_exec: Optional[Callable[[Optional[str]], bool]] = None,
) -> None:
    """Bind server runtime callbacks so `chat_routes` avoids circular imports with `server.py`."""
    _CTX.update(
        {
            "get_hub": get_hub,
            "load_session": load_session,
            "save_session": save_session,
            "approve_checkpoint": approve_checkpoint,
            "reset_checkpoint": reset_checkpoint,
            "device_allows_cad_exec": device_allows_cad_exec,
        }
    )


bind = configure_context


def _require_ctx(key: str) -> Any:
    val = _CTX.get(key)
    if val is None:
        raise RuntimeError(f"chat_routes not configured: missing '{key}'")
    return val


def _require_master_if_paired(request: Optional[Request]) -> None:
    if request is None:
        return
    if getattr(request.state, "is_master", True) is False:
        raise HTTPException(status_code=403, detail=MASTER_ONLY_DENIED_DETAIL)


def _require_cad_exec_if_paired(request: Optional[Request]) -> None:
    if request is None:
        return
    if getattr(request.state, "is_master", True) is False:
        checker = _CTX.get("device_allows_cad_exec")
        dev_id = getattr(request.state, "auth_device_id", None)
        if not callable(checker) or not checker(dev_id):
            raise HTTPException(status_code=403, detail=PAIRED_DEVICE_CAD_EXEC_DENIED_DETAIL)


def _require_json_content_type(request: Request) -> None:
    """Enforce strict application/json Content-Type (415) before FastAPI parses the JSON body."""
    ct = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if ct != "application/json":
        raise HTTPException(
            status_code=415,
            detail="Content-Type must be application/json on project chat mutating endpoints.",
        )


def _require_cad_or_mesh_mutation_gate(request: Request) -> None:
    """Enforce strict JSON Content-Type (415) + loopback-or-API-token gate (403)."""
    from backend.cad_agent.store import _require_cad_agent_mutation_gate

    _require_cad_agent_mutation_gate(request)


async def broadcast_session_activity(session_id: str) -> None:
    """Recompute and broadcast `project_activity_state` for a session."""
    load_session = _require_ctx("load_session")
    session_data = load_session(session_id)
    activity, _ = await _gather_live_activity(session_id, session_data)
    await broadcast_project_activity_state(session_id, activity)


def _latest_cad_job_for_session(session_id: str) -> Optional[Dict[str, Any]]:
    try:
        from backend.cad_agent import store as cad_store

        cad_store._load_persisted_jobs()
        candidates = [
            j
            for j in list(cad_store._JOBS.values())
            if isinstance(j, dict) and str(j.get("scan_id") or "") == str(session_id)
        ]
        if not candidates:
            return None

        def _rank(job: Dict[str, Any]) -> Tuple[int, float, str]:
            st = str(job.get("status") or "").strip().lower()
            prio = 3 if st == "waiting_input" else (2 if st in ("running", "queued") else (1 if st == "paused" else 0))
            act_ts = float(job.get("last_activity_epoch") or job.get("started_epoch") or 0.0)
            created = str(job.get("created_at") or job.get("updated_at") or "")
            return (prio, act_ts, created)

        candidates.sort(key=_rank, reverse=True)
        return candidates[0]
    except Exception:
        return None


def _get_cad_job_for_session(session_id: str, job_id: Optional[str]) -> Optional[Dict[str, Any]]:
    from backend.cad_agent import store as cad_store

    if job_id:
        job = cad_store._get_or_load_job(str(job_id))
        if job is None:
            return None
        if str(job.get("scan_id") or "") != str(session_id):
            raise HTTPException(
                status_code=404,
                detail=f"CAD job '{job_id}' does not belong to session '{session_id}'.",
            )
        return job
    return _latest_cad_job_for_session(session_id)


async def _gather_live_activity(
    session_id: str,
    session_data: Dict[str, Any],
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    hub = _require_ctx("get_hub")()
    cad_job = _latest_cad_job_for_session(session_id)

    av_activity: Optional[Dict[str, Any]] = None
    try:
        from backend import active_vision_routes

        av_activity = active_vision_routes.get_active_vision_activity()
    except Exception:
        pass

    pipeline_runs: List[Dict[str, Any]] = []
    try:
        from backend import pipelines

        pipeline_runs = await pipelines.list_runs(limit=20, session_id=session_id)
    except Exception:
        pass

    extension_jobs: List[Dict[str, Any]] = []
    try:
        from backend import extensions

        getter = getattr(extensions, "get_session_extension_jobs", None)
        if callable(getter):
            extension_jobs = getter(session_id)
    except Exception:
        pass

    mesh_edit_state: Optional[Dict[str, Any]] = None
    try:
        from backend import mesh_edit_sessions

        getter_me = getattr(mesh_edit_sessions, "peek_session_state", None)
        if callable(getter_me):
            mesh_edit_state = await asyncio.to_thread(getter_me, session_id)
    except Exception:
        pass

    lease_mgr = getattr(hub, "hardware_lease", None)
    lease = lease_mgr.current_lease_dict() if lease_mgr is not None else None

    activity = build_project_activity_state(
        session_data,
        cad_job=cad_job,
        active_vision=av_activity,
        pipeline_runs=pipeline_runs,
        extension_jobs=extension_jobs,
        hardware_lease=lease,
        mesh_edit_state=mesh_edit_state,
    )
    return activity, lease


def _parse_pins(raw_pins: Any) -> List[Dict[str, Any]]:
    if raw_pins is None:
        return []
    if not isinstance(raw_pins, list):
        raise HTTPException(status_code=400, detail="pins must be a list")
    out: List[Dict[str, Any]] = []
    for p in raw_pins[:20]:
        if isinstance(p, dict):
            out.append(
                {
                    "seq": p.get("seq"),
                    "face_label": str(p.get("face_label") or p.get("faceLabel") or "")[:40],
                    "stl_point_mm": p.get("stl_point_mm") or p.get("stlPoint"),
                    "note": str(p.get("note") or "")[:240],
                }
            )
    return out


def _resolve_client_message_id(raw_cid: Any, prefix: str = "usr") -> str:
    cid = str(raw_cid or "").strip()
    if cid and _CLIENT_MSG_ID_RE.fullmatch(cid):
        return cid
    return f"{prefix}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"


@router.get("/api/sessions/{session_id}/chat-events")
async def get_project_chat_events(
    session_id: str,
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=MAX_PROJECT_CHAT_EVENTS, ge=1, le=MAX_PROJECT_CHAT_EVENTS),
) -> Dict[str, Any]:
    """Return canonical Project Blackboard events after `after_seq`, pending gates, active targets, and lease."""
    load_session = _require_ctx("load_session")
    session_data = load_session(session_id)
    events, latest_seq = get_events_after(session_data, after_seq=after_seq, limit=limit)
    activity, lease = await _gather_live_activity(session_id, session_data)
    return {
        "ok": True,
        "session_id": session_id,
        "events": events,
        "latest_seq": latest_seq,
        "pending_gates": activity["pending_gates"],
        "active_targets": activity["active_targets"],
        "active_busy_sources": activity["active_busy_sources"],
        "hardware_lease": lease,
    }


@router.post("/api/sessions/{session_id}/chat/send", dependencies=[Depends(_require_json_content_type)])
async def send_project_chat_message(
    session_id: str,
    request: Request,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Route a user message to an explicit active target. NEVER silently falls back to `cad_brief`."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object.")

    raw_target = payload.get("target")
    if not isinstance(raw_target, dict):
        raise HTTPException(status_code=400, detail="target must be an object with 'kind'.")
    target_kind = str(raw_target.get("kind") or "").strip()
    if target_kind not in VALID_TARGET_KINDS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid target.kind '{target_kind}'; allowed: {', '.join(sorted(VALID_TARGET_KINDS))}",
        )
    raw_tid = raw_target.get("id")
    if raw_tid is not None and not isinstance(raw_tid, str):
        raise HTTPException(status_code=400, detail="target.id must be a string or null.")
    target_id = raw_tid.strip() if isinstance(raw_tid, str) and raw_tid.strip() else None

    raw_text = payload.get("text")
    if raw_text is None:
        raw_text = ""
    if not isinstance(raw_text, str):
        raise HTTPException(status_code=400, detail="text must be a string.")
    clean_text = raw_text.replace("\x00", "").strip()
    if len(clean_text) > 3000:
        raise HTTPException(status_code=400, detail="text must be at most 3000 characters.")

    pins = _parse_pins(payload.get("pins"))
    if not clean_text and not pins:
        raise HTTPException(status_code=400, detail="text (or pins) cannot be empty.")

    client_msg_id = _resolve_client_message_id(payload.get("client_message_id"), prefix="usr")

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")
    # Ensure session exists (raises 404 if missing)
    load_session(session_id)

    delivery_mode: str = ""
    delivery_tag: str = ""
    target_result: Optional[Dict[str, Any]] = None
    event_source: str = "user"
    event_run_id: Optional[str] = target_id

    # --- Explicit Target Routing (NEVER falls back to cad_brief on failure) ---
    if target_kind in ("prescan_live_steer", "prescan_queue_steer", "prescan_steer"):
        from backend import prescan_setup_routes

        res = await prescan_setup_routes.reply_to_prescan_setup(
            session_id,
            {"message": clean_text, "client_message_id": client_msg_id},
        )
        delivery_mode = str(res.get("delivery_mode") or "queued_next_round")
        delivery_tag = str(res.get("delivery_tag") or "Sent to Pre-Scan Agent")
        target_result = res
        event_source = "prescan"
        ps_out = res.get("prescan_setup") if isinstance(res.get("prescan_setup"), dict) else {}
        event_run_id = str(ps_out.get("run_id") or target_id or "") or None

    elif target_kind in ("cad_reply", "cad_live_steer", "cad_queue_steer"):
        _require_cad_or_mesh_mutation_gate(request)
        _require_cad_exec_if_paired(request)
        from backend.cad_agent import routes as cad_routes

        job = _get_cad_job_for_session(session_id, target_id)
        if job is None:
            raise HTTPException(status_code=404, detail="No active CAD Agent job found for this session.")
        st_low = str(job.get("status") or "").strip().lower()
        thread_id = str(job.get("thread_id") or "").strip()
        if target_kind == "cad_reply" and st_low != "waiting_input" and not thread_id:
            raise HTTPException(
                status_code=409,
                detail=f"CAD job '{job.get('id')}' is not waiting for a reply (status='{st_low}').",
            )
        if target_kind == "cad_live_steer" and not thread_id:
            raise HTTPException(
                status_code=409,
                detail=f"CAD job '{job.get('id')}' does not have an active live thread to steer.",
            )
        if target_kind == "cad_queue_steer" and st_low not in ("running", "queued", "waiting_input"):
            raise HTTPException(
                status_code=409,
                detail=f"CAD job '{job.get('id')}' is not currently running or queued (status='{st_low}').",
            )
        res = await cad_routes.api_cad_agent_job_reply(
            str(job["id"]),
            {
                "message": clean_text,
                "pins": pins,
                "client_message_id": client_msg_id,
            },
        )
        delivery_mode = str(res.get("delivery_mode") or "queued_between_steps")
        delivery_tag = str(res.get("delivery_tag") or "Sent to CAD Agent")
        target_result = res
        event_source = "cad"
        event_run_id = str(job["id"])

        # If this answered a pending cad_question gate for this job, resolve it cleanly
        async with hub.session_lock(session_id):
            s_cur = load_session(session_id)
            changed_gate = False
            for g_ev in list(s_cur.get("project_chat_events") or []):
                if (
                    isinstance(g_ev, dict)
                    and g_ev.get("type") == "gate"
                    and isinstance(g_ev.get("gate"), dict)
                    and g_ev["gate"].get("gate_kind") == "cad_question"
                    and g_ev["gate"].get("status") == "pending"
                    and (g_ev["gate"].get("meta") or {}).get("job_id") == str(job["id"])
                ):
                    resolve_project_gate(
                        s_cur,
                        str(g_ev["gate"]["gate_id"]),
                        action_id="reply",
                        resolved_label="Replied",
                    )
                    changed_gate = True
            if changed_gate:
                save_session(session_id, s_cur)

    elif target_kind == "cad_revision":
        _require_cad_or_mesh_mutation_gate(request)
        _require_cad_exec_if_paired(request)
        from backend.cad_agent import routes as cad_routes

        job = _get_cad_job_for_session(session_id, target_id)
        if job is None:
            raise HTTPException(status_code=404, detail="No CAD Agent job found for this session.")
        st_low = str(job.get("status") or "").strip().lower()
        if st_low in EXCLUDED_CAD_REVISION_STATUSES or bool(job.get("waiting_for_agent")):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot start a CAD revision while job '{job.get('id')}' is in state '{st_low}'. "
                    "Resume, reply to, or cancel the current job first."
                ),
            )
        req_payload: Dict[str, Any] = {"instructions": clean_text}
        if pins:
            req_payload["callouts"] = [
                {
                    "label": p.get("face_label") or f"Pin {idx + 1}",
                    "note": p.get("note") or "",
                    "stl_point_mm": p.get("stl_point_mm"),
                }
                for idx, p in enumerate(pins)
            ]
        res = await cad_routes.api_cad_agent_request_changes(str(job["id"]), req_payload)
        delivery_mode = "cad_revision"
        delivery_tag = "Revision requested"
        target_result = res
        event_source = "cad"
        event_run_id = str(job["id"])

    elif target_kind == "mesh_edit":
        _require_cad_or_mesh_mutation_gate(request)
        from backend import mesh_edit_sessions

        me_state = await mesh_edit_sessions.get_mesh_edit(session_id)
        preview_payload: Dict[str, Any] = {
            "base_version": me_state["version"],
            "instructions": clean_text,
        }
        pending = me_state.get("pending") if isinstance(me_state.get("pending"), dict) else None
        if pending and pending.get("status") == "question":
            reply_id = target_id or pending.get("edit_id")
            if reply_id:
                preview_payload["reply_to"] = reply_id
        res = await mesh_edit_sessions.preview_mesh_edit(session_id, preview_payload)
        delivery_mode = "mesh_edit_preview"
        delivery_tag = "Mesh edit preview started"
        target_result = res
        event_source = "mesh_edit"
        new_pending = res.get("pending") if isinstance(res.get("pending"), dict) else {}
        event_run_id = str(new_pending.get("edit_id") or target_id or "") or None

    elif target_kind == "pipeline_gate":
        from backend import pipelines

        run_id = target_id
        if not run_id:
            runs = await pipelines.list_runs(limit=20, session_id=session_id)
            waiting = next((r for r in runs if str(r.get("status") or "").lower() == "waiting_input"), None)
            if waiting is None:
                raise HTTPException(status_code=409, detail="No paused pipeline run waiting for input in this session.")
            run_id = str(waiting["id"])
        else:
            run_obj = await pipelines.get_run(run_id)
            if run_obj is None:
                raise HTTPException(status_code=404, detail=f"Pipeline run '{run_id}' not found.")
            if run_obj.get("session_id") and str(run_obj.get("session_id")) != str(session_id):
                raise HTTPException(status_code=404, detail=f"Pipeline run '{run_id}' does not belong to this session.")
        res = await pipelines.resume_pipeline_run(run_id, reply_message=clean_text, wait=False)
        delivery_mode = "pipeline_resume"
        delivery_tag = "Reply sent · Pipeline resuming"
        target_result = res
        event_source = "pipeline"
        event_run_id = run_id

    elif target_kind == "extension_reply":
        from backend import extensions

        ext_id: Optional[str] = None
        ext_job_id: Optional[str] = None
        if target_id and ":" in target_id:
            ext_id, ext_job_id = target_id.split(":", 1)
            ext_id = ext_id.strip() or None
            ext_job_id = ext_job_id.strip() or None
        else:
            getter = getattr(extensions, "get_session_extension_jobs", None)
            tracked = getter(session_id) if callable(getter) else []
            matched = None
            if target_id:
                matched = next(
                    (j for j in tracked if str(j.get("job_id") or j.get("id") or "") == target_id),
                    None,
                )
            else:
                matched = next(
                    (
                        j
                        for j in tracked
                        if str(j.get("status") or "").lower() in ("waiting_input", "awaiting_input", "needs_input")
                    ),
                    None,
                )
            if matched is not None:
                ext_id = str(matched.get("extension_id") or "").strip() or None
                ext_job_id = str(matched.get("job_id") or matched.get("id") or "").strip() or None
        if not ext_id or not ext_job_id:
            raise HTTPException(
                status_code=404,
                detail="No active extension job found to reply to (provide target.id as 'extension_id:job_id').",
            )
        res = await extensions.reply_extension_job(ext_id, ext_job_id, message=clean_text)
        delivery_mode = "extension_reply"
        delivery_tag = f"Sent to {ext_id}"
        target_result = res
        event_source = "extension"
        event_run_id = ext_job_id

    else:
        # target_kind in ("cad_brief", "extensions_note")
        is_ext_note = target_kind == "extensions_note"
        delivery_mode = "extensions_note" if is_ext_note else "cad_brief"
        delivery_tag = "Saved to project notes" if is_ext_note else "Saved to CAD brief"
        event_source = "user"
        event_run_id = None
        async with hub.session_lock(session_id):
            sdata = load_session(session_id)
            ap = dict(sdata.get("auto_pipeline") or {})
            existing_notes = str(ap.get("notes") or "").strip()
            combined = f"{existing_notes}\n{clean_text}" if existing_notes else clean_text
            ap["notes"] = combined[:4000]
            sdata["auto_pipeline"] = ap
            user_ev = append_project_chat_event(
                sdata,
                {
                    "id": client_msg_id,
                    "source": "user",
                    "type": "user",
                    "sender": "You",
                    "text": clean_text,
                    "pins": pins,
                    "delivery_tag": delivery_tag,
                },
            )
            latest_seq = int(sdata.get("project_chat_seq") or 0)
            save_session(session_id, sdata)
        target_result = {"notes": ap["notes"]}
        await broadcast_project_chat_event(session_id, user_ev, latest_seq)
        try:
            await hub.broadcast(session_id, {"type": "session_updated", "session": sdata})
        except Exception:
            pass
        activity, _ = await _gather_live_activity(session_id, sdata)
        await broadcast_project_activity_state(session_id, activity)
        return {
            "ok": True,
            "delivery_tag": delivery_tag,
            "delivery_mode": delivery_mode,
            "event": user_ev,
            "target_result": target_result,
            "latest_seq": latest_seq,
        }

    # Persist/ensure canonical user event on project blackboard for non-brief targets
    async with hub.session_lock(session_id):
        sdata = load_session(session_id)
        user_ev = append_project_chat_event(
            sdata,
            {
                "id": client_msg_id,
                "source": event_source,
                "run_id": event_run_id,
                "type": "user",
                "sender": "You",
                "text": clean_text,
                "pins": pins,
                "delivery_tag": delivery_tag,
            },
        )
        latest_seq = int(sdata.get("project_chat_seq") or 0)
        save_session(session_id, sdata)

    await broadcast_project_chat_event(session_id, user_ev, latest_seq)
    activity, _ = await _gather_live_activity(session_id, sdata)
    await broadcast_project_activity_state(session_id, activity)

    return {
        "ok": True,
        "delivery_tag": delivery_tag,
        "delivery_mode": delivery_mode,
        "event": user_ev,
        "target_result": target_result,
        "latest_seq": latest_seq,
    }


def _find_action_label(gate: Dict[str, Any], action_id: str) -> str:
    for item in gate.get("actions") or ():
        if isinstance(item, dict) and str(item.get("id") or "") == action_id:
            return str(item.get("label") or action_id)
    return action_id


@router.post("/api/sessions/{session_id}/chat/gates/{gate_id}/act", dependencies=[Depends(_require_json_content_type)])
async def act_on_project_gate(
    session_id: str,
    gate_id: str,
    request: Request,
    payload: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Idempotently dispatch an inline action on a pending gate card and resolve it."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Request body must be a JSON object.")
    raw_action = payload.get("action_id")
    if not isinstance(raw_action, str) or not raw_action.strip():
        raise HTTPException(status_code=400, detail="action_id must be a non-empty string.")
    action_id = raw_action.strip()[:80]
    raw_note = payload.get("note", "")
    if raw_note is not None and not isinstance(raw_note, str):
        raise HTTPException(status_code=400, detail="note must be a string.")
    clean_note = scrub_text(raw_note or "", max_len=1000).strip()

    hub = _require_ctx("get_hub")()
    load_session = _require_ctx("load_session")
    save_session = _require_ctx("save_session")

    session_data = load_session(session_id)
    gate_ev = find_project_gate(session_data, gate_id)
    if gate_ev is None or not isinstance(gate_ev.get("gate"), dict):
        raise HTTPException(status_code=404, detail=f"Gate '{gate_id}' not found in session '{session_id}'.")

    gate = gate_ev["gate"]
    cur_status = str(gate.get("status") or "").strip().lower()
    latest_seq = int(session_data.get("project_chat_seq") or 0)
    if cur_status == "resolved":
        return {
            "ok": True,
            "already_resolved": True,
            "gate_id": gate_id,
            "action_id": str(gate.get("resolved_action") or action_id),
            "event": gate_ev,
            "result": None,
            "latest_seq": latest_seq,
        }
    if cur_status == "expired":
        raise HTTPException(status_code=409, detail=f"Gate '{gate_id}' has expired and can no longer be acted on.")

    actions_list = gate.get("actions") if isinstance(gate.get("actions"), list) else []
    valid_action_ids = {str(a.get("id") or "") for a in actions_list if isinstance(a, dict) and a.get("id")}
    if valid_action_ids and action_id not in valid_action_ids:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid action_id '{action_id}' for gate '{gate_id}'; allowed: {', '.join(sorted(valid_action_ids))}",
        )

    gate_kind = str(gate.get("gate_kind") or "").strip().lower()
    meta = gate.get("meta") if isinstance(gate.get("meta"), dict) else {}
    action_label = _find_action_label(gate, action_id)
    dispatch_result: Optional[Dict[str, Any]] = None

    if gate_kind == "prescan_calibration":
        from backend import prescan_setup_routes

        if action_id in ("part_removed", "prescan_part_removed"):
            dispatch_result = await prescan_setup_routes.acknowledge_prescan_calibration(
                session_id, {"action": "part_removed", "user_note": clean_note}
            )
        elif action_id in ("override_skip", "prescan_override_skip"):
            dispatch_result = await prescan_setup_routes.acknowledge_prescan_calibration(
                session_id, {"action": "override_skip", "user_note": clean_note}
            )
        elif action_id in ("part_replaced", "prescan_part_replaced"):
            dispatch_result = await prescan_setup_routes.acknowledge_prescan_calibration(
                session_id, {"action": "part_replaced", "user_note": clean_note}
            )
        elif action_id in ("cancel", "prescan_cancel"):
            dispatch_result = await prescan_setup_routes.cancel_prescan_setup(session_id)
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported prescan_calibration action '{action_id}'.")

    elif gate_kind == "part_flip":
        _require_master_if_paired(request)
        from backend import active_vision_routes

        if action_id in ("flipped", "part_flipped"):
            dispatch_result = await active_vision_routes.acknowledge_active_vision_part_flip(
                session_id, {"status": "flipped", "user_note": clean_note}
            )
        elif action_id in ("dismissed", "dismiss", "part_flip_dismiss"):
            dispatch_result = await active_vision_routes.acknowledge_active_vision_part_flip(
                session_id, {"status": "dismissed", "user_note": clean_note}
            )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported part_flip action '{action_id}'.")

    elif gate_kind == "workflow_checkpoint":
        checkpoint_id = str(meta.get("checkpoint") or meta.get("gate") or gate_ev.get("stage") or "").strip()
        if not checkpoint_id:
            raise HTTPException(status_code=400, detail="workflow_checkpoint gate missing checkpoint id metadata.")
        if action_id in ("approve", "checkpoint_approve"):
            approve_fn = _require_ctx("approve_checkpoint")
            dispatch_result = await approve_fn(session_id, checkpoint_id, {"note": clean_note, "resume": True})
        elif action_id in ("reset", "checkpoint_reset", "reject"):
            reset_fn = _require_ctx("reset_checkpoint")
            dispatch_result = await reset_fn(session_id, checkpoint_id)
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported workflow_checkpoint action '{action_id}'.")

    elif gate_kind == "mesh_edit_preview":
        _require_cad_or_mesh_mutation_gate(request)
        from backend import mesh_edit_sessions

        edit_id = str(meta.get("edit_id") or gate_ev.get("run_id") or "").strip()
        if action_id in ("accept", "mesh_edit_accept"):
            dispatch_result = await mesh_edit_sessions.accept_mesh_edit(session_id, {"edit_id": edit_id})
        elif action_id in ("discard", "mesh_edit_discard"):
            dispatch_result = await mesh_edit_sessions.discard_mesh_edit(session_id, {"edit_id": edit_id})
        elif action_id in ("undo", "mesh_edit_undo"):
            dispatch_result = await mesh_edit_sessions.undo_mesh_edit(session_id)
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported mesh_edit_preview action '{action_id}'.")

    elif gate_kind == "pipeline_gate":
        from backend import pipelines

        run_id = str(meta.get("run_id") or gate_ev.get("run_id") or "").strip()
        if not run_id:
            raise HTTPException(status_code=400, detail="pipeline_gate missing run_id metadata.")
        if action_id in ("approve", "pipeline_approve"):
            dispatch_result = await pipelines.resume_pipeline_run(
                run_id, reply_message=clean_note or None, decision="approve", wait=False
            )
        elif action_id in ("reject", "pipeline_reject"):
            dispatch_result = await pipelines.resume_pipeline_run(
                run_id, reply_message=clean_note or None, decision="reject", wait=False
            )
        elif action_id in ("reply", "continue", "resume"):
            dispatch_result = await pipelines.resume_pipeline_run(
                run_id, reply_message=clean_note or "continue", wait=False
            )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported pipeline_gate action '{action_id}'.")

    elif gate_kind == "extension_gate":
        from backend import extensions

        ext_id = str(meta.get("extension_id") or "").strip()
        ext_job_id = str(meta.get("job_id") or gate_ev.get("run_id") or "").strip()
        if not ext_id or not ext_job_id:
            raise HTTPException(status_code=400, detail="extension_gate missing extension_id or job_id metadata.")
        if action_id in ("approve", "extension_approve"):
            dispatch_result = await extensions.reply_extension_job(
                ext_id, ext_job_id, message=clean_note, decision="approve"
            )
        elif action_id in ("reject", "extension_reject"):
            dispatch_result = await extensions.reply_extension_job(
                ext_id, ext_job_id, message=clean_note, decision="reject"
            )
        elif action_id in ("reply", "continue"):
            dispatch_result = await extensions.reply_extension_job(
                ext_id, ext_job_id, message=clean_note or "continue"
            )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported extension_gate action '{action_id}'.")

    elif gate_kind == "cad_question":
        _require_cad_or_mesh_mutation_gate(request)
        _require_cad_exec_if_paired(request)
        from backend.cad_agent import routes as cad_routes

        job_id = str(meta.get("job_id") or gate_ev.get("run_id") or "").strip()
        if not job_id:
            raise HTTPException(status_code=400, detail="cad_question gate missing job_id metadata.")
        if action_id in ("cancel", "cad_cancel"):
            dispatch_result = await cad_routes.api_cad_agent_job_cancel(job_id)
        else:
            reply_txt = clean_note or action_label
            dispatch_result = await cad_routes.api_cad_agent_job_reply(job_id, {"message": reply_txt})

    elif gate_kind == "cad_exec_consent":
        _require_cad_or_mesh_mutation_gate(request)
        _require_master_if_paired(request)
        from backend.cad_agent import routes as cad_routes

        if action_id in ("enable", "approve", "enable_exec", "cad_exec_enable"):
            dispatch_result = await cad_routes.api_cad_agent_execution_consent(
                {"enabled": True, "acknowledged_risk": True}
            )
        elif action_id in ("dismiss", "cancel", "decline"):
            dispatch_result = {"ok": True, "enabled": False}
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported cad_exec_consent action '{action_id}'.")

    elif gate_kind == "cad_usage_limit":
        _require_cad_or_mesh_mutation_gate(request)
        _require_cad_exec_if_paired(request)
        from backend.cad_agent import routes as cad_routes

        job_id = str(meta.get("job_id") or gate_ev.get("run_id") or "").strip()
        if not job_id:
            raise HTTPException(status_code=400, detail="cad_usage_limit gate missing job_id metadata.")
        if action_id in ("resume", "cad_resume", "retry"):
            resume_body: Dict[str, Any] = {}
            if clean_note:
                resume_body["notes"] = clean_note
            dispatch_result = await cad_routes.api_cad_agent_job_resume(job_id, resume_body)
        elif action_id in ("cancel", "cad_cancel", "dismiss"):
            try:
                dispatch_result = await cad_routes.api_cad_agent_job_cancel(job_id)
            except HTTPException as exc:
                if exc.status_code == 400 and action_id == "dismiss":
                    dispatch_result = {"ok": True, "dismissed": True}
                else:
                    raise
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported cad_usage_limit action '{action_id}'.")

    else:
        raise HTTPException(status_code=400, detail=f"Unsupported gate_kind '{gate_kind}'.")

    # Resolve the gate idempotently on session.json and broadcast updated event + activity state
    async with hub.session_lock(session_id):
        fresh = load_session(session_id)
        resolved_ev, already_resolved = resolve_project_gate(
            fresh,
            gate_id,
            action_id=action_id,
            resolved_label=action_label,
        )
        latest_seq = int(fresh.get("project_chat_seq") or 0)
        if resolved_ev is not None and not already_resolved:
            save_session(session_id, fresh)

    final_ev = resolved_ev or gate_ev
    if resolved_ev is not None and not already_resolved:
        await broadcast_project_chat_event(session_id, resolved_ev, latest_seq)
    activity, _ = await _gather_live_activity(session_id, fresh)
    await broadcast_project_activity_state(session_id, activity)

    return {
        "ok": True,
        "already_resolved": bool(already_resolved),
        "gate_id": gate_id,
        "action_id": action_id,
        "event": final_ev,
        "result": dispatch_result,
        "latest_seq": latest_seq,
    }
