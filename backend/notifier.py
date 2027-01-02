# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notification Engine & macOS LaunchAgent Status for OrbitScan Studio.

Provides:
- Persistent notification configuration (`scans/_notifier_config.json`)
- Deduplicated alert delivery (`scans/_notifier_state.json`) with rolling 30-event history
- Channels:
  1. Native macOS Notification Center (`osascript` with safe `on run argv` parameter passing)
  2. Optional phone push via `ntfy.sh` (or custom ntfy server)
  3. Optional generic webhook (Discord / Slack / Home Assistant / Pushover compatible JSON POST)
- Background status watcher (`start_status_watcher` / `stop_status_watcher`) that
  skips the initial startup snapshot and alerts on new transitions into `need_help`,
  `handoff` / `completed`, or `failed` / `error`.
- Live macOS LaunchAgent (`com.orbitscan.studio`) status inspection.
- FastAPI router mounted at `/api/notifications`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import uuid
import weakref
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, HTTPException
import httpx

from backend import process_launcher
from backend.security import validate_outbound_url
from backend.tls_certs import detect_lan_ip

ROOT_DIR = Path(__file__).resolve().parent.parent
SCANS_DIR = ROOT_DIR / "scans"

SERVICE_LABEL = "com.orbitscan.studio"
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"
LOG_OUT_PATH = Path.home() / "Library" / "Logs" / "orbitscan-studio.out.log"
LOG_ERR_PATH = Path.home() / "Library" / "Logs" / "orbitscan-studio.err.log"

MAX_RECENT_EVENTS = 30
MAX_DEDUPE_KEYS = 500
_TOPIC_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "macos_alerts": True,
    "notify_need_help": True,
    "notify_handoff": True,
    "notify_queue": True,
    "ntfy_topic": "",
    "ntfy_server": "https://ntfy.sh",
    "webhook_url": "",
}

EVENT_TOGGLE_KEY: Dict[str, str] = {
    "need_help": "notify_need_help",
    "handoff": "notify_handoff",
    "scan_complete": "notify_handoff",
    "recon_complete": "notify_handoff",
    "recon_failed": "notify_need_help",
    "cad_ready": "notify_handoff",
    "cad_failed": "notify_need_help",
    "part_flip_requested": "notify_need_help",
    "prescan_calibration_requested": "notify_need_help",
    "printer_dispatch": "notify_handoff",
    "extension_complete": "notify_handoff",
    "extension_error": "notify_need_help",
    "queue_started": "notify_queue",
}

EVENT_SUBTITLE: Dict[str, str] = {
    "need_help": "Action / Input Needed",
    "handoff": "3D Model & Export Ready",
    "scan_complete": "3D Scan Complete",
    "recon_complete": "3D STL Ready",
    "recon_failed": "3D Reconstruction Failed",
    "cad_ready": "CAD Ready for Inspection",
    "cad_failed": "CAD Rebuild Needs Attention",
    "part_flip_requested": "Please Flip Part Over",
    "prescan_calibration_requested": "Scale Calibration Requested",
    "printer_dispatch": "3D Printer Dispatch",
    "extension_complete": "Extension Job Finished",
    "extension_error": "Extension Job Error",
    "queue_started": "Job Started",
    "test": "Test Notification",
}

EVENT_NTFY_TAGS: Dict[str, str] = {
    "need_help": "question",
    "handoff": "white_check_mark",
    "scan_complete": "white_check_mark",
    "recon_complete": "white_check_mark",
    "recon_failed": "warning",
    "cad_ready": "sparkles",
    "cad_failed": "warning",
    "part_flip_requested": "arrows_counterclockwise",
    "prescan_calibration_requested": "straight_ruler",
    "printer_dispatch": "printer",
    "extension_complete": "package",
    "extension_error": "warning",
    "queue_started": "rocket",
    "test": "bell",
}

_STATE_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_WATCHER_TASK: Optional[asyncio.Task] = None
_WATCHER_SEEN: Dict[str, Dict[str, Any]] = {}
_WATCHER_INITIALIZED: bool = False


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _config_path() -> Path:
    return SCANS_DIR / "_notifier_config.json"


def _state_path() -> Path:
    return SCANS_DIR / "_notifier_state.json"


def _get_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _STATE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _STATE_LOCKS[loop] = lock
    return lock


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def load_config() -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    p = _config_path()
    if p.exists():
        try:
            raw = json.loads(p.read_text())
            if isinstance(raw, dict):
                for k in DEFAULT_CONFIG:
                    if k in raw:
                        cfg[k] = raw[k]
        except Exception:
            pass
    return cfg


def save_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_config()
    bool_keys = (
        "enabled",
        "macos_alerts",
        "notify_need_help",
        "notify_handoff",
        "notify_queue",
    )
    for k in bool_keys:
        if k in updates and updates[k] is not None:
            cfg[k] = bool(updates[k])

    if "ntfy_server" in updates:
        srv = str(updates.get("ntfy_server") or "").strip().rstrip("/")
        if not srv:
            srv = "https://ntfy.sh"
        else:
            srv = validate_outbound_url(srv).rstrip("/")
        cfg["ntfy_server"] = srv

    if "ntfy_topic" in updates:
        topic = str(updates.get("ntfy_topic") or "").strip()
        if topic and not _TOPIC_RE.match(topic):
            raise ValueError("ntfy_topic must contain only letters, digits, '.', '_', or '-' (max 128 chars)")
        cfg["ntfy_topic"] = topic

    if "webhook_url" in updates:
        hook = str(updates.get("webhook_url") or "").strip()
        if hook:
            hook = validate_outbound_url(hook)
        cfg["webhook_url"] = hook

    _atomic_write_json(_config_path(), cfg)
    return cfg


def load_state() -> Dict[str, Any]:
    p = _state_path()
    if p.exists():
        try:
            raw = json.loads(p.read_text())
            if isinstance(raw, dict):
                sent_keys = raw.get("sent_keys")
                recent = raw.get("recent_events")
                return {
                    "sent_keys": sent_keys if isinstance(sent_keys, dict) else {},
                    "recent_events": recent if isinstance(recent, list) else [],
                }
        except Exception:
            pass
    return {"sent_keys": {}, "recent_events": []}


def save_state(state: Dict[str, Any]) -> None:
    sent_keys = state.get("sent_keys", {})
    if len(sent_keys) > MAX_DEDUPE_KEYS:
        # Keep the newest MAX_DEDUPE_KEYS entries
        keys_to_keep = list(sent_keys.keys())[-MAX_DEDUPE_KEYS:]
        sent_keys = {k: sent_keys[k] for k in keys_to_keep}
    recent = list(state.get("recent_events", []))[:MAX_RECENT_EVENTS]
    _atomic_write_json(_state_path(), {"sent_keys": sent_keys, "recent_events": recent})


def _sanitize_header(value: str, max_len: int = 160) -> str:
    clean = " ".join(str(value or "").splitlines()).strip()
    clean = clean.encode("ascii", errors="ignore").decode("ascii")
    return clean[:max_len] or "OrbitScan Studio"


async def _send_macos_notification(
    title: str,
    subtitle: str,
    body: str,
    *,
    skip_osascript: bool = False,
) -> Dict[str, Any]:
    if skip_osascript or os.environ.get("ORBITSCAN_SKIP_OSASCRIPT") == "1":
        return {"attempted": False, "ok": True, "skipped": "skip_osascript"}
    if sys.platform != "darwin":
        return {"attempted": False, "ok": False, "skipped": "non_darwin"}

    script = (
        "on run argv\n"
        "  set msg to item 1 of argv\n"
        "  set ttl to item 2 of argv\n"
        "  set sub to item 3 of argv\n"
        '  display notification msg with title ttl subtitle sub sound name "Glass"\n'
        "end run"
    )
    try:
        proc = await process_launcher.create_async_proc(
            [
                "/usr/bin/osascript",
                "-e",
                script,
                "--",
                str(body)[:400],
                str(title)[:120],
                str(subtitle)[:120],
            ],
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        if proc.returncode == 0:
            return {"attempted": True, "ok": True}
        return {
            "attempted": True,
            "ok": False,
            "error": stderr.decode("utf-8", errors="replace").strip()[:200] or f"exit {proc.returncode}",
        }
    except Exception as exc:
        return {"attempted": True, "ok": False, "error": str(exc)[:200]}


async def _send_ntfy_notification(
    server: str,
    topic: str,
    event_type: str,
    title: str,
    body: str,
    url: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        safe_server = validate_outbound_url(server).rstrip("/")
        endpoint = f"{safe_server}/{topic}"
    except ValueError as exc:
        return {"attempted": False, "ok": False, "error": str(exc)[:200]}
    priority = "high" if event_type in ("need_help", "extension_error", "recon_failed", "part_flip_requested", "cad_failed") else "default"
    headers = {
        "Title": _sanitize_header(title),
        "Priority": priority,
        "Tags": EVENT_NTFY_TAGS.get(event_type, "bell"),
    }
    if url and (url.startswith("http://") or url.startswith("https://")):
        headers["Click"] = url
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(endpoint, content=str(body).encode("utf-8"), headers=headers)
            resp.raise_for_status()
        return {"attempted": True, "ok": True, "status_code": resp.status_code}
    except Exception as exc:
        return {"attempted": True, "ok": False, "error": str(exc)[:200]}


async def _send_webhook_notification(
    webhook_url: str,
    event_type: str,
    slug: str,
    title: str,
    body: str,
    url: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        safe_webhook = validate_outbound_url(webhook_url)
    except ValueError as exc:
        return {"attempted": False, "ok": False, "error": str(exc)[:200]}
    summary = f"**{title}** — {body}" + (f"\n{url}" if url else "")
    payload = {
        "source": "orbitscan-studio",
        "event_type": event_type,
        "slug": slug,
        "title": title,
        "body": body,
        "url": url,
        "timestamp": timestamp or _now_iso(),
        # Drop-in compatibility for Slack (`text`) & Discord (`content`) webhooks
        "text": summary,
        "content": summary,
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(safe_webhook, json=payload)
            resp.raise_for_status()
        return {"attempted": True, "ok": True, "status_code": resp.status_code}
    except Exception as exc:
        return {"attempted": True, "ok": False, "error": str(exc)[:200]}


async def notify_event(
    event_type: str,
    slug: str,
    title: str,
    body: str,
    url: Optional[str] = None,
    dedupe_key: Optional[str] = None,
    *,
    skip_osascript: bool = False,
    force: bool = False,
) -> Dict[str, Any]:
    """Deliver a deduplicated notification across enabled channels and record it in history."""
    cfg = load_config()
    now_iso = _now_iso()
    effective_key = dedupe_key or f"{slug}:{event_type}"

    if not force:
        if not cfg.get("enabled", True):
            return {
                "event_type": event_type,
                "slug": slug,
                "title": title,
                "body": body,
                "url": url,
                "timestamp": now_iso,
                "dedupe_key": effective_key,
                "skipped": "notifications_disabled",
                "delivered": False,
                "deduped": False,
                "channels": {},
            }
        toggle_key = EVENT_TOGGLE_KEY.get(event_type)
        if toggle_key and not cfg.get(toggle_key, True):
            return {
                "event_type": event_type,
                "slug": slug,
                "title": title,
                "body": body,
                "url": url,
                "timestamp": now_iso,
                "dedupe_key": effective_key,
                "skipped": f"{toggle_key}_disabled",
                "delivered": False,
                "deduped": False,
                "channels": {},
            }

        async with _get_lock():
            state = load_state()
            if effective_key in state["sent_keys"]:
                return {
                    "event_type": event_type,
                    "slug": slug,
                    "title": title,
                    "body": body,
                    "url": url,
                    "timestamp": now_iso,
                    "dedupe_key": effective_key,
                    "delivered": False,
                    "deduped": True,
                    "channels": {},
                }
            # Reserve key immediately before network/subprocess I/O to prevent concurrent duplicates
            state["sent_keys"][effective_key] = now_iso
            save_state(state)

    subtitle = EVENT_SUBTITLE.get(event_type, "OrbitScan Studio")
    tasks: List[Tuple[str, Awaitable[Dict[str, Any]]]] = []
    if cfg.get("macos_alerts", True):
        tasks.append((
            "macos",
            _send_macos_notification(title, subtitle, body, skip_osascript=skip_osascript),
        ))
    ntfy_topic = str(cfg.get("ntfy_topic") or "").strip()
    if ntfy_topic:
        tasks.append((
            "ntfy",
            _send_ntfy_notification(
                str(cfg.get("ntfy_server") or "https://ntfy.sh"),
                ntfy_topic,
                event_type,
                title,
                body,
                url=url,
            ),
        ))
    webhook_url = str(cfg.get("webhook_url") or "").strip()
    if webhook_url:
        tasks.append((
            "webhook",
            _send_webhook_notification(
                webhook_url,
                event_type,
                slug,
                title,
                body,
                url=url,
                timestamp=now_iso,
            ),
        ))

    channels: Dict[str, Any] = {}
    if tasks:
        results = await asyncio.gather(*(coro for _, coro in tasks), return_exceptions=True)
        for (cname, _), res in zip(tasks, results, strict=True):
            if isinstance(res, Exception):
                channels[cname] = {"attempted": True, "ok": False, "error": str(res)[:200]}
            else:
                channels[cname] = res

    delivered = any(bool(ch.get("ok")) for ch in channels.values())
    event_record = {
        "id": uuid.uuid4().hex[:10],
        "event_type": event_type,
        "slug": slug,
        "title": title,
        "body": body,
        "url": url,
        "timestamp": now_iso,
        "dedupe_key": effective_key,
        "delivered": delivered,
        "deduped": False,
        "channels": channels,
    }

    async with _get_lock():
        state = load_state()
        if not force:
            state["sent_keys"][effective_key] = now_iso
        state["recent_events"].insert(0, event_record)
        state["recent_events"] = state["recent_events"][:MAX_RECENT_EVENTS]
        save_state(state)

    return event_record


def _extract_job_snapshot(job: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "status": str(job.get("status") or ""),
        "updated_at": str(job.get("updated_at") or ""),
        "open_questions_count": int(job.get("open_questions_count") or 0),
        "error": str(job.get("error") or ""),
    }


def reset_status_watcher_state() -> None:
    """Reset in-memory watcher snapshot state (useful for clean unit tests)."""
    global _WATCHER_SEEN, _WATCHER_INITIALIZED
    _WATCHER_SEEN = {}
    _WATCHER_INITIALIZED = False


async def poll_status_once(
    get_jobs_fn: Callable[[], Any],
    *,
    skip_osascript: bool = False,
) -> List[Dict[str, Any]]:
    """Run one status watcher pass; skips alerts on the initial snapshot to prevent startup storms."""
    global _WATCHER_INITIALIZED
    raw = get_jobs_fn()
    if asyncio.iscoroutine(raw) or isinstance(raw, Awaitable):
        raw = await raw
    jobs = raw.get("jobs", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])

    if not _WATCHER_INITIALIZED:
        for job in jobs:
            if isinstance(job, dict) and (job.get("slug") or job.get("job_id")):
                key = str(job.get("slug") or job.get("job_id"))
                _WATCHER_SEEN[key] = _extract_job_snapshot(job)
        _WATCHER_INITIALIZED = True
        return []

    fired: List[Dict[str, Any]] = []
    for job in jobs:
        if not isinstance(job, dict) or not (job.get("slug") or job.get("job_id")):
            continue
        slug = str(job.get("slug") or job.get("job_id"))
        part_name = str(job.get("part_name") or job.get("title") or slug)
        ext_link = job.get("external_url") or job.get("thread_link")
        prev = _WATCHER_SEEN.get(slug)
        cur = _extract_job_snapshot(job)
        prev_status = prev["status"] if prev else None

        if cur["status"] == "need_help" and prev_status != "need_help":
            q_cnt = cur["open_questions_count"]
            q_txt = f"{q_cnt} question(s) waiting" if q_cnt > 0 else "Extension job is waiting for input"
            ev = await notify_event(
                "need_help",
                slug,
                f"OrbitScan: {part_name} needs input",
                f"{q_txt}. Reply inside OrbitScan Studio to continue.",
                url=ext_link,
                dedupe_key=f"{slug}:need_help:{cur['updated_at'] or q_cnt}",
                skip_osascript=skip_osascript,
            )
            fired.append(ev)

        if cur["status"] in ("handoff", "completed") and prev_status not in ("handoff", "completed"):
            ev = await notify_event(
                "handoff",
                slug,
                f"OrbitScan: {part_name} ready",
                "3D export / extension job finished.",
                url=ext_link,
                dedupe_key=f"{slug}:handoff:{cur['updated_at'] or 'done'}",
                skip_osascript=skip_osascript,
            )
            fired.append(ev)

        if cur["status"] == "failed" and prev_status != "failed":
            err_snip = cur["error"][:140] or "Job failed — check OrbitScan Studio for details."
            ev = await notify_event(
                "extension_error",
                slug,
                f"OrbitScan Error: {part_name}",
                err_snip,
                url=ext_link,
                dedupe_key=f"{slug}:failed:{cur['updated_at'] or 'err'}",
                skip_osascript=skip_osascript,
            )
            fired.append(ev)

        _WATCHER_SEEN[slug] = cur

    return fired


def start_status_watcher(
    get_jobs_fn: Callable[[], Any],
    *,
    poll_interval_s: float = 30.0,
) -> asyncio.Task:
    """Start background pipeline status watcher loop."""
    global _WATCHER_TASK
    if _WATCHER_TASK is not None and not _WATCHER_TASK.done():
        return _WATCHER_TASK

    reset_status_watcher_state()

    async def _loop() -> None:
        while True:
            try:
                await poll_status_once(get_jobs_fn)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(max(5.0, float(poll_interval_s)))

    _WATCHER_TASK = asyncio.create_task(_loop(), name="orbitscan-status-watcher")
    return _WATCHER_TASK


async def stop_status_watcher() -> None:
    """Cancel and cleanly await the background status watcher."""
    global _WATCHER_TASK
    task = _WATCHER_TASK
    _WATCHER_TASK = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def get_service_status() -> Dict[str, Any]:
    """Inspect whether the macOS `com.orbitscan.studio` LaunchAgent is installed and loaded."""
    installed = PLIST_PATH.exists()
    loaded = False
    pid: Optional[int] = None
    state_label = "not_installed" if not installed else "installed_stopped"

    if sys.platform == "darwin":
        try:
            domain_target = f"gui/{os.getuid()}/{SERVICE_LABEL}"
            proc = await process_launcher.create_async_proc(
                [
                    "/bin/launchctl",
                    "print",
                    domain_target,
                ],
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
            if proc.returncode == 0:
                loaded = True
                out_txt = stdout.decode("utf-8", errors="replace")
                m_pid = re.search(r"\bpid\s*=\s*(\d+)", out_txt)
                if m_pid:
                    pid = int(m_pid.group(1))
                m_state = re.search(r"\bstate\s*=\s*([a-zA-Z0-9_-]+)", out_txt)
                state_label = m_state.group(1) if m_state else ("running" if pid else "loaded")
        except Exception:
            pass

    port = int(os.environ.get("ORBITSCAN_PORT", "8443"))
    no_tls = os.environ.get("ORBITSCAN_NO_TLS", "0") == "1"
    proto = "http" if no_tls else "https"
    lan_ip = detect_lan_ip()
    install_script = ROOT_DIR / "tools" / "service" / "install_service.sh"
    uninstall_script = ROOT_DIR / "tools" / "service" / "uninstall_service.sh"

    return {
        "installed": installed,
        "loaded": loaded,
        "pid": pid,
        "state": state_label,
        "label": SERVICE_LABEL,
        "plist_path": str(PLIST_PATH),
        "url": f"{proto}://{lan_ip}:{port}",
        "localhost_url": f"{proto}://localhost:{port}",
        "log_out": str(LOG_OUT_PATH),
        "log_err": str(LOG_ERR_PATH),
        "install_command": f"bash {install_script}",
        "uninstall_command": f"bash {uninstall_script}",
    }


router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("/config")
async def api_get_notification_config() -> Dict[str, Any]:
    cfg = load_config()
    state = load_state()
    svc = await get_service_status()
    return {
        "config": cfg,
        "service_status": svc,
        "recent_events": state["recent_events"],
    }


@router.post("/config")
async def api_update_notification_config(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        async with _get_lock():
            cfg = save_config(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state = load_state()
    svc = await get_service_status()
    return {
        "ok": True,
        "config": cfg,
        "service_status": svc,
        "recent_events": state["recent_events"],
    }


@router.post("/test")
async def api_test_notification(payload: Optional[Dict[str, Any]] = Body(default=None)) -> Dict[str, Any]:
    payload = payload or {}
    title = str(payload.get("title") or "OrbitScan Studio Test Alert").strip()[:120]
    body = str(
        payload.get("body")
        or "Alerts are active! You'll be notified when a 3D scan or extension job completes or needs input."
    ).strip()[:400]
    skip_osascript = bool(payload.get("skip_osascript", False))
    svc = await get_service_status()

    event = await notify_event(
        "test",
        "_test",
        title,
        body,
        url=svc.get("url"),
        dedupe_key=f"_test:{uuid.uuid4().hex[:8]}",
        skip_osascript=skip_osascript,
        force=True,
    )
    state = load_state()
    return {
        "ok": True,
        "event": event,
        "config": load_config(),
        "recent_events": state["recent_events"],
    }


@router.post("/clear")
async def api_clear_notification_history() -> Dict[str, Any]:
    """Clear the recent alerts history log while preserving notification configuration."""
    async with _get_lock():
        state = load_state()
        state["recent_events"] = []
        save_state(state)
    return {
        "ok": True,
        "config": load_config(),
        "recent_events": [],
    }
