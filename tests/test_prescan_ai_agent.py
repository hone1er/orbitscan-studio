# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the real AI-driven Pre-Scan Setup agent (`backend/prescan_agent.py`).

Verifies multimodal tool-calling across Gemini, Anthropic, and OpenAI-compatible
providers, T3 Code harness launch/polling, External MCP Agent handoff, and strict
no-deterministic-fallback guarantees.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient
import httpx
import pytest

import backend.notifier as notifier
import backend.prescan_agent as prescan_agent
import backend.prescan_setup_routes as prescan_routes
import backend.server as server
from tests.test_prescan_setup_routes import (
    _install_auto_probe_upload_broadcast,
    _make_jpeg_bytes,
    _setup_isolated_server,
    _wait_until,
)


def _write_agent_config(scans_dir: Path, cfg: Dict[str, Any]) -> None:
    scans_dir.mkdir(parents=True, exist_ok=True)
    (scans_dir / "_cad_agent_config.json").write_text(json.dumps(cfg), encoding="utf-8")


def _wait_prescan_done(sid: str, *, timeout_s: float = 10.0) -> None:
    _wait_until(
        lambda: (
            server.hub.prescan_setup_tasks.get(sid) is None
            or server.hub.prescan_setup_tasks[sid].done()
        ),
        timeout_s=timeout_s,
    )


class _MockAsyncClient:
    """Drop-in replacement for `build_hardened_async_client` recording requests & returning queued responses."""

    def __init__(self, handler: Any, recorded: List[Dict[str, Any]]) -> None:
        self._handler = handler
        self._recorded = recorded

    async def __aenter__(self) -> _MockAsyncClient:
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False

    async def post(self, url: str, headers: Optional[Dict[str, str]] = None, json: Any = None) -> httpx.Response:
        self._recorded.append({"url": str(url), "headers": dict(headers or {}), "json": json})
        return self._handler(len(self._recorded) - 1, str(url), headers or {}, json)


def test_gemini_multimodal_tool_loop_sends_probe_image_and_launches_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _write_agent_config(
        scans_dir,
        {
            "ai_provider": "google_gemini",
            "model": "gemini-4-neon",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": "fake-gem-key-123",
            "provider_credentials": {
                "google_gemini": {
                    "api_key": "fake-gem-key-123",
                    "base_url": "https://generativelanguage.googleapis.com/v1beta",
                }
            },
        },
    )
    (scans_dir / "_rig_calibration.json").write_text(json.dumps({"valid": True}), encoding="utf-8")
    part_jpg = _make_jpeg_bytes(width=320, height=240, bg_rgb=(220, 220, 220), fg_box=(110, 80, 210, 160))
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events, jpeg_factory=lambda _m: part_jpg)

    recorded: List[Dict[str, Any]] = []
    launched: List[Dict[str, Any]] = []

    def _gemini_handler(turn: int, url: str, headers: Dict[str, str], body: Dict[str, Any]) -> httpx.Response:
        assert url.startswith("https://generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent")
        assert headers.get("x-goog-api-key") == "fake-gem-key-123"
        if turn == 0:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "probe_prescan_view",
                                            "args": {"turntable_deg": 0.0, "arm_deg": 25.0, "zoom_factor": 1.0, "settle_ms": 0},
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        if turn == 1:
            # Verify the captured probe JPEG was attached as inlineData in the next user turn!
            last_parts = body["contents"][-1]["parts"]
            assert any("inlineData" in p and p["inlineData"]["mimeType"] == "image/jpeg" for p in last_parts)
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"functionCall": {"name": "run_prescan_optics_analysis", "args": {}}}
                                ]
                            }
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "Zoomed cleanly to 1.73× with manual focus 0.48."},
                                {
                                    "functionCall": {
                                        "name": "apply_prescan_optics",
                                        "args": {
                                            "zoom_factor": 1.73,
                                            "focus_mode": "manual",
                                            "focus_position": 0.48,
                                            "torch": False,
                                            "auto_torch": True,
                                            "ev_bias": 0.0,
                                            "notes": "AI visual framing locked 1.73×",
                                            "start_queued_scan": True,
                                        },
                                    }
                                },
                            ]
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(
        prescan_agent,
        "build_hardened_async_client",
        lambda timeout=None: _MockAsyncClient(_gemini_handler, recorded),
    )

    async def _fake_start(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        launched.append({"session_id": session_id, "payload": dict(payload)})
        return {"status": "running", "session_id": session_id}

    monkeypatch.setitem(prescan_routes._CTX, "start_auto_scan", _fake_start)

    with TestClient(server.app) as client:
        sid = client.post(
            "/api/sessions",
            json={"name": "Gemini Bracket", "auto_pipeline": {"ai_prescan_setup": True}},
        ).json()["id"]

        r = client.post(
            f"/api/sessions/{sid}/auto-scan/start",
            json={"elevation_angles": [25.0, 50.0], "shots_per_ring": 6, "settle_ms": 0},
        )
        assert r.status_code == 200, r.text
        assert r.json()["ai_provider"] == "google_gemini"
        assert r.json()["ai_model"] == "gemini-4-neon"
        _wait_prescan_done(sid)

        st = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        assert st["status"] == "completed", st
        assert st["prescan_setup"]["ai_provider"] == "google_gemini"
        assert st["prescan_setup"]["ai_model"] == "gemini-4-neon"
        assert st["prescan_setup"]["agent_rounds"] == 3
        assert "1.73×" in st["prescan_setup"]["agent_summary"]
        assert st["prescan_optics_plan"]["zoom_factor"] == 1.73
        assert st["prescan_optics_plan"]["focus_position"] == 0.48
        assert len(recorded) == 3
        assert len(launched) == 1
        assert launched[0]["payload"]["skip_prescan_setup"] is True


def test_anthropic_multimodal_tool_result_requests_calibration_with_planned_optics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _write_agent_config(
        scans_dir,
        {
            "ai_provider": "anthropic",
            "model": "claude-sonnet-5-6",
            "base_url": "https://api.anthropic.com",
            "api_key": "fake-ant-key-456",
            "provider_credentials": {
                "anthropic": {
                    "api_key": "fake-ant-key-456",
                    "base_url": "https://api.anthropic.com",
                }
            },
        },
    )
    part_jpg = _make_jpeg_bytes(width=240, height=180, fg_box=(80, 60, 160, 120))
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events, jpeg_factory=lambda _m: part_jpg)
    monkeypatch.setattr(notifier, "notify_event", lambda *a, **kw: asyncio.sleep(0, result={"ok": True}))

    recorded: List[Dict[str, Any]] = []
    launched: List[Dict[str, Any]] = []

    def _ant_handler(turn: int, url: str, headers: Dict[str, str], body: Dict[str, Any]) -> httpx.Response:
        assert url == "https://api.anthropic.com/v1/messages"
        assert headers.get("x-api-key") == "fake-ant-key-456"
        if len(body["messages"]) == 1:
            return httpx.Response(
                200,
                json={
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu_1",
                            "name": "probe_prescan_view",
                            "input": {"zoom_factor": 1.0, "include_cv_metrics": False, "settle_ms": 0},
                        }
                    ]
                },
            )
        # Verify multimodal tool_result with both text and image blocks
        tool_res = body["messages"][-1]["content"][0]
        assert tool_res["type"] == "tool_result"
        assert any(c["type"] == "image" and c["source"]["media_type"] == "image/jpeg" for c in tool_res["content"])
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": "2.42× hides markers — requesting optional calibration."},
                    {
                        "type": "tool_use",
                        "id": "tu_2",
                        "name": "request_part_removal_calibration",
                        "input": {
                            "reason": "2.42× crops out the perimeter ArUco markers.",
                            "allow_override": True,
                            "planned_optics": {
                                "zoom_factor": 2.42,
                                "focus_mode": "manual",
                                "focus_position": 0.54,
                                "focus_bracket_count": 3,
                                "focus_bracket_positions": [0.40, 0.54, 0.68],
                                "torch": True,
                                "auto_torch": False,
                                "ev_bias": -0.2,
                                "capture_profile": "close_2x_telephoto",
                                "notes": "Agent visual plan 2.42×",
                            },
                        },
                    },
                ]
            },
        )

    monkeypatch.setattr(
        prescan_agent,
        "build_hardened_async_client",
        lambda timeout=None: _MockAsyncClient(_ant_handler, recorded),
    )

    async def _fake_start(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        launched.append({"session_id": session_id, "payload": dict(payload)})
        return {"status": "running", "session_id": session_id}

    monkeypatch.setitem(prescan_routes._CTX, "start_auto_scan", _fake_start)

    with TestClient(server.app) as client:
        # Flow A: part_removed -> part_replaced preserves agent's planned_optics
        sid = client.post(
            "/api/sessions",
            json={"name": "Anthropic Macro", "auto_pipeline": {"ai_prescan_setup": True}},
        ).json()["id"]
        assert client.post(f"/api/sessions/{sid}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_prescan_done(sid)

        st = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        assert st["status"] == "awaiting_part_removal"
        assert st["prescan_setup"]["recommended_plan"]["zoom_factor"] == 2.42
        assert st["prescan_setup"]["probes"][0]["analysis"]["cv_metrics_skipped"] is True

        r_rem = client.post(f"/api/sessions/{sid}/prescan-setup/calibration-ack", json={"action": "part_removed", "settle_ms": 0})
        assert r_rem.status_code == 200
        r_rep = client.post(f"/api/sessions/{sid}/prescan-setup/calibration-ack", json={"action": "part_replaced"})
        assert r_rep.status_code == 200
        assert r_rep.json()["applied_plan"]["zoom_factor"] == 2.42
        assert r_rep.json()["applied_plan"]["focus_bracket_count"] == 3
        assert len(launched) == 1

        # Flow B: override_skip launches immediately with agent's planned_optics
        sid_b = client.post(
            "/api/sessions",
            json={"name": "Anthropic Override", "auto_pipeline": {"ai_prescan_setup": True}},
        ).json()["id"]
        assert client.post(f"/api/sessions/{sid_b}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_prescan_done(sid_b)
        r_ov = client.post(f"/api/sessions/{sid_b}/prescan-setup/calibration-ack", json={"action": "override_skip"})
        assert r_ov.status_code == 200
        assert r_ov.json()["applied_plan"]["zoom_factor"] == 2.42
        assert r_ov.json()["applied_plan"]["calibration_overridden"] is True
        assert len(launched) == 2


def test_openai_followup_image_url_and_estop_resets_optics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, fake_rig, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _write_agent_config(
        scans_dir,
        {
            "ai_provider": "openai",
            "model": "gpt-4o",
            "base_url": "https://api.openai.com/v1",
            "api_key": "fake-oai-key-789",
            "provider_credentials": {
                "openai": {"api_key": "fake-oai-key-789", "base_url": "https://api.openai.com/v1"}
            },
        },
    )
    part_jpg = _make_jpeg_bytes(width=200, height=150, fg_box=(60, 45, 140, 105))
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events, jpeg_factory=lambda _m: part_jpg)

    seen_image_url = False

    def _oai_handler(turn: int, _url: str, _headers: Dict[str, str], body: Dict[str, Any]) -> httpx.Response:
        nonlocal seen_image_url
        if turn == 0:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "probe_prescan_view",
                                            "arguments": json.dumps({"zoom_factor": 1.65, "keep_optics": True, "settle_ms": 0}),
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        # Confirm probe JPEG arrived as OpenAI image_url data URI in follow-up user message
        last_msg = body["messages"][-1]
        assert last_msg["role"] == "user"
        assert any(
            c.get("type") == "image_url" and str(c.get("image_url", {}).get("url", "")).startswith("data:image/jpeg;base64,")
            for c in last_msg["content"]
        )
        seen_image_url = True
        # Simulate user hitting Emergency Stop right before next tool call
        fake_rig._stop_requested = True
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "apply_prescan_optics",
                                        "arguments": json.dumps({"zoom_factor": 1.65, "start_queued_scan": True}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(
        prescan_agent,
        "build_hardened_async_client",
        lambda timeout=None: _MockAsyncClient(_oai_handler, []),
    )

    with TestClient(server.app) as client:
        sid = client.post(
            "/api/sessions",
            json={"name": "OpenAI EStop", "auto_pipeline": {"ai_prescan_setup": True}},
        ).json()["id"]
        assert client.post(f"/api/sessions/{sid}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_prescan_done(sid)

        assert seen_image_url is True
        st = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        assert st["status"] == "cancelled"
        assert st["prescan_setup"]["pending_scan_payload"] is None
        assert any(e["msg"] == {"type": "set_zoom", "zoom": 1.0} for e in ws_events[-6:])
        assert any(e["msg"] == {"type": "set_torch", "enabled": False} for e in ws_events[-6:])


def test_no_deterministic_fallback_on_missing_key_error_exit_or_disabled_harness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)

    with TestClient(server.app) as client:
        # 1. Harness (t3_code) with ORBITSCAN_ALLOW_CAD_CODE_EXEC=0 -> HTTP 409 fail-closed
        monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "0")
        _write_agent_config(scans_dir, {"ai_provider": "t3_code", "model": "antigravity:gemini-4-neon"})
        sid_h = client.post("/api/sessions", json={"name": "Harness Blocked", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        r_h = client.post(f"/api/sessions/{sid_h}/auto-scan/start", json={"settle_ms": 0})
        assert r_h.status_code == 409
        assert "ORBITSCAN_ALLOW_CAD_CODE_EXEC" in r_h.json()["detail"]
        assert client.get(f"/api/sessions/{sid_h}/prescan-setup/status").json()["status"] == "failed"

        # 2. Missing API key on cloud provider -> HTTP 400 fail-closed
        _write_agent_config(scans_dir, {"ai_provider": "google_gemini", "model": "gemini-4-neon", "api_key": ""})
        sid_k = client.post("/api/sessions", json={"name": "Missing Key", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        r_k = client.post(f"/api/sessions/{sid_k}/auto-scan/start", json={"settle_ms": 0})
        assert r_k.status_code == 400
        assert "API key" in r_k.json()["detail"]
        assert client.get(f"/api/sessions/{sid_k}/prescan-setup/status").json()["status"] == "failed"

        # 3. Cloud HTTP 500 error -> status='failed' & optics reset (zero silent CV fallback!)
        _write_agent_config(
            scans_dir,
            {
                "ai_provider": "google_gemini",
                "model": "gemini-4-neon",
                "base_url": "https://generativelanguage.googleapis.com/v1beta",
                "api_key": "fake-key",
                "provider_credentials": {
                    "google_gemini": {"api_key": "fake-key", "base_url": "https://generativelanguage.googleapis.com/v1beta"}
                },
            },
        )
        monkeypatch.setattr(
            prescan_agent,
            "build_hardened_async_client",
            lambda timeout=None: _MockAsyncClient(lambda *_a: httpx.Response(500, text="boom"), []),
        )
        sid_e = client.post("/api/sessions", json={"name": "HTTP Error", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        ws_events.clear()
        assert client.post(f"/api/sessions/{sid_e}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_prescan_done(sid_e)
        st_e = client.get(f"/api/sessions/{sid_e}/prescan-setup/status").json()
        assert st_e["status"] == "failed"
        assert st_e["prescan_optics_plan"] is None

        # 4. Model exits with text only (never calls apply/request-calibration) -> failed, no silent fallback!
        monkeypatch.setattr(
            prescan_agent,
            "build_hardened_async_client",
            lambda timeout=None: _MockAsyncClient(
                lambda *_a: httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Looks fine!"}]}}]}),
                [],
            ),
        )
        sid_t = client.post("/api/sessions", json={"name": "No Tool Call", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        assert client.post(f"/api/sessions/{sid_t}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_prescan_done(sid_t)
        st_t = client.get(f"/api/sessions/{sid_t}/prescan-setup/status").json()
        assert st_t["status"] == "failed"
        assert "no deterministic fallback" in st_t["prescan_setup"]["error"].lower()


def test_t3_code_harness_launches_thread_and_waits_for_mcp_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    _write_agent_config(scans_dir, {"ai_provider": "t3_code", "model": "antigravity:gemini-4-neon"})
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)
    monkeypatch.setattr("backend.cad_agent.providers._find_t3_bin", lambda: "/usr/local/bin/t3")

    launched: List[Dict[str, Any]] = []

    async def _fake_start(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        launched.append({"session_id": session_id, "payload": dict(payload)})
        return {"status": "running"}

    monkeypatch.setitem(prescan_routes._CTX, "start_auto_scan", _fake_start)

    class _FakeProc:
        def __init__(self, rc: int, stdout: str, stderr: str = "") -> None:
            self.returncode = rc
            self.stdout = stdout
            self.stderr = stderr

    cmds: List[List[str]] = []

    def _fake_run_cmd(cmd: List[str], **_kw: Any) -> _FakeProc:
        cmds.append(list(cmd))
        if cmd[1:3] == ["thread", "start"]:
            return _FakeProc(0, json.dumps({"threadId": "thr_prescan_1", "link": "t3-thread://demo/thr_prescan_1"}))
        if cmd[1:3] == ["thread", "show"]:
            return _FakeProc(
                0,
                json.dumps(
                    {
                        "thread": {"status": "completed", "link": "t3-thread://demo/thr_prescan_1"},
                        "messages": [{"role": "assistant", "text": "Applied 1.91× via MCP."}],
                    }
                ),
            )
        return _FakeProc(0, "{}")

    monkeypatch.setattr(prescan_agent, "_run_cmd", _fake_run_cmd)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "T3 Part", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        r = client.post(f"/api/sessions/{sid}/auto-scan/start", json={"settle_ms": 0})
        assert r.status_code == 200
        assert r.json()["ai_provider"] == "t3_code"

        # Wait until thread_id is written, then simulate the external T3 agent calling apply over MCP
        _wait_until(lambda: bool(client.get(f"/api/sessions/{sid}/prescan-setup/status").json()["prescan_setup"].get("agent_thread_id")))
        r_apply = client.post(
            f"/api/sessions/{sid}/prescan-setup/apply",
            json={"zoom_factor": 1.91, "focus_mode": "auto", "start_queued_scan": True, "notes": "T3 visual check"},
        )
        assert r_apply.status_code == 200
        _wait_prescan_done(sid)

        st = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        assert st["status"] == "completed"
        assert st["prescan_setup"]["agent_thread_id"] == "thr_prescan_1"
        assert st["prescan_setup"]["agent_thread_link"] == "t3-thread://demo/thr_prescan_1"
        assert st["prescan_optics_plan"]["zoom_factor"] == 1.91
        assert (scans_dir / sid / "prescan_probes" / "mcp.json").is_file()
        assert (scans_dir / sid / "prescan_probes" / "prescan_prompt.md").is_file()
        assert any(c[1:3] == ["thread", "start"] for c in cmds)
        assert len(launched) == 1


def test_external_agent_writes_mcp_bundle_and_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _write_agent_config(scans_dir, {"ai_provider": "external_agent", "model": "external-mcp-agent"})
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)

    launched: List[Dict[str, Any]] = []

    async def _fake_start(session_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        launched.append({"session_id": session_id, "payload": dict(payload)})
        return {"status": "running"}

    monkeypatch.setitem(prescan_routes._CTX, "start_auto_scan", _fake_start)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "External MCP Part", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        r = client.post(f"/api/sessions/{sid}/auto-scan/start", json={"settle_ms": 0})
        assert r.status_code == 200
        st = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        assert st["status"] == "awaiting_agent"
        assert st["active"] is True
        assert st["ai_provider"] == "external_agent"

        mcp_path = scans_dir / sid / "prescan_probes" / "mcp.json"
        prompt_path = scans_dir / sid / "prescan_probes" / "prescan_prompt.md"
        assert mcp_path.is_file() and prompt_path.is_file()
        mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
        assert list(mcp_data["mcpServers"].keys()) == ["orbitscan-mesh"]

        # External agent calls /probe and /apply over MCP while status is awaiting_agent
        r_probe = client.post(f"/api/sessions/{sid}/prescan-setup/probe", json={"zoom_factor": 1.37, "settle_ms": 0})
        assert r_probe.status_code == 200
        assert r_probe.json()["probe"]["image_path"].startswith(f"scans/{sid}/prescan_probes/")

        r_apply = client.post(
            f"/api/sessions/{sid}/prescan-setup/apply",
            json={"zoom_factor": 1.37, "start_queued_scan": True},
        )
        assert r_apply.status_code == 200
        assert client.get(f"/api/sessions/{sid}/prescan-setup/status").json()["status"] == "completed"
        assert len(launched) == 1
        assert launched[0]["payload"]["skip_prescan_setup"] is True


def test_direct_vlm_streams_reasoning_and_injects_live_steering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    _write_agent_config(
        scans_dir,
        {
            "ai_provider": "google_gemini",
            "model": "gemini-4-neon",
            "base_url": "https://generativelanguage.googleapis.com/v1beta",
            "api_key": "fake-gem-steer",
            "provider_credentials": {
                "google_gemini": {
                    "api_key": "fake-gem-steer",
                    "base_url": "https://generativelanguage.googleapis.com/v1beta",
                }
            },
        },
    )
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)

    seen_steer = False
    recorded: List[Dict[str, Any]] = []

    def _handler(turn: int, _url: str, _headers: Dict[str, str], body: Dict[str, Any]) -> httpx.Response:
        nonlocal seen_steer
        if turn == 0:
            # Queue a live operator message during round 1 before tool execution finishes
            sess_files = list(scans_dir.glob("*/session.json"))
            assert sess_files
            sd = json.loads(sess_files[0].read_text(encoding="utf-8"))
            ps = sd["prescan_setup"]
            ps.setdefault("pending_user_messages", []).append(
                {"id": "usr_steer_1", "text": "Keep torch OFF on the glossy cowl", "ts": 1.0, "delivered": False}
            )
            ps.setdefault("chat_events", []).append(
                {
                    "id": "usr_steer_1",
                    "type": "user",
                    "sender": "You",
                    "text": "Keep torch OFF on the glossy cowl",
                    "delivery_mode": "queued_next_round",
                    "delivery_tag": "Queued for agent (next turn)",
                }
            )
            sess_files[0].write_text(json.dumps(sd), encoding="utf-8")
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"text": "Checking initial framing at 1.0×."},
                                    {"functionCall": {"name": "prescan_setup_status", "args": {}}},
                                ]
                            }
                        }
                    ]
                },
            )
        last_parts = body["contents"][-1]["parts"]
        if any("Keep torch OFF on the glossy cowl" in str(p.get("text") or "") for p in last_parts):
            seen_steer = True
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "Got it — keeping torch OFF and locking 0.50×."},
                                {
                                    "functionCall": {
                                        "name": "apply_prescan_optics",
                                        "args": {"zoom_factor": 0.5, "focus_mode": "auto", "torch": False, "auto_torch": False},
                                    }
                                },
                            ]
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(
        prescan_agent,
        "build_hardened_async_client",
        lambda timeout=None: _MockAsyncClient(_handler, recorded),
    )

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Steer Part", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        assert client.post(f"/api/sessions/{sid}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_prescan_done(sid)

        assert seen_steer is True
        st = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()
        evs = st["prescan_setup"]["chat_events"]
        assert any("Checking initial framing" in str(e.get("text") or "") for e in evs if e.get("type") == "assistant")
        assert any("keeping torch OFF" in str(e.get("text") or "") for e in evs if e.get("type") == "assistant")
        usr_ev = next(e for e in evs if e.get("id") == "usr_steer_1")
        assert usr_ev["delivery_tag"] == "Delivered to agent"


def test_t3_code_streams_messages_and_extends_timeout_on_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    monkeypatch.delenv("ORBITSCAN_PRESCAN_AGENT_TIMEOUT_S", raising=False)
    _write_agent_config(scans_dir, {"ai_provider": "t3_code", "model": "antigravity:gemini-4-neon"})
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)
    monkeypatch.setattr("backend.cad_agent.providers._find_t3_bin", lambda: "/usr/local/bin/t3")

    # Verify deadline extension math directly
    soft, hard = prescan_agent._resolve_prescan_deadlines(100.0)
    assert soft == 100.0 + prescan_agent.DEFAULT_PRESCAN_AGENT_TIMEOUT_S
    assert hard == 100.0 + prescan_agent.MAX_PRESCAN_AGENT_TIMEOUT_S
    monkeypatch.setenv("ORBITSCAN_PRESCAN_AGENT_TIMEOUT_S", "5")
    s_short, h_short = prescan_agent._resolve_prescan_deadlines(100.0)
    assert s_short == 105.0 and h_short == 105.0
    monkeypatch.delenv("ORBITSCAN_PRESCAN_AGENT_TIMEOUT_S", raising=False)

    show_calls = 0

    class _FakeProc:
        def __init__(self, rc: int, stdout: str, stderr: str = "") -> None:
            self.returncode = rc
            self.stdout = stdout
            self.stderr = stderr

    def _fake_run_cmd(cmd: List[str], **_kw: Any) -> _FakeProc:
        nonlocal show_calls
        if cmd[1:3] == ["thread", "start"]:
            return _FakeProc(0, json.dumps({"threadId": "thr_stream_1", "link": "t3-thread://demo/thr_stream_1"}))
        if cmd[1:3] == ["thread", "show"]:
            show_calls += 1
            msgs = [
                {"role": "user", "text": "Initial prompt (ignored)"},
                {"role": "assistant", "text": "Probing 0.65× first to check cowl margins."},
                {"role": "user", "text": "Also watch the top nose tip."},
            ]
            return _FakeProc(
                0,
                json.dumps(
                    {
                        "thread": {"status": "running", "activeRunId": "run_1", "itemCount": show_calls + 2},
                        "messages": msgs,
                    }
                ),
            )
        return _FakeProc(0, "{}")

    monkeypatch.setattr(prescan_agent, "_run_cmd", _fake_run_cmd)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "T3 Stream", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        assert client.post(f"/api/sessions/{sid}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_until(
            lambda: any(
                "Probing 0.65×" in str(e.get("text") or "")
                for e in client.get(f"/api/sessions/{sid}/prescan-setup/status").json()["prescan_setup"]["chat_events"]
            ),
            timeout_s=8.0,
        )
        evs = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()["prescan_setup"]["chat_events"]
        assert any(e.get("type") == "user" and "top nose tip" in str(e.get("text") or "") for e in evs)
        assert not any("Initial prompt" in str(e.get("text") or "") for e in evs)
        assert client.post(f"/api/sessions/{sid}/prescan-setup/apply", json={"zoom_factor": 0.5, "focus_mode": "auto"}).status_code == 200
        _wait_prescan_done(sid)


def test_claude_code_stream_json_emits_assistant_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scans_dir, _, ws_events = _setup_isolated_server(tmp_path, monkeypatch)
    monkeypatch.setenv("ORBITSCAN_ALLOW_CAD_CODE_EXEC", "1")
    _write_agent_config(scans_dir, {"ai_provider": "claude_code", "model": "sonnet"})
    _install_auto_probe_upload_broadcast(monkeypatch, ws_events)
    monkeypatch.setattr("backend.cad_agent.providers._find_claude_bin", lambda: "/usr/local/bin/claude")

    class _FakeStream:
        def __init__(self, lines: List[bytes]) -> None:
            self._lines = list(lines)

        async def readline(self) -> bytes:
            if not self._lines:
                return b""
            await asyncio.sleep(0)
            return self._lines.pop(0)

    class _FakeSubproc:
        def __init__(self, sid_ref: str) -> None:
            self._sid = sid_ref
            self.returncode: Optional[int] = None
            self.stdout = _FakeStream(
                [
                    (json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "Inspecting probe frame via Claude Code."}]}}) + "\n").encode("utf-8"),
                    (json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu_r1", "name": "Read", "input": {"file_path": "/tmp/probe.jpg"}}]}} ) + "\n").encode("utf-8"),
                    (json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tu_p1", "name": "mcp__orbitscan-mesh__probe_prescan_view", "input": {"zoom_factor": 1.0}}]}}) + "\n").encode("utf-8"),
                ]
            )
            self.stderr = _FakeStream([])

        async def wait(self) -> int:
            self.returncode = 0
            return 0

        def terminate(self) -> None:
            self.returncode = 0

        def kill(self) -> None:
            self.returncode = -9

    async def _fake_create_subproc(*_a: Any, **_kw: Any) -> _FakeSubproc:
        return _FakeSubproc("x")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_create_subproc)

    with TestClient(server.app) as client:
        sid = client.post("/api/sessions", json={"name": "Claude Stream", "auto_pipeline": {"ai_prescan_setup": True}}).json()["id"]
        assert client.post(f"/api/sessions/{sid}/auto-scan/start", json={"settle_ms": 0}).status_code == 200
        _wait_until(
            lambda: any(
                "Inspecting probe frame" in str(e.get("text") or "")
                for e in client.get(f"/api/sessions/{sid}/prescan-setup/status").json()["prescan_setup"]["chat_events"]
            ),
            timeout_s=8.0,
        )
        evs = client.get(f"/api/sessions/{sid}/prescan-setup/status").json()["prescan_setup"]["chat_events"]
        assert any(e.get("type") == "tool_call" and e.get("tool") == "Read" for e in evs)
        # Mutating pre-scan tool is skipped from CLI duplicate stream emission
        assert not any(e.get("id") == "tu_p1" for e in evs)
        assert client.post(f"/api/sessions/{sid}/prescan-setup/apply", json={"zoom_factor": 0.5, "focus_mode": "auto"}).status_code == 200
        _wait_prescan_done(sid)
