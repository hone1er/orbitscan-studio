# SPDX-License-Identifier: AGPL-3.0-or-later
"""Isolated tests for OrbitScan Studio's Notification Engine & macOS LaunchAgent scripts."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import notifier

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def isolated_notifier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect notifier storage & plist path into tmp_path so tests never touch real scans/ or LaunchAgents."""
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(notifier, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(notifier, "PLIST_PATH", tmp_path / "com.orbitscan.studio.plist")
    notifier.reset_status_watcher_state()
    yield scans_dir
    notifier.reset_status_watcher_state()


def _make_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(notifier.router)
    return app


def test_notification_config_persistence_and_validation(isolated_notifier: Path, monkeypatch: pytest.MonkeyPatch):
    async def _fake_svc():
        return {
            "installed": False,
            "loaded": False,
            "pid": None,
            "state": "not_installed",
            "label": "com.orbitscan.studio",
            "plist_path": str(notifier.PLIST_PATH),
            "url": "https://127.0.0.1:8443",
            "log_out": str(notifier.LOG_OUT_PATH),
            "log_err": str(notifier.LOG_ERR_PATH),
        }

    monkeypatch.setattr(notifier, "get_service_status", _fake_svc)

    with TestClient(_make_test_app()) as client:
        r0 = client.get("/api/notifications/config")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["config"]["enabled"] is True
        assert d0["config"]["macos_alerts"] is True
        assert d0["config"]["ntfy_server"] == "https://ntfy.sh"
        assert d0["recent_events"] == []
        assert d0["service_status"]["label"] == "com.orbitscan.studio"

        # Update valid fields
        r1 = client.post(
            "/api/notifications/config",
            json={
                "enabled": True,
                "macos_alerts": False,
                "notify_queue": False,
                "ntfy_topic": "orbitscan_test_topic-1",
                "ntfy_server": "https://ntfy.sh/",
                "webhook_url": "https://hooks.example.com/notify",
            },
        )
        assert r1.status_code == 200
        cfg = r1.json()["config"]
        assert cfg["macos_alerts"] is False
        assert cfg["notify_queue"] is False
        assert cfg["ntfy_topic"] == "orbitscan_test_topic-1"
        assert cfg["ntfy_server"] == "https://ntfy.sh"
        assert cfg["webhook_url"] == "https://hooks.example.com/notify"
        assert (isolated_notifier / "_notifier_config.json").exists()

        # Invalid ntfy topic & bad webhook scheme rejected with 400
        assert client.post("/api/notifications/config", json={"ntfy_topic": "bad/topic with spaces"}).status_code == 400
        assert client.post("/api/notifications/config", json={"webhook_url": "ftp://evil.local/x"}).status_code == 400
        assert client.post("/api/notifications/config", json={"ntfy_server": "javascript:alert(1)"}).status_code == 400


def test_osascript_safe_argv_and_channel_delivery_and_dedupe(isolated_notifier: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("ORBITSCAN_SKIP_OSASCRIPT", raising=False)
    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    captured_osascript: List[tuple] = []
    captured_http: List[Dict[str, Any]] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"", b""

    async def _fake_exec(*args, **kwargs):
        captured_osascript.append(args)
        return _FakeProc()

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, content=None, headers=None, json=None):
            captured_http.append({"url": url, "content": content, "headers": headers, "json": json})
            return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    notifier.save_config({
        "enabled": True,
        "macos_alerts": True,
        "ntfy_topic": "orbitscan-alerts",
        "ntfy_server": "https://ntfy.example.com",
        "webhook_url": "https://webhook.example.com/hook",
    })

    # Adversarial characters must be passed via argv, NEVER interpolated into AppleScript code!
    evil_title = 'Part "Bracket" ; do shell script "rm -rf /"'
    evil_body = "Line 1\n'quoted' & $(whoami)"

    ev1 = asyncio.run(
        notifier.notify_event(
            "need_help",
            "evil_bracket",
            evil_title,
            evil_body,
            url="https://127.0.0.1:8443",
            dedupe_key="evil_bracket:need_help:v1",
        )
    )
    assert ev1["delivered"] is True
    assert ev1["deduped"] is False
    assert ev1["channels"]["macos"]["ok"] is True
    assert ev1["channels"]["ntfy"]["ok"] is True
    assert ev1["channels"]["webhook"]["ok"] is True

    # Verify osascript invocation used `on run argv` + `--` separator
    assert len(captured_osascript) == 1
    cmd = captured_osascript[0]
    assert cmd[0] == "/usr/bin/osascript"
    assert cmd[1] == "-e"
    assert "on run argv" in cmd[2]
    assert evil_title not in cmd[2]
    assert evil_body not in cmd[2]
    assert cmd[3] == "--"
    assert cmd[4] == evil_body
    assert cmd[5] == evil_title

    # Verify ntfy + webhook calls
    assert len(captured_http) == 2
    ntfy_call = next(c for c in captured_http if "ntfy.example.com" in c["url"])
    assert ntfy_call["url"] == "https://ntfy.example.com/orbitscan-alerts"
    assert ntfy_call["headers"]["Priority"] == "high"
    assert ntfy_call["headers"]["Click"] == "https://127.0.0.1:8443"

    hook_call = next(c for c in captured_http if "webhook.example.com" in c["url"])
    assert hook_call["json"]["event_type"] == "need_help"
    assert hook_call["json"]["slug"] == "evil_bracket"
    assert "text" in hook_call["json"] and "content" in hook_call["json"]

    # Second call with same dedupe_key MUST be suppressed (zero extra subprocess/HTTP calls)
    ev2 = asyncio.run(
        notifier.notify_event(
            "need_help",
            "evil_bracket",
            evil_title,
            evil_body,
            dedupe_key="evil_bracket:need_help:v1",
        )
    )
    assert ev2["deduped"] is True
    assert ev2["delivered"] is False
    assert len(captured_osascript) == 1
    assert len(captured_http) == 2

    # Disabled event toggle suppresses delivery
    notifier.save_config({"notify_queue": False})
    ev3 = asyncio.run(
        notifier.notify_event("queue_started", "next_part", "Queued", "Started", dedupe_key="next:q1")
    )
    assert ev3["delivered"] is False
    assert ev3["skipped"] == "notify_queue_disabled"


def test_test_endpoint_and_status_watcher_transitions(isolated_notifier: Path, monkeypatch: pytest.MonkeyPatch):
    async def _fake_svc():
        return {
            "installed": True,
            "loaded": True,
            "pid": 12345,
            "state": "running",
            "label": "com.orbitscan.studio",
            "plist_path": str(notifier.PLIST_PATH),
            "url": "https://127.0.0.1:8443",
            "log_out": str(notifier.LOG_OUT_PATH),
            "log_err": str(notifier.LOG_ERR_PATH),
        }

    monkeypatch.setattr(notifier, "get_service_status", _fake_svc)

    # 1. /api/notifications/test with skip_osascript records in recent_events
    with TestClient(_make_test_app()) as client:
        r_test = client.post("/api/notifications/test", json={"skip_osascript": True})
        assert r_test.status_code == 200
        body = r_test.json()
        assert body["ok"] is True
        assert body["event"]["event_type"] == "test"
        assert len(body["recent_events"]) == 1

    # 2. Status watcher skips initial historical snapshot, then alerts on NEW transitions only
    current_jobs: List[Dict[str, Any]] = [
        {
            "slug": "historical_part",
            "part_name": "Historical Part",
            "status": "handoff",
            "updated_at": "2026-12-01T10:00:00",
        },
        {
            "slug": "active_bracket",
            "part_name": "Active Bracket",
            "status": "started",
            "updated_at": "2026-12-12T15:00:00",
        },
        {
            "slug": "failing_bracket",
            "part_name": "Failing Bracket",
            "status": "started",
            "updated_at": "2026-12-12T15:00:00",
        },
    ]

    # First poll: initial snapshot -> 0 alerts
    fired0 = asyncio.run(notifier.poll_status_once(lambda: {"jobs": current_jobs}, skip_osascript=True))
    assert fired0 == []

    # Second poll: unchanged -> 0 alerts
    fired1 = asyncio.run(notifier.poll_status_once(lambda: {"jobs": current_jobs}, skip_osascript=True))
    assert fired1 == []

    # Transition active_bracket -> need_help
    current_jobs[1]["status"] = "need_help"
    current_jobs[1]["open_questions_count"] = 2
    current_jobs[1]["updated_at"] = "2026-12-12T15:05:00"
    fired2 = asyncio.run(notifier.poll_status_once(lambda: {"jobs": current_jobs}, skip_osascript=True))
    assert [e["event_type"] for e in fired2] == ["need_help"]

    # Transition active_bracket -> handoff and failing_bracket -> failed (extension_error)
    current_jobs[1]["status"] = "handoff"
    current_jobs[1]["updated_at"] = "2026-12-12T15:20:00"
    current_jobs[2]["status"] = "failed"
    current_jobs[2]["error"] = "Extension worker exited with code 1"
    current_jobs[2]["updated_at"] = "2026-12-12T15:20:00"
    fired3 = asyncio.run(notifier.poll_status_once(lambda: {"jobs": current_jobs}, skip_osascript=True))
    assert sorted(e["event_type"] for e in fired3) == ["extension_error", "handoff"]

    # Repeating the same poll fires nothing new
    fired4 = asyncio.run(notifier.poll_status_once(lambda: {"jobs": current_jobs}, skip_osascript=True))
    assert fired4 == []


def test_get_service_status_parses_launchctl(isolated_notifier: Path, monkeypatch: pytest.MonkeyPatch):
    notifier.PLIST_PATH.write_text("<plist/>")

    class _FakeProc:
        returncode = 0

        async def communicate(self):
            return b"gui/501/com.orbitscan.studio = {\n\tstate = running\n\tpid = 42424\n}\n", b""

    async def _fake_exec(*args, **kwargs):
        return _FakeProc()

    monkeypatch.setattr(notifier.sys, "platform", "darwin")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    st = asyncio.run(notifier.get_service_status())
    assert st["installed"] is True
    assert st["loaded"] is True
    assert st["pid"] == 42424
    assert st["state"] == "running"
    assert st["label"] == "com.orbitscan.studio"


@pytest.mark.skipif(
    sys.platform != "darwin" or not (ROOT / ".venv" / "bin" / "python").exists(),
    reason="macOS LaunchAgent plutil/.venv dry-run check",
)
def test_install_service_script_dry_run_and_plutil_lint():
    install_sh = ROOT / "tools" / "service" / "install_service.sh"
    uninstall_sh = ROOT / "tools" / "service" / "uninstall_service.sh"
    assert install_sh.exists()
    assert uninstall_sh.exists()

    proc = subprocess.run(
        ["bash", str(install_sh), "--dry-run"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"install_service.sh --dry-run failed: {proc.stderr}"
    assert "Dry-run OK (plist valid)" in proc.stdout
    assert "com.orbitscan.studio" in proc.stdout
    assert ".venv/bin/python" in proc.stdout
    assert "<string>8443</string>" in proc.stdout
    assert "<key>RunAtLoad</key>" in proc.stdout
    assert "<key>KeepAlive</key>" in proc.stdout
    assert "orbitscan-studio.out.log" in proc.stdout


def test_main_server_mounts_notifications_and_skips_bg_loops_under_pytest(
    isolated_notifier: Path, monkeypatch: pytest.MonkeyPatch
):
    from backend.server import app as main_app

    async def _fake_svc():
        return {
            "installed": False,
            "loaded": False,
            "pid": None,
            "state": "not_installed",
            "label": "com.orbitscan.studio",
            "plist_path": str(notifier.PLIST_PATH),
            "url": "https://127.0.0.1:8443",
            "log_out": str(notifier.LOG_OUT_PATH),
            "log_err": str(notifier.LOG_ERR_PATH),
        }

    monkeypatch.setattr(notifier, "get_service_status", _fake_svc)

    with TestClient(main_app) as client:
        # Background loops must NOT start under pytest
        assert notifier._WATCHER_TASK is None
        r_ext = client.get("/api/extensions")
        assert r_ext.status_code == 200
        assert "extensions" in r_ext.json()
        r = client.get("/api/notifications/config")
        assert r.status_code == 200
        assert "config" in r.json() and "service_status" in r.json()


def test_ntfy_uses_high_priority_for_part_flip_and_cad_failed(monkeypatch: pytest.MonkeyPatch):
    captured: list[dict] = []

    class _FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

    class _FakeClient:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def post(self, url, content=None, headers=None):
            captured.append({"url": url, "headers": dict(headers or {}), "content": content})
            return _FakeResp()

    monkeypatch.setattr(notifier.httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(notifier, "validate_outbound_url", lambda u: u)

    for ev_type, expected_prio in (
        ("part_flip_requested", "high"),
        ("cad_failed", "high"),
        ("printer_dispatch", "default"),
    ):
        res = asyncio.run(
            notifier._send_ntfy_notification("https://ntfy.sh", "orbitscan-test", ev_type, "Title", "Body")
        )
        assert res["ok"] is True
        assert captured[-1]["headers"]["Priority"] == expected_prio

