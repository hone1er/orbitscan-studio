# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unified Project Blackboard / Canonical Chat Event Stream for OrbitScan Studio.

Persists a monotonic, bounded, secret-free & home-path-redacted stream of
`ProjectChatEvent` entries directly on `session.json` (`project_chat_events` +
`project_chat_seq`), computes live `active_busy_sources`, `active_targets`, and
`pending_gates`, and broadcasts real-time WebSocket frames (`project_chat_event`
and `project_activity_state`) without circular imports to `backend.server`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import urllib.parse
import uuid

logger = logging.getLogger(__name__)

MAX_PROJECT_CHAT_EVENTS = 300

VALID_SOURCES = frozenset(
    {
        "prescan",
        "active_vision",
        "recon",
        "mesh_edit",
        "cad",
        "review",
        "extension",
        "pipeline",
        "checkpoint",
        "user",
        "system",
    }
)

VALID_EVENT_TYPES = frozenset(
    {
        "milestone",
        "run_brief",
        "user",
        "assistant",
        "mcp_call",
        "tool_call",
        "gate",
    }
)

VALID_GATE_KINDS = frozenset(
    {
        "prescan_calibration",
        "part_flip",
        "workflow_checkpoint",
        "mesh_edit_preview",
        "cad_question",
        "cad_exec_consent",
        "cad_usage_limit",
        "extension_gate",
        "pipeline_gate",
    }
)

VALID_GATE_STATUSES = frozenset({"pending", "resolving", "resolved", "expired"})

VALID_TARGET_KINDS = frozenset(
    {
        "cad_reply",
        "pipeline_gate",
        "extension_reply",
        "prescan_live_steer",
        "prescan_queue_steer",
        "prescan_steer",
        "cad_live_steer",
        "cad_queue_steer",
        "mesh_edit",
        "cad_revision",
        "cad_brief",
        "extensions_note",
    }
)

EXCLUDED_CAD_REVISION_STATUSES = frozenset(
    {
        "running",
        "queued",
        "waiting_input",
        "paused",
        "handoff_ready",
        "waiting_for_agent",
    }
)

ALLOWED_PREVIEW_ROOTS = frozenset(
    {
        "cad_job",
        "frames",
        "thumbs",
        "output",
        "reference_photos",
        "prescan_probes",
    }
)

ALLOWED_PREVIEW_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})

_HOME_PATH_RE = re.compile(r"(?:/(?:Users|home)/[^/\s\"']+/|[A-Za-z]:\\Users\\[^\\\s\"']+\\)")
_BEARER_SECRET_RE = re.compile(r"(?i)\b(bearer|token)\s+[A-Za-z0-9._\-]{12,}")
_INLINE_KEY_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z\-_]{20,}|ghp_[A-Za-z0-9]{20,})\b")

_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

# Secret-like key tokens stripped recursively from detail dicts (while preserving benign token-count keys).
_BENIGN_TOKEN_KEYS = frozenset(
    {
        "token_count",
        "tokens",
        "input_tokens",
        "output_tokens",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "max_tokens",
        "cached_tokens",
    }
)
_SECRET_KEY_SUBSTRINGS = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "access_key",
    "bearer",
    "x-api-key",
    "x_api_key",
    "x-orbitscan-token",
    "x_orbitscan_token",
    "auth_token",
    "access_token",
    "refresh_token",
    "session_token",
    "csrf_token",
)
_EXACT_SECRET_KEYS = frozenset({"token", "key", "auth", "api-key", "passphrase"})

# Runtime broadcaster & optional session I/O bindings (set by server.py at startup)
_BROADCASTER: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None
_SESSION_IO: Dict[str, Any] = {}


def bind_broadcaster(
    broadcaster: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]],
) -> None:
    """Bind the async WebSocket broadcast callback `(session_id, payload) -> None`."""
    global _BROADCASTER
    _BROADCASTER = broadcaster


def bind_session_io(
    *,
    load_session: Callable[[str], Dict[str, Any]],
    save_session: Callable[[str, Dict[str, Any]], None],
    session_lock: Optional[Callable[[str], Any]] = None,
) -> None:
    """Bind session load/save/lock helpers so decoupled modules can persist blackboard events."""
    _SESSION_IO["load_session"] = load_session
    _SESSION_IO["save_session"] = save_session
    if session_lock is not None:
        _SESSION_IO["session_lock"] = session_lock


def get_session_io() -> Dict[str, Any]:
    return dict(_SESSION_IO)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def scrub_text(val: Any, *, max_len: Optional[int] = None) -> str:
    """Redact home paths and inline secret tokens from a string."""
    txt = str(val if val is not None else "")
    txt = txt.replace("\x00", "")
    txt = _HOME_PATH_RE.sub("~/", txt)
    txt = _BEARER_SECRET_RE.sub(lambda m: f"{m.group(1)} [REDACTED]", txt)
    txt = _INLINE_KEY_RE.sub("[REDACTED]", txt)
    if max_len is not None and len(txt) > max_len:
        txt = txt[:max_len]
    return txt


def _is_secret_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    if not low or low in _BENIGN_TOKEN_KEYS:
        return False
    if low in _EXACT_SECRET_KEYS:
        return True
    return any(sub in low for sub in _SECRET_KEY_SUBSTRINGS)


def sanitize_detail(val: Any, *, max_chars: int = 1200, depth: int = 0) -> Any:
    """Recursively strip secret-like keys and scrub home paths from structured details."""
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        return scrub_text(val, max_len=max_chars)
    if depth >= 4:
        return scrub_text(val, max_len=min(max_chars, 240))
    if isinstance(val, dict):
        out: Dict[str, Any] = {}
        for idx, (k, v) in enumerate(val.items()):
            if idx >= 40:
                break
            ks = str(k)
            if _is_secret_key(ks):
                continue
            out[ks[:80]] = sanitize_detail(v, max_chars=max_chars, depth=depth + 1)
        return out
    if isinstance(val, (list, tuple)):
        return [sanitize_detail(item, max_chars=max_chars, depth=depth + 1) for item in list(val)[:32]]
    return scrub_text(val, max_len=max_chars)


def sanitize_thumbnail_url(url: Any) -> Optional[str]:
    """Allow ONLY `/api/sessions/{sid}/files/{allowed_root}/{safe_image}` preview URLs."""
    if not isinstance(url, str):
        return None
    raw = url.strip()
    if not raw or "\x00" in raw or "\\" in raw or raw.startswith("//"):
        return None
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme or parsed.netloc:
        return None
    path = parsed.path
    if not path.startswith("/api/sessions/"):
        return None
    rest = path[len("/api/sessions/") :]
    parts = rest.split("/")
    # Expected: [sid, "files", root, ...segments, filename]
    if len(parts) < 4 or parts[1] != "files":
        return None
    sid = urllib.parse.unquote(parts[0])
    if not _SAFE_SESSION_ID_RE.fullmatch(sid):
        return None
    rel_parts = [urllib.parse.unquote(p) for p in parts[2:]]
    if rel_parts[0] not in ALLOWED_PREVIEW_ROOTS:
        return None
    for seg in rel_parts:
        if (
            not seg
            or seg in (".", "..")
            or seg.startswith(".")
            or "/" in seg
            or "\\" in seg
            or "\x00" in seg
            or (len(seg) >= 2 and seg[0].isalpha() and seg[1] == ":")
        ):
            return None
    if Path(rel_parts[-1]).suffix.lower() not in ALLOWED_PREVIEW_IMAGE_EXTS:
        return None
    return path


def build_session_file_thumbnail_url(session_id: str, rel_path: Optional[str]) -> Optional[str]:
    """Construct an allowlisted `/api/sessions/{sid}/files/...` thumbnail URL from a relative path."""
    if not session_id or not rel_path or not isinstance(rel_path, str):
        return None
    clean_sid = str(session_id).strip()
    if not _SAFE_SESSION_ID_RE.fullmatch(clean_sid):
        return None
    clean_rel = rel_path.strip().lstrip("/")
    if not clean_rel or "\\" in clean_rel or "\x00" in clean_rel:
        return None
    safe_rel = urllib.parse.quote(clean_rel, safe="/")
    cand = f"/api/sessions/{urllib.parse.quote(clean_sid, safe='')}/files/{safe_rel}"
    return sanitize_thumbnail_url(cand)


def _normalize_inspect_target(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    stage = raw.get("stage")
    layer = raw.get("layer")
    if stage is None and layer is None:
        return None
    out: Dict[str, Any] = {}
    if isinstance(stage, int) and not isinstance(stage, bool):
        out["stage"] = stage
    elif isinstance(stage, str) and stage.strip():
        out["stage"] = stage.strip()[:40]
    else:
        out["stage"] = None
    out["layer"] = str(layer).strip()[:40] if isinstance(layer, str) and layer.strip() else None
    return out


def _normalize_gate_actions(raw: Any) -> List[Dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, str]] = []
    for item in raw[:12]:
        if not isinstance(item, dict):
            continue
        aid = str(item.get("id") or "").strip()[:80]
        label = scrub_text(item.get("label") or aid, max_len=120).strip()
        cls = str(item.get("cls") or "ghost").strip()[:40]
        if aid and label:
            out.append({"id": aid, "label": label, "cls": cls})
    return out


def _normalize_gate(raw: Any, *, existing: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    if raw is None:
        return dict(existing) if isinstance(existing, dict) else None
    if not isinstance(raw, dict):
        return None
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged.update(raw)

    gate_id = str(merged.get("gate_id") or "").strip()[:120]
    if not gate_id:
        gate_id = f"gate_{uuid.uuid4().hex[:10]}"
    gate_kind = str(merged.get("gate_kind") or "workflow_checkpoint").strip().lower()
    if gate_kind not in VALID_GATE_KINDS:
        gate_kind = "workflow_checkpoint"
    status = str(merged.get("status") or "pending").strip().lower()
    if status not in VALID_GATE_STATUSES:
        status = "pending"
    blocking = bool(merged.get("blocking", status in ("pending", "resolving")))
    if status in ("resolved", "expired"):
        blocking = False

    out: Dict[str, Any] = {
        "gate_id": gate_id,
        "gate_kind": gate_kind,
        "status": status,
        "blocking": blocking,
        "title": scrub_text(merged.get("title") or "", max_len=240).strip(),
        "detail": scrub_text(merged.get("detail") or "", max_len=1200).strip(),
        "inspect_target": _normalize_inspect_target(merged.get("inspect_target")),
        "actions": _normalize_gate_actions(merged.get("actions")),
        "resolved_action": (
            str(merged["resolved_action"]).strip()[:80]
            if merged.get("resolved_action") is not None and str(merged.get("resolved_action")).strip()
            else None
        ),
        "resolved_label": (
            scrub_text(merged["resolved_label"], max_len=160).strip()
            if merged.get("resolved_label") is not None and str(merged.get("resolved_label")).strip()
            else None
        ),
        "resolved_at": (
            str(merged["resolved_at"]).strip()[:64]
            if merged.get("resolved_at") is not None and str(merged.get("resolved_at")).strip()
            else None
        ),
    }
    # Preserve sanitized optional dispatch metadata (e.g. checkpoint, job_id, ext_id, run_id, edit_id, preview_url)
    if isinstance(merged.get("meta"), dict) and merged["meta"]:
        out["meta"] = sanitize_detail(merged["meta"], max_chars=400)
    if isinstance(merged.get("preview_url"), str) and merged["preview_url"].strip():
        purl = merged["preview_url"].strip()
        if purl.startswith("/api/") and "\\" not in purl and ".." not in purl.split("/"):
            out["preview_url"] = purl
    return out


def _normalize_artifacts(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw[:24]:
        if isinstance(item, dict):
            cleaned = sanitize_detail(item, max_chars=300)
            if isinstance(cleaned, dict):
                out.append(cleaned)
    return out


def _normalize_pins(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw[:20]:
        if isinstance(item, dict):
            pin: Dict[str, Any] = {
                "seq": item.get("seq"),
                "face_label": scrub_text(item.get("face_label") or item.get("faceLabel") or "", max_len=40),
                "stl_point_mm": item.get("stl_point_mm") or item.get("stlPoint"),
                "note": scrub_text(item.get("note") or "", max_len=240),
            }
            out.append(pin)
    return out


def _normalize_event(
    raw: Dict[str, Any],
    *,
    existing: Optional[Dict[str, Any]] = None,
    seq: int = 0,
) -> Dict[str, Any]:
    merged: Dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    for k, v in raw.items():
        if k == "gate":
            continue
        merged[k] = v

    ev_id = str(merged.get("id") or "").strip()[:128]
    if not ev_id:
        ev_id = f"ev_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"

    raw_ts = merged.get("ts")
    if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool):
        ts_val = round(float(raw_ts), 3)
    else:
        ts_val = round(time.time(), 3)

    source = str(merged.get("source") or "system").strip().lower()
    if source not in VALID_SOURCES:
        source = "system"

    ev_type = str(merged.get("type") or "assistant").strip().lower()
    if ev_type not in VALID_EVENT_TYPES:
        ev_type = "assistant"

    raw_dur = merged.get("duration_ms")
    dur_ms: Optional[int] = None
    if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool) and raw_dur >= 0:
        dur_ms = int(round(float(raw_dur)))

    ok_val = merged.get("ok")
    if ok_val is not None:
        ok_val = bool(ok_val)

    text_val = merged.get("text")
    if text_val is None and merged.get("label") is not None:
        text_val = merged.get("label")
    cleaned_text = scrub_text(text_val, max_len=6000) if text_val is not None else None

    gate_obj = _normalize_gate(
        raw.get("gate") if "gate" in raw else merged.get("gate"),
        existing=existing.get("gate") if isinstance(existing, dict) else None,
    )
    if ev_type != "gate":
        gate_obj = None

    normalized: Dict[str, Any] = {
        "seq": int(seq),
        "id": ev_id,
        "ts": ts_val,
        "source": source,
        "run_id": str(merged["run_id"]).strip()[:120] if merged.get("run_id") else None,
        "sender": scrub_text(merged["sender"], max_len=120).strip() if merged.get("sender") else None,
        "type": ev_type,
        "stage": scrub_text(merged["stage"], max_len=80).strip() if merged.get("stage") else None,
        "status": str(merged["status"]).strip()[:60] if merged.get("status") else None,
        "ok": ok_val,
        "server": scrub_text(merged["server"], max_len=80).strip() if merged.get("server") else None,
        "tool": scrub_text(merged["tool"], max_len=120).strip() if merged.get("tool") else None,
        "args_summary": scrub_text(merged["args_summary"], max_len=600) if merged.get("args_summary") is not None else None,
        "result_summary": scrub_text(merged["result_summary"], max_len=800) if merged.get("result_summary") is not None else None,
        "args_detail": sanitize_detail(merged.get("args_detail")) if merged.get("args_detail") is not None else None,
        "result_detail": sanitize_detail(merged.get("result_detail")) if merged.get("result_detail") is not None else None,
        "duration_ms": dur_ms,
        "thumbnail_url": sanitize_thumbnail_url(merged.get("thumbnail_url")),
        "artifacts": _normalize_artifacts(merged.get("artifacts")),
        "pins": _normalize_pins(merged.get("pins")),
        "text": cleaned_text,
        "tone": str(merged["tone"]).strip()[:40] if merged.get("tone") else None,
        "delivery_tag": scrub_text(merged["delivery_tag"], max_len=160).strip() if merged.get("delivery_tag") else None,
        "gate": gate_obj,
    }
    return normalized


def _ensure_stream_containers(session_data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], int]:
    events = session_data.get("project_chat_events")
    if not isinstance(events, list):
        events = []
        session_data["project_chat_events"] = events
    raw_seq = session_data.get("project_chat_seq")
    cur_seq = int(raw_seq) if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) and raw_seq >= 0 else 0
    for ev in events:
        if isinstance(ev, dict):
            s = ev.get("seq")
            if isinstance(s, int) and not isinstance(s, bool) and s > cur_seq:
                cur_seq = s
    session_data["project_chat_seq"] = cur_seq
    return events, cur_seq


def _material_signature(ev: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in ev.items() if k not in ("seq", "ts")}


def append_project_chat_event(
    session_data: Dict[str, Any],
    event: Dict[str, Any],
    *,
    max_events: int = MAX_PROJECT_CHAT_EVENTS,
) -> Dict[str, Any]:
    """Idempotently append or update-in-place a canonical `ProjectChatEvent` on `session_data`.

    - Keyed strictly by `event["id"]`.
    - Assigns a monotonic `seq` on insert and bumps `seq` whenever an existing event is modified
      so `after_seq` replay clients observe state transitions (e.g. `running -> ok` or `pending -> resolved`).
    - Scrubs home paths (`~/`) and strips secret-like keys recursively.
    - Caps persisted history to `max_events` (default 300).
    """
    if not isinstance(session_data, dict) or not isinstance(event, dict):
        return {}
    cap = max(1, int(max_events))
    events, cur_seq = _ensure_stream_containers(session_data)

    raw_id = str(event.get("id") or "").strip()[:128]
    if not raw_id:
        raw_id = f"ev_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    ev_in = dict(event)
    ev_in["id"] = raw_id

    for idx in range(len(events) - 1, -1, -1):
        existing = events[idx]
        if isinstance(existing, dict) and existing.get("id") == raw_id:
            prev_seq = int(existing.get("seq") or cur_seq or 1)
            candidate = _normalize_event(ev_in, existing=existing, seq=prev_seq)
            if _material_signature(candidate) == _material_signature(existing):
                # True idempotent no-op: keep existing seq & timestamp unchanged
                return existing
            next_seq = cur_seq + 1
            candidate["seq"] = next_seq
            session_data["project_chat_seq"] = next_seq
            events[idx] = candidate
            return candidate

    next_seq = cur_seq + 1
    normalized = _normalize_event(ev_in, existing=None, seq=next_seq)
    session_data["project_chat_seq"] = next_seq
    events.append(normalized)
    if len(events) > cap:
        del events[: len(events) - cap]
    return normalized


def find_project_gate(session_data: Dict[str, Any], gate_id: str) -> Optional[Dict[str, Any]]:
    """Return the `ProjectChatEvent` for `gate_id`, or None if absent."""
    if not isinstance(session_data, dict) or not gate_id:
        return None
    target = str(gate_id).strip()
    events = session_data.get("project_chat_events")
    if not isinstance(events, list):
        return None
    for ev in reversed(events):
        if isinstance(ev, dict) and ev.get("type") == "gate":
            gate = ev.get("gate")
            if isinstance(gate, dict) and str(gate.get("gate_id") or "") == target:
                return ev
    return None


def resolve_project_gate(
    session_data: Dict[str, Any],
    gate_id: str,
    *,
    action_id: str,
    resolved_label: str,
    resolved_at: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Idempotently resolve a gate event in `session_data`.

    Returns `(event, already_resolved)`. Returns `(None, False)` if `gate_id` is not found.
    """
    if not isinstance(session_data, dict) or not gate_id:
        return None, False
    events, cur_seq = _ensure_stream_containers(session_data)
    target = str(gate_id).strip()

    for idx in range(len(events) - 1, -1, -1):
        ev = events[idx]
        if not isinstance(ev, dict) or ev.get("type") != "gate":
            continue
        gate = ev.get("gate")
        if not isinstance(gate, dict) or str(gate.get("gate_id") or "") != target:
            continue
        if str(gate.get("status") or "").lower() == "resolved":
            return ev, True

        next_seq = cur_seq + 1
        updated_gate = dict(gate)
        updated_gate["status"] = "resolved"
        updated_gate["blocking"] = False
        updated_gate["resolved_action"] = str(action_id).strip()[:80]
        updated_gate["resolved_label"] = scrub_text(resolved_label or action_id, max_len=160).strip()
        updated_gate["resolved_at"] = str(resolved_at or _now_iso())[:64]

        updated_ev = dict(ev)
        updated_ev["seq"] = next_seq
        updated_ev["status"] = "resolved"
        updated_ev["ok"] = True
        updated_ev["gate"] = updated_gate
        events[idx] = updated_ev
        session_data["project_chat_seq"] = next_seq
        return updated_ev, False

    return None, False


def expire_project_gates(
    session_data: Dict[str, Any],
    *,
    gate_kind: Optional[str] = None,
    source: Optional[str] = None,
    except_gate_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Mark matching still-pending gates as expired (e.g. when a run is cancelled or superseded)."""
    if not isinstance(session_data, dict):
        return []
    events, cur_seq = _ensure_stream_containers(session_data)
    expired: List[Dict[str, Any]] = []
    for idx, ev in enumerate(events):
        if not isinstance(ev, dict) or ev.get("type") != "gate":
            continue
        if source and ev.get("source") != source:
            continue
        gate = ev.get("gate")
        if not isinstance(gate, dict):
            continue
        if gate_kind and gate.get("gate_kind") != gate_kind:
            continue
        if except_gate_id and gate.get("gate_id") == except_gate_id:
            continue
        if gate.get("status") not in ("pending", "resolving"):
            continue
        cur_seq += 1
        new_gate = dict(gate)
        new_gate["status"] = "expired"
        new_gate["blocking"] = False
        new_ev = dict(ev)
        new_ev["seq"] = cur_seq
        new_ev["status"] = "expired"
        new_ev["gate"] = new_gate
        events[idx] = new_ev
        expired.append(new_ev)
    if expired:
        session_data["project_chat_seq"] = cur_seq
    return expired


def get_pending_gates(session_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return all currently pending/resolving gate events ordered by seq."""
    if not isinstance(session_data, dict):
        return []
    events = session_data.get("project_chat_events")
    if not isinstance(events, list):
        return []
    pending: List[Dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict) or ev.get("type") != "gate":
            continue
        gate = ev.get("gate")
        if isinstance(gate, dict) and str(gate.get("status") or "").lower() in ("pending", "resolving"):
            pending.append(ev)
    pending.sort(key=lambda e: int(e.get("seq") or 0))
    return pending


def get_events_after(
    session_data: Dict[str, Any],
    after_seq: int = 0,
    limit: int = MAX_PROJECT_CHAT_EVENTS,
) -> Tuple[List[Dict[str, Any]], int]:
    """Return `(events_with_seq_gt_after_seq, latest_seq)` ordered by monotonic `seq`."""
    if not isinstance(session_data, dict):
        return [], 0
    events, latest_seq = _ensure_stream_containers(session_data)
    floor = max(0, int(after_seq or 0))
    lim = max(1, min(MAX_PROJECT_CHAT_EVENTS, int(limit or MAX_PROJECT_CHAT_EVENTS)))
    filtered = [
        ev
        for ev in events
        if isinstance(ev, dict) and int(ev.get("seq") or 0) > floor
    ]
    filtered.sort(key=lambda e: int(e.get("seq") or 0))
    if floor == 0 and len(filtered) > lim:
        filtered = filtered[-lim:]
    elif len(filtered) > lim:
        filtered = filtered[:lim]
    return filtered, latest_seq


def _has_scan_mesh_in_session(session_data: Dict[str, Any]) -> bool:
    recon = session_data.get("reconstruction") if isinstance(session_data.get("reconstruction"), dict) else {}
    return bool(
        session_data.get("metrology")
        or recon.get("status") == "completed"
        or session_data.get("dual_pass_stitch")
        or session_data.get("cad_cleanup")
    )


def build_project_activity_state(
    session_data: Dict[str, Any],
    *,
    cad_job: Optional[Dict[str, Any]] = None,
    active_vision: Optional[Dict[str, Any]] = None,
    pipeline_runs: Optional[Sequence[Dict[str, Any]]] = None,
    extension_jobs: Optional[Sequence[Dict[str, Any]]] = None,
    hardware_lease: Optional[Dict[str, Any]] = None,
    mesh_edit_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute canonical `{active_busy_sources, active_targets, pending_gates}` for a session."""
    sdata = session_data if isinstance(session_data, dict) else {}
    busy: List[Dict[str, str]] = []
    targets: List[Dict[str, Any]] = []
    seen_busy: set[str] = set()

    def _add_busy(source: str, label: str, detail: str = "") -> None:
        if source in seen_busy:
            return
        seen_busy.add(source)
        busy.append(
            {
                "source": source,
                "label": scrub_text(label, max_len=80),
                "detail": scrub_text(detail, max_len=200),
            }
        )

    def _add_target(
        kind: str,
        target_id: Optional[str],
        label: str,
        *,
        tone: str = "neutral",
        placeholder: str = "",
        accepts_text: bool = True,
    ) -> None:
        targets.append(
            {
                "kind": kind,
                "id": target_id,
                "label": scrub_text(label, max_len=100),
                "tone": tone,
                "placeholder": scrub_text(placeholder, max_len=160),
                "accepts_text": bool(accepts_text),
            }
        )

    # 1. CAD Agent state
    cad_st = str((cad_job or {}).get("status") or "").strip().lower() if isinstance(cad_job, dict) else ""
    cad_id = str((cad_job or {}).get("id") or "").strip() if isinstance(cad_job, dict) else ""
    cad_stage = str((cad_job or {}).get("stage") or "").strip().lower() if isinstance(cad_job, dict) else ""
    cad_thread = str((cad_job or {}).get("thread_id") or "").strip() if isinstance(cad_job, dict) else ""
    cad_waiting_agent = bool((cad_job or {}).get("waiting_for_agent")) if isinstance(cad_job, dict) else False

    if cad_job and cad_id:
        if cad_st == "waiting_input":
            _add_target(
                "cad_reply",
                cad_id,
                "Reply to CAD Agent",
                tone="warn",
                placeholder="Answer the CAD Agent's question to resume…",
            )
            _add_busy("cad", "CAD Agent", str(cad_job.get("latest_activity") or "Waiting for your reply"))
        elif cad_st in ("running", "queued"):
            busy_src = "review" if cad_stage == "independent_review" else "cad"
            busy_lbl = "Independent Reviewer" if busy_src == "review" else "CAD Agent"
            _add_busy(busy_src, busy_lbl, str(cad_job.get("latest_activity") or cad_stage or cad_st))
            if cad_thread:
                _add_target(
                    "cad_live_steer",
                    cad_id,
                    "CAD · Live Steer",
                    tone="info",
                    placeholder="Send live guidance to the running CAD Agent thread…",
                )
            else:
                _add_target(
                    "cad_queue_steer",
                    cad_id,
                    "CAD · Queue Steer",
                    tone="info",
                    placeholder="Queue guidance for the CAD Agent's next step…",
                )

    # 2. Pipeline runs
    for run in pipeline_runs or ():
        if not isinstance(run, dict):
            continue
        rst = str(run.get("status") or "").strip().lower()
        rid = str(run.get("id") or "").strip()
        rname = str(run.get("pipeline_name") or run.get("pipeline_id") or "Pipeline").strip()
        if not rid:
            continue
        if rst == "waiting_input":
            _add_target(
                "pipeline_gate",
                rid,
                f"Extension Gate · {rname}",
                tone="warn",
                placeholder="Reply or approve to resume this pipeline step…",
            )
            _add_busy("pipeline", rname, "Paused waiting for input")
        elif rst in ("running", "queued"):
            _add_busy("pipeline", rname, f"Running pipeline ({rst})")

    # 3. Standalone extension jobs
    for ejob in extension_jobs or ():
        if not isinstance(ejob, dict):
            continue
        est = str(ejob.get("status") or "").strip().lower()
        ext_id = str(ejob.get("extension_id") or "").strip()
        jid = str(ejob.get("job_id") or ejob.get("id") or "").strip()
        if not jid:
            continue
        target_ref = f"{ext_id}:{jid}" if ext_id else jid
        elabel = str(ejob.get("extension_name") or ext_id or "Extension").strip()
        if est in ("waiting_input", "awaiting_input", "needs_input"):
            _add_target(
                "extension_reply",
                target_ref,
                f"Reply to {elabel}",
                tone="warn",
                placeholder=f"Reply to {elabel}…",
            )
            _add_busy("extension", elabel, str(ejob.get("message") or "Waiting for input"))
        elif est in ("running", "queued", "in_progress"):
            _add_busy("extension", elabel, str(ejob.get("message") or est))

    # 4. Pre-Scan Setup
    ps = sdata.get("prescan_setup") if isinstance(sdata.get("prescan_setup"), dict) else {}
    ps_st = str(ps.get("status") or "idle").strip().lower()
    if ps_st in ("probing", "awaiting_agent", "awaiting_part_removal", "calibrating", "awaiting_part_replace"):
        ps_thread = str(ps.get("agent_thread_id") or "").strip()
        if ps_thread:
            _add_target(
                "prescan_live_steer",
                str(ps.get("run_id") or "") or None,
                "Steer Pre-Scan Agent",
                tone="info",
                placeholder="Send live guidance to the Pre-Scan Agent…",
            )
        elif ps_st in ("probing", "calibrating"):
            _add_target(
                "prescan_queue_steer",
                str(ps.get("run_id") or "") or None,
                "Queue Pre-Scan Guidance",
                tone="info",
                placeholder="Queue guidance for the next Pre-Scan turn…",
            )
        else:
            _add_target(
                "prescan_steer",
                str(ps.get("run_id") or "") or None,
                "Message Pre-Scan Agent",
                tone="info",
                placeholder="Send instructions to the Pre-Scan Agent…",
            )
        if ps_st in ("probing", "calibrating", "awaiting_agent"):
            _add_busy(
                "prescan",
                "Pre-Scan Setup",
                str(ps.get("latest_activity") or ps.get("message") or ps_st),
            )

    # 5. Active Vision
    if isinstance(active_vision, dict) and active_vision.get("active"):
        av_sid = active_vision.get("session_id")
        if not av_sid or av_sid == sdata.get("id"):
            _add_busy(
                "active_vision",
                "Active Vision",
                str(active_vision.get("message") or active_vision.get("phase") or "Capturing"),
            )

    # 6. Reconstruction
    recon = sdata.get("reconstruction") if isinstance(sdata.get("reconstruction"), dict) else {}
    recon_st = str(recon.get("status") or "").strip().lower()
    if recon_st in ("running", "queued", "starting"):
        _add_busy(
            "recon",
            "3D Reconstruction",
            str(recon.get("message") or recon.get("stage") or recon_st),
        )

    # 7. Mesh Edit
    me_pending = (
        mesh_edit_state.get("pending")
        if isinstance(mesh_edit_state, dict) and isinstance(mesh_edit_state.get("pending"), dict)
        else None
    )
    me_status = str(me_pending.get("status") or "").strip().lower() if me_pending else ""
    if me_status in ("planning", "working"):
        _add_busy(
            "mesh_edit",
            "Mesh Edit",
            str(me_pending.get("summary") or ("Planning edit…" if me_status == "planning" else "Applying edit…")),
        )
    if me_status == "question":
        _add_target(
            "mesh_edit",
            str(me_pending.get("edit_id")) if me_pending else None,
            "Reply to Mesh Edit",
            tone="warn",
            placeholder="Answer the Mesh Edit question…",
        )

    # 8. CAD Revision — strictly exclude active, paused, handoff_ready, and waiting_for_agent jobs!
    if (
        cad_job
        and cad_id
        and cad_st
        and cad_st not in EXCLUDED_CAD_REVISION_STATUSES
        and not cad_waiting_agent
    ):
        _add_target(
            "cad_revision",
            cad_id,
            "Request CAD Revision",
            tone="neutral",
            placeholder="Describe changes for a follow-up CAD revision…",
        )

    # 9. Passive Mesh Edit (selectable in target popover, below active gates & CAD revision)
    if me_status != "question" and _has_scan_mesh_in_session(sdata):
        _add_target(
            "mesh_edit",
            None,
            "Edit Scan Mesh",
            tone="neutral",
            placeholder="Describe a direct mesh edit (cut, hole, smooth, remove)…",
        )

    # 9. Hardware lease busy indicator (when not already covered by a specific busy source)
    if isinstance(hardware_lease, dict) and not hardware_lease.get("preempted"):
        holder = str(hardware_lease.get("holder") or "").strip()
        lease_sid = hardware_lease.get("session_id")
        if holder and (lease_sid is None or lease_sid == sdata.get("id")):
            if holder not in seen_busy:
                src_map = {
                    "prescan": "prescan",
                    "active_vision": "active_vision",
                }
                mapped_src = src_map.get(holder, "system")
                if mapped_src not in seen_busy:
                    _add_busy(
                        mapped_src,
                        str(hardware_lease.get("label") or holder.replace("_", " ").title()),
                        f"Hardware lease: {holder}",
                    )

    # 10. Always include cad_brief target for persistent project notes
    _add_target(
        "cad_brief",
        None,
        "CAD Brief / Project Notes",
        tone="neutral",
        placeholder="Add requirements, tolerances, or notes for the CAD brief…",
    )

    return {
        "active_busy_sources": busy,
        "active_targets": targets,
        "pending_gates": get_pending_gates(sdata),
    }


def _schedule_ws(session_id: str, payload: Dict[str, Any], *, name: str) -> None:
    broadcaster = _BROADCASTER
    if broadcaster is None or not session_id:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            await broadcaster(session_id, payload)
        except Exception:
            logger.debug("WS %s broadcast failed for %s", payload.get("type"), session_id, exc_info=True)

    loop.create_task(_send(), name=name)


async def broadcast_project_chat_event(
    session_id: str,
    event: Dict[str, Any],
    latest_seq: int,
) -> None:
    """Broadcast a `project_chat_event` WS frame over `/ws/{sid}`."""
    broadcaster = _BROADCASTER
    if broadcaster is None or not session_id or not event:
        return
    try:
        await broadcaster(
            session_id,
            {
                "type": "project_chat_event",
                "session_id": session_id,
                "event": event,
                "latest_seq": int(latest_seq),
            },
        )
    except Exception:
        logger.debug("WS project_chat_event broadcast failed for %s", session_id, exc_info=True)


async def broadcast_project_activity_state(
    session_id: str,
    activity_state: Dict[str, Any],
) -> None:
    """Broadcast a `project_activity_state` WS frame over `/ws/{sid}`."""
    broadcaster = _BROADCASTER
    if broadcaster is None or not session_id or not isinstance(activity_state, dict):
        return
    try:
        await broadcaster(
            session_id,
            {
                "type": "project_activity_state",
                "session_id": session_id,
                "active_busy_sources": list(activity_state.get("active_busy_sources") or []),
                "active_targets": list(activity_state.get("active_targets") or []),
                "pending_gates": list(activity_state.get("pending_gates") or []),
            },
        )
    except Exception:
        logger.debug("WS project_activity_state broadcast failed for %s", session_id, exc_info=True)


def schedule_project_chat_event_broadcast(
    session_id: str,
    event: Dict[str, Any],
    latest_seq: int,
) -> None:
    """Fire-and-forget WS broadcast for sync callers (e.g. `cad_agent/store.py`)."""
    if not session_id or not event:
        return
    _schedule_ws(
        session_id,
        {
            "type": "project_chat_event",
            "session_id": session_id,
            "event": event,
            "latest_seq": int(latest_seq),
        },
        name=f"orbitscan-ws-chat-ev-{session_id}",
    )


def schedule_project_activity_broadcast(
    session_id: str,
    activity_state: Dict[str, Any],
) -> None:
    """Fire-and-forget `project_activity_state` WS broadcast for sync callers."""
    if not session_id or not isinstance(activity_state, dict):
        return
    _schedule_ws(
        session_id,
        {
            "type": "project_activity_state",
            "session_id": session_id,
            "active_busy_sources": list(activity_state.get("active_busy_sources") or []),
            "active_targets": list(activity_state.get("active_targets") or []),
            "pending_gates": list(activity_state.get("pending_gates") or []),
        },
        name=f"orbitscan-ws-activity-{session_id}",
    )


def record_session_chat_event_sync(
    session_id: str,
    event: Dict[str, Any],
    *,
    broadcast: bool = True,
) -> Optional[Dict[str, Any]]:
    """Persist & optionally broadcast a `ProjectChatEvent` from synchronous code using bound session IO."""
    load_fn = _SESSION_IO.get("load_session")
    save_fn = _SESSION_IO.get("save_session")
    if not callable(load_fn) or not callable(save_fn) or not session_id:
        return None
    try:
        sdata = load_fn(session_id)
        if not isinstance(sdata, dict):
            return None
        ev = append_project_chat_event(sdata, event)
        latest_seq = int(sdata.get("project_chat_seq") or 0)
        save_fn(session_id, sdata)
        if broadcast and ev:
            schedule_project_chat_event_broadcast(session_id, ev, latest_seq)
        return ev
    except Exception:
        logger.debug("record_session_chat_event_sync failed for %s", session_id, exc_info=True)
        return None


async def record_session_chat_event(
    session_id: str,
    event: Dict[str, Any],
    *,
    broadcast: bool = True,
    broadcast_activity: bool = False,
) -> Optional[Dict[str, Any]]:
    """Persist & broadcast a `ProjectChatEvent` asynchronously under the session lock when bound."""
    load_fn = _SESSION_IO.get("load_session")
    save_fn = _SESSION_IO.get("save_session")
    lock_fn = _SESSION_IO.get("session_lock")
    if not callable(load_fn) or not callable(save_fn) or not session_id:
        return None

    async def _do() -> Tuple[Optional[Dict[str, Any]], int, Optional[Dict[str, Any]]]:
        sdata = load_fn(session_id)
        if not isinstance(sdata, dict):
            return None, 0, None
        ev = append_project_chat_event(sdata, event)
        latest_seq = int(sdata.get("project_chat_seq") or 0)
        save_fn(session_id, sdata)
        return ev, latest_seq, sdata

    try:
        if callable(lock_fn):
            async with lock_fn(session_id):
                ev, latest_seq, sdata = await _do()
        else:
            ev, latest_seq, sdata = await _do()
        if broadcast and ev:
            await broadcast_project_chat_event(session_id, ev, latest_seq)
        if broadcast_activity and isinstance(sdata, dict):
            await broadcast_project_activity_state(session_id, build_project_activity_state(sdata))
        return ev
    except Exception:
        logger.debug("record_session_chat_event failed for %s", session_id, exc_info=True)
        return None


async def resolve_session_gate(
    session_id: str,
    gate_id: str,
    *,
    action_id: str,
    resolved_label: str,
    resolved_at: Optional[str] = None,
    broadcast: bool = True,
) -> Tuple[Optional[Dict[str, Any]], bool, int]:
    """Persist & broadcast an idempotent gate resolution under the session lock."""
    load_fn = _SESSION_IO.get("load_session")
    save_fn = _SESSION_IO.get("save_session")
    lock_fn = _SESSION_IO.get("session_lock")
    if not callable(load_fn) or not callable(save_fn) or not session_id:
        return None, False, 0

    async def _do() -> Tuple[Optional[Dict[str, Any]], bool, int, Optional[Dict[str, Any]]]:
        sdata = load_fn(session_id)
        if not isinstance(sdata, dict):
            return None, False, 0, None
        ev, already = resolve_project_gate(
            sdata,
            gate_id,
            action_id=action_id,
            resolved_label=resolved_label,
            resolved_at=resolved_at,
        )
        latest_seq = int(sdata.get("project_chat_seq") or 0)
        if ev is not None and not already:
            save_fn(session_id, sdata)
        return ev, already, latest_seq, sdata

    try:
        if callable(lock_fn):
            async with lock_fn(session_id):
                ev, already, latest_seq, sdata = await _do()
        else:
            ev, already, latest_seq, sdata = await _do()
        if broadcast and ev is not None and not already:
            await broadcast_project_chat_event(session_id, ev, latest_seq)
            if isinstance(sdata, dict):
                await broadcast_project_activity_state(session_id, build_project_activity_state(sdata))
        return ev, already, latest_seq
    except Exception:
        logger.debug("resolve_session_gate failed for %s:%s", session_id, gate_id, exc_info=True)
        return None, False, 0


def sync_mirror_events(
    session_data: Dict[str, Any],
    events: Iterable[Dict[str, Any]],
    *,
    default_source: str,
    run_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Mirror a batch of legacy chat events into `session_data` cleanly."""
    mirrored: List[Dict[str, Any]] = []
    for raw in events:
        if not isinstance(raw, dict):
            continue
        ev_copy = dict(raw)
        ev_copy.setdefault("source", default_source)
        if run_id and not ev_copy.get("run_id"):
            ev_copy["run_id"] = run_id
        mirrored.append(append_project_chat_event(session_data, ev_copy))
    return mirrored
