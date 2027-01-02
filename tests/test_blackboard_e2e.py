# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 2 real-browser Playwright E2E suite for OrbitScan Studio's Unified Agent
Interaction & Project Blackboard plus standalone UX/HUD/Mobile/A11y fixes.

Covers Desktop (1440x900) and Mobile (375x812) end-to-end against an isolated
live FastAPI + Uvicorn server in headless Chromium.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import urllib.request
from contextlib import contextmanager
from typing import Any, Iterator

import pytest
import trimesh
import uvicorn

from backend import chat_stream
from backend import extensions
from backend import mesh_edit_sessions
from backend import pipelines
from backend import prescan_setup_routes
from backend import server
from backend.cad_agent import store as cad_store

_CHROMIUM_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


_SERVER_LOOP_HOLDER: dict[str, asyncio.AbstractEventLoop | None] = {"loop": None}


def _run_on_server(coro: Any, timeout: float = 10.0) -> Any:
    """Execute an async coroutine safely on the live Uvicorn event loop."""
    loop = _SERVER_LOOP_HOLDER["loop"]
    assert loop is not None and loop.is_running(), "Live Uvicorn event loop is not running"
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=timeout)


@pytest.fixture(scope="module")
def live_studio_url() -> Iterator[str]:
    port = _find_free_port()
    config = uvicorn.Config(server.app, host="127.0.0.1", port=port, log_level="error")
    srv = uvicorn.Server(config)

    def _run_server() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _SERVER_LOOP_HOLDER["loop"] = loop
        try:
            loop.run_until_complete(srv.serve())
        finally:
            _SERVER_LOOP_HOLDER["loop"] = None
            loop.close()

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()
    deadline = time.time() + 15.0
    while not srv.started and time.time() < deadline:
        time.sleep(0.05)
    assert srv.started, "Live FastAPI studio server did not start"
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=5.0)


@pytest.fixture(autouse=True)
def _clean_blackboard_runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep CAD store, extension tracker, token gate, and hardware lease isolated per test."""
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)
    monkeypatch.setattr(server, "get_api_token", lambda: "")
    monkeypatch.setattr(cad_store, "SCANS_DIR", server.SCANS_DIR)
    monkeypatch.setattr(cad_store, "_PERSISTED_JOBS_LOADED", True)
    monkeypatch.setattr(cad_store, "_JOBS", {})
    monkeypatch.setattr(extensions, "_SESSION_EXT_JOBS", {})
    if _SERVER_LOOP_HOLDER["loop"] is not None:
        _run_on_server(server.hub.hardware_lease.preempt_estop())
    else:
        asyncio.run(server.hub.hardware_lease.preempt_estop())
    yield
    if _SERVER_LOOP_HOLDER["loop"] is not None:
        _run_on_server(server.hub.hardware_lease.preempt_estop())
    else:
        asyncio.run(server.hub.hardware_lease.preempt_estop())


def _api(url: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    req = urllib.request.Request(
        f"{url}{path}",
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _seed_project(
    url: str,
    name: str,
    *,
    with_scan: bool = False,
    with_cad: bool = False,
) -> str:
    sid = str(_api(url, "/api/projects/new", {"name": name})["id"])
    sdir = server.SCANS_DIR / sid
    meta_path = sdir / "session.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.setdefault("auto_pipeline", {"notes": ""})
    meta.setdefault("prescan_setup", prescan_setup_routes._default_prescan_setup())
    if with_scan:
        out = sdir / "output"
        out.mkdir(parents=True, exist_ok=True)
        trimesh.creation.box((60.0, 40.0, 24.0)).export(out / "calibrated_part_mm.stl")
        meta["metrology"] = {
            "calibrated": True,
            "calibration_method": "handheld_known_dimension",
            "dimensions_mm": {"x": 60.0, "y": 40.0, "z": 24.0},
            "outputs": {"stl": f"/api/sessions/{sid}/files/output/calibrated_part_mm.stl"},
        }
        meta["reconstruction"] = {"status": "completed"}
        meta["has_model"] = True
    if with_cad:
        out = sdir / "output"
        out.mkdir(parents=True, exist_ok=True)
        trimesh.creation.box((60.1, 40.0, 24.0)).export(out / "rebuilt_cad_mm.stl")
        meta["cad_rebuild"] = {
            "job_id": "job_seed_cad",
            "stl_url": f"/api/sessions/{sid}/artifacts/rebuilt_cad_mm.stl",
            "promoted": True,
            "completed_at": "2027-01-01T00:00:00",
        }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return sid


def _seed_thumb_png(sid: str, rel_path: str = "prescan_probes/probe_1.png") -> str:
    from PIL import Image

    dest = server.SCANS_DIR / sid / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), (34, 211, 238)).save(dest, "PNG")
    return f"/api/sessions/{sid}/files/{rel_path}"


def _rects_overlap(a: dict[str, float], b: dict[str, float], slack: float = 0.5) -> bool:
    return (
        a["x"] < b["x"] + b["width"] - slack
        and b["x"] < a["x"] + a["width"] - slack
        and a["y"] < b["y"] + b["height"] - slack
        and b["y"] < a["y"] + a["height"] - slack
    )


@contextmanager
def _open_studio(
    url: str,
    *,
    width: int = 1440,
    height: int = 900,
    init_script: str = "",
    allow_console_substrings: tuple[str, ...] = (),
) -> Iterator[Any]:
    """Launch an isolated Chromium page against the live Studio server.

    Fails on any uncaught `pageerror` or unexpected `console.error`.
    """
    playwright_sync = pytest.importorskip("playwright.sync_api")
    with playwright_sync.sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=_CHROMIUM_ARGS)
        context = browser.new_context(viewport={"width": width, "height": height})
        context.add_init_script(
            "localStorage.setItem('orbitscan_onboarding_done', '1');"
            "localStorage.setItem('orbitscan_onboarded_v1', '1');"
        )
        if init_script:
            context.add_init_script(init_script)
        page = context.new_page()
        page_errors: list[str] = []
        console_errors: list[str] = []
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        def _on_console(msg: Any) -> None:
            if msg.type != "error":
                return
            txt = str(msg.text or "")
            if any(sub in txt for sub in allow_console_substrings):
                return
            console_errors.append(txt)

        page.on("console", _on_console)
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_function("() => Boolean(window.__orbitscanStudio)", timeout=15000)
        page.wait_for_function(
            "() => !document.getElementById('studioTopProjectName').textContent.startsWith('Loading')",
            timeout=15000,
        )
        yield page
        page.unroute_all(behavior="ignoreErrors")
        browser.close()
        assert not page_errors, f"Uncaught pageerror(s): {page_errors}"
        assert not console_errors, f"Uncaught console.error(s): {console_errors}"


# ---------------------------------------------------------------------------
# 1. Unified project_chat_events load + Source Filter Tabs + Compact / Verbose
# ---------------------------------------------------------------------------
def test_blackboard_load_source_filters_and_compact_verbose(live_studio_url: str) -> None:
    sid = _seed_project(live_studio_url, "Blackboard Filters Part", with_scan=True)
    thumb_url = _seed_thumb_png(sid)

    data = server._load_session(sid)
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "ev_prescan_mcp",
            "source": "prescan",
            "sender": "Pre-Scan Agent",
            "type": "mcp_call",
            "server": "OrbitScan MCP",
            "tool": "probe_prescan_view",
            "status": "ok",
            "ok": True,
            "args_summary": "arm=35° zoom=1.8x",
            "result_summary": "Part fills 62% of frame",
            "args_detail": {"arm_deg": 35, "zoom": 1.8},
            "result_detail": {"fill_pct": 62},
            "duration_ms": 420,
            "thumbnail_url": thumb_url,
        },
    )
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "ev_prescan_low_tool",
            "source": "prescan",
            "sender": "Pre-Scan Agent",
            "type": "tool_call",
            "server": "Tool",
            "tool": "check_exposure_stats",
            "status": "ok",
            "ok": True,
            "args_summary": "ev=0.0",
            "result_summary": "Exposure nominal",
            "args_detail": {"ev": 0.0},
            "result_detail": {"clipped_pct": 0.1},
        },
    )
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "ev_cad_assistant",
            "source": "cad",
            "sender": "CAD Agent",
            "type": "assistant",
            "text": "Rebuilt parametric flange with 3.2 mm outer lip.",
        },
    )
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "ev_cad_low_tool",
            "source": "cad",
            "sender": "CAD Agent",
            "type": "tool_call",
            "server": "Tool",
            "tool": "check_mesh_bbox",
            "status": "ok",
            "ok": True,
            "args_summary": "target=rebuilt_cad_mm.stl",
            "result_summary": "60.0 x 40.0 x 24.0 mm",
        },
    )
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "ev_ext_milestone",
            "source": "pipeline",
            "sender": "DFM Pipeline",
            "type": "milestone",
            "stage": "dfm_inspector",
            "text": "DFM Inspector step completed.",
        },
    )
    server._save_session(sid, data)

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_selector('[data-testid="agent-chat-panel"].open', timeout=5000)

        feed = page.locator('[data-testid="agent-chat-feed"]')
        page.wait_for_function(
            "() => document.querySelectorAll('#agentChatFeed [data-msg-id=\"ev_prescan_mcp\"]').length === 1",
            timeout=10000,
        )

        # Default Compact mode: MCP thumbnail + assistant + milestone visible; low-signal tool_call & details hidden
        verbosity_btn = page.locator('[data-testid="agent-chat-verbosity-toggle"]')
        assert verbosity_btn.inner_text().strip() == "Compact"
        assert feed.locator('[data-msg-id="ev_prescan_mcp"]').count() == 1
        assert feed.locator('[data-msg-id="ev_prescan_mcp"] img').count() == 1
        assert feed.locator('[data-msg-id="ev_cad_assistant"]').count() == 1
        assert feed.locator('[data-testid="chat-stage-divider"]').count() == 1
        assert feed.locator('[data-msg-id="ev_prescan_low_tool"]').count() == 0
        assert feed.locator('[data-msg-id="ev_cad_low_tool"]').count() == 0
        assert feed.locator('[data-testid="chat-mcp-details"]').count() == 0

        # Toggle to Verbose: low-signal tool_call cards and Args & Result details appear
        verbosity_btn.click()
        assert verbosity_btn.inner_text().strip() == "Verbose"
        assert feed.locator('[data-msg-id="ev_prescan_low_tool"]').count() == 1
        assert feed.locator('[data-msg-id="ev_cad_low_tool"]').count() == 1
        assert feed.locator('[data-testid="chat-mcp-details"]').count() >= 1

        # Source filter tabs: Vision & Rig -> CAD & Mesh -> Extensions -> All
        page.click('[data-testid="agent-chat-filter-vision_rig"]')
        assert feed.locator('[data-msg-id="ev_prescan_mcp"]').count() == 1
        assert feed.locator('[data-msg-id="ev_prescan_low_tool"]').count() == 1
        assert feed.locator('[data-msg-id="ev_cad_assistant"]').count() == 0
        assert feed.locator('[data-testid="chat-stage-divider"]').count() == 0

        page.click('[data-testid="agent-chat-filter-cad_mesh"]')
        assert feed.locator('[data-msg-id="ev_cad_assistant"]').count() == 1
        assert feed.locator('[data-msg-id="ev_cad_low_tool"]').count() == 1
        assert feed.locator('[data-msg-id="ev_prescan_mcp"]').count() == 0

        page.click('[data-testid="agent-chat-filter-extensions"]')
        assert feed.locator('[data-testid="chat-stage-divider"]').count() == 1
        assert feed.locator('[data-msg-id="ev_prescan_mcp"]').count() == 0
        assert feed.locator('[data-msg-id="ev_cad_assistant"]').count() == 0

        page.click('[data-testid="agent-chat-filter-all"]')
        assert feed.locator('[data-msg-id="ev_prescan_mcp"]').count() == 1
        assert feed.locator('[data-msg-id="ev_cad_assistant"]').count() == 1
        assert feed.locator('[data-testid="chat-stage-divider"]').count() == 1


# ---------------------------------------------------------------------------
# 2. Explicit Composer Target Pill, Extension Reply, Honest Retry, Paused CAD Exclusion
# ---------------------------------------------------------------------------
def test_explicit_composer_target_pill_routing_override_retry_and_paused_cad_exclusion(
    live_studio_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = _seed_project(live_studio_url, "Target Routing Part", with_scan=False)

    # Seed paused & handoff_ready CAD jobs — neither may be offered as cad_revision
    cad_store._JOBS["job_paused_ul"] = {
        "id": "job_paused_ul",
        "scan_id": sid,
        "status": "paused",
        "pause_reason": "usage_limit",
        "rebuilt_stl_url": f"/api/sessions/{sid}/artifacts/rebuilt_cad_mm.stl",
    }
    cad_store._JOBS["job_handoff_wait"] = {
        "id": "job_handoff_wait",
        "scan_id": sid,
        "status": "handoff_ready",
        "waiting_for_agent": True,
    }
    # Seed waiting Stage 4 extension job
    extensions._track_extension_job_state(
        sid,
        "dfm-inspector",
        "ej_wait_7",
        status="waiting_input",
        message="Confirm minimum rib thickness before continuing.",
        extension_name="DFM Inspector",
    )

    # Backend API invariant check: paused/handoff_ready CAD jobs excluded from cad_revision
    ev_resp = _api(live_studio_url, f"/api/sessions/{sid}/chat-events")
    target_kinds = [t["kind"] for t in ev_resp["active_targets"]]
    assert "cad_revision" not in target_kinds, f"Paused/handoff CAD job leaked into cad_revision: {ev_resp['active_targets']}"
    assert target_kinds[0] == "extension_reply", f"Expected extension_reply as top target, got {target_kinds}"

    reply_calls: list[tuple[str, str, str]] = []
    fail_first = {"should_fail": True}

    async def _fake_reply_ext(ext_id: str, job_id: str, message: str = "", **kwargs: Any) -> dict[str, Any]:
        reply_calls.append((ext_id, job_id, message))
        if fail_first["should_fail"]:
            fail_first["should_fail"] = False
            from fastapi import HTTPException

            raise HTTPException(status_code=502, detail="Simulated extension timeout")
        return {"ok": True, "extension_id": ext_id, "job_id": job_id, "status": "running"}

    monkeypatch.setattr(extensions, "reply_extension_job", _fake_reply_ext)

    send_payloads: list[dict[str, Any]] = []

    with _open_studio(
        live_studio_url,
        width=1440,
        height=900,
        allow_console_substrings=("502", "Failed to load resource"),
    ) as page:
        def _spy_send(route: Any) -> None:
            if route.request.method == "POST":
                send_payloads.append(json.loads(route.request.post_data or "{}"))
            route.continue_()

        page.route(f"**/api/sessions/{sid}/chat/send", _spy_send)

        page.click('[data-testid="stage-tab-4"]')
        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_selector('[data-testid="agent-chat-panel"].open', timeout=5000)

        route_pill = page.locator('[data-testid="agent-chat-route"]')
        page.wait_for_function(
            "() => document.querySelector('[data-testid=\"agent-chat-route\"]')?.dataset.routeKind === 'extension_reply'",
            timeout=10000,
        )
        assert "DFM Inspector" in route_pill.inner_text()

        # First send fails (HTTP 502): MUST NOT fall back to CAD notes and MUST show Retry button
        page.fill('[data-testid="agent-chat-input"]', "Use 1.6 mm minimum rib wall")
        page.click('[data-testid="agent-chat-send"]')

        retry_btn = page.locator('[data-testid="chat-retry-send-btn"]')
        retry_btn.wait_for(state="visible", timeout=10000)
        assert retry_btn.inner_text().strip() == "✕ Failed — Retry"
        assert send_payloads[-1]["target"]["kind"] == "extension_reply"
        assert server._load_session(sid)["auto_pipeline"]["notes"] == "", "Failed extension reply leaked into CAD notes!"

        # Click Retry -> succeeds with honest delivery tag, still never mutates CAD notes
        retry_btn.click()
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=\"chat-retry-send-btn\"]').length === 0",
            timeout=10000,
        )
        assert len(reply_calls) == 2
        assert reply_calls[-1] == ("dfm-inspector", "ej_wait_7", "Use 1.6 mm minimum rib wall")
        delivery_tags = page.locator('[data-testid="chat-delivery-tag"]').all_inner_texts()
        assert any("dfm-inspector" in t for t in delivery_tags), f"Expected honest delivery tag, got {delivery_tags}"
        assert server._load_session(sid)["auto_pipeline"]["notes"] == ""

        # Click target pill -> popover opens -> override to cad_brief -> verify routing to notes
        route_pill.click()
        popover = page.locator('[data-testid="agent-chat-target-popover"]')
        popover.wait_for(state="visible", timeout=5000)
        assert popover.locator('[data-testid="agent-chat-target-option-cad_revision"]').count() == 0
        popover.locator('[data-testid="agent-chat-target-option-cad_brief"]').click()
        assert route_pill.get_attribute("data-route-kind") == "cad_brief"

        page.fill('[data-testid="agent-chat-input"]', "Chamfer inner mounting boss 0.8 mm")
        page.click('[data-testid="agent-chat-send"]')
        page.wait_for_function(
            """() => [...document.querySelectorAll('[data-testid="chat-delivery-tag"]')]
              .some((el) => el.textContent.includes('Saved to CAD brief'))""",
            timeout=10000,
        )
        assert "Chamfer inner mounting boss 0.8 mm" in server._load_session(sid)["auto_pipeline"]["notes"]


def test_idle_stage4_extensions_note_sends_cleanly_and_selected_in_popover(live_studio_url: str) -> None:
    """Finding #2 [P1]: Idle Stage 4 routes to extensions_note, highlights it in popover, and saves cleanly."""
    sid = _seed_project(live_studio_url, "Idle Stage 4 Note Part", with_scan=True)
    with _open_studio(live_studio_url, width=1440, height=900) as page:
        page.wait_for_function("() => window.__orbitscanStudio.scanViewport.hasMesh()", timeout=15000)
        page.click('[data-testid="stage-tab-4"]')
        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_selector('[data-testid="agent-chat-panel"].open', timeout=5000)

        route_pill = page.locator('[data-testid="agent-chat-route"]')
        page.wait_for_function(
            "() => document.querySelector('[data-testid=\"agent-chat-route\"]')?.dataset.routeKind === 'extensions_note'",
            timeout=10000,
        )
        route_pill.click()
        popover = page.locator('[data-testid="agent-chat-target-popover"]')
        popover.wait_for(state="visible", timeout=5000)
        ext_opt = popover.locator('[data-testid="agent-chat-target-option-extensions_note"]')
        assert ext_opt.count() == 1
        assert ext_opt.get_attribute("aria-selected") == "true"
        ext_opt.click()

        page.fill('[data-testid="agent-chat-input"]', "Run cost estimator with PETG batch of 10")
        page.click('[data-testid="agent-chat-send"]')
        page.wait_for_function(
            """() => [...document.querySelectorAll('[data-testid="chat-delivery-tag"]')]
              .some((el) => el.textContent.includes('Saved to project notes'))""",
            timeout=10000,
        )
        assert page.locator('[data-testid="chat-retry-send-btn"]').count() == 0
        assert "PETG batch of 10" in server._load_session(sid)["auto_pipeline"]["notes"]


# ---------------------------------------------------------------------------
# 3a. Cross-Stage Pinned "Action Needed (N)" Strip
# ---------------------------------------------------------------------------
def test_cross_stage_pinned_action_needed_strip(live_studio_url: str) -> None:
    sid = _seed_project(live_studio_url, "Pinned Strip Part", with_scan=True)
    data = server._load_session(sid)
    data["auto_pipeline"]["checkpoints"] = {"mesh_approval": True}
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:cp_pin_1",
            "source": "checkpoint",
            "type": "gate",
            "stage": "mesh_approval",
            "text": "Approve reconstructed millimeter mesh before CAD rebuild.",
            "gate": {
                "gate_id": "cp_pin_1",
                "gate_kind": "workflow_checkpoint",
                "status": "pending",
                "blocking": True,
                "title": "Mesh Approval Required",
                "detail": "Inspect raw mesh dimensions before CAD rebuild.",
                "inspect_target": {"stage": 1, "layer": "raw"},
                "actions": [
                    {"id": "approve", "label": "Approve 3D Mesh", "cls": "emerald"},
                    {"id": "reset", "label": "Reset", "cls": "ghost"},
                ],
                "meta": {"checkpoint": "mesh_approval"},
            },
        },
    )
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:flip_pin_1",
            "source": "active_vision",
            "type": "gate",
            "stage": "part_flip",
            "text": "Flip part to capture bottom mounting tabs.",
            "gate": {
                "gate_id": "flip_pin_1",
                "gate_kind": "part_flip",
                "status": "pending",
                "blocking": True,
                "title": "Flip Part Over on Platter",
                "detail": "Flip upside down and center on mat.",
                "inspect_target": {"stage": 1, "layer": "raw"},
                "actions": [
                    {"id": "flipped", "label": "Part Flipped", "cls": "emerald"},
                    {"id": "dismissed", "label": "Skip Flip", "cls": "ghost"},
                ],
                "meta": {"flip_id": "flip_pin_1"},
            },
        },
    )
    server._save_session(sid, data)

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_selector('[data-testid="agent-chat-panel"].open', timeout=5000)
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=\"chat-gate-card\"]').length === 2",
            timeout=10000,
        )
        pinned = page.locator('[data-testid="agent-chat-pinned-gates"]')
        for stage_num in (1, 2, 3, 4):
            page.click(f'[data-testid="stage-tab-{stage_num}"]')
            assert pinned.is_visible(), (
                f"Pinned Action Needed strip is hidden on Stage {stage_num} "
                f"(pending_gates from GET /chat-events not unwrapped/rendered)"
            )
            assert "Action Needed (2)" in pinned.inner_text()


# ---------------------------------------------------------------------------
# 3b. Self-Resolving Gate Cards (workflow_checkpoint, part_flip, pipeline_gate) + Reload
# ---------------------------------------------------------------------------
def test_inline_gate_cards_resolve_idempotent_and_persist_reload(
    live_studio_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = _seed_project(live_studio_url, "Gates Resolve Part", with_scan=True)
    data = server._load_session(sid)
    data["auto_pipeline"]["checkpoints"] = {"mesh_approval": True}
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:cp_mesh_1",
            "source": "checkpoint",
            "type": "gate",
            "stage": "mesh_approval",
            "text": "Approve reconstructed millimeter mesh before CAD rebuild.",
            "gate": {
                "gate_id": "cp_mesh_1",
                "gate_kind": "workflow_checkpoint",
                "status": "pending",
                "blocking": True,
                "title": "Mesh Approval Required",
                "detail": "Inspect raw mesh dimensions before CAD rebuild.",
                "inspect_target": {"stage": 1, "layer": "raw"},
                "actions": [
                    {"id": "approve", "label": "Approve 3D Mesh", "cls": "emerald"},
                    {"id": "reset", "label": "Reset", "cls": "ghost"},
                ],
                "meta": {"checkpoint": "mesh_approval"},
            },
        },
    )
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:flip_e2e_1",
            "source": "active_vision",
            "type": "gate",
            "stage": "part_flip",
            "text": "Flip part to capture bottom mounting tabs.",
            "gate": {
                "gate_id": "flip_e2e_1",
                "gate_kind": "part_flip",
                "status": "pending",
                "blocking": True,
                "title": "Flip Part Over on Platter",
                "detail": "Flip upside down and center on mat.",
                "inspect_target": {"stage": 1, "layer": "raw"},
                "actions": [
                    {"id": "flipped", "label": "Part Flipped", "cls": "emerald"},
                    {"id": "dismissed", "label": "Skip Flip", "cls": "ghost"},
                ],
                "meta": {"flip_id": "flip_e2e_1"},
            },
        },
    )
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "gate:pipe_e2e_1",
            "source": "pipeline",
            "type": "gate",
            "stage": "dfm_step",
            "text": "DFM Pipeline needs approval to proceed.",
            "gate": {
                "gate_id": "pipe_e2e_1",
                "gate_kind": "pipeline_gate",
                "status": "pending",
                "blocking": True,
                "title": "DFM Pipeline Gate",
                "detail": "Approve wall thickness exception.",
                "actions": [
                    {"id": "approve", "label": "Approve & Continue", "cls": "emerald"},
                    {"id": "reject", "label": "Reject", "cls": "ghost"},
                ],
                "meta": {"run_id": "pr_e2e_1"},
            },
        },
    )
    server._save_session(sid, data)

    from backend import active_vision_routes

    async def _fake_flip_ack(s: str, pl: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "flip_request": {"status": pl["status"]}}

    async def _fake_pipe_resume(rid: str, **kwargs: Any) -> dict[str, Any]:
        return {"id": rid, "status": "running"}

    monkeypatch.setattr(active_vision_routes, "acknowledge_active_vision_part_flip", _fake_flip_ack)
    monkeypatch.setattr(pipelines, "resume_pipeline_run", _fake_pipe_resume)

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_selector('[data-testid="agent-chat-panel"].open', timeout=5000)
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=\"chat-gate-card\"]').length === 3",
            timeout=10000,
        )

        # Resolve workflow_checkpoint gate in place
        cp_card = page.locator('[data-testid="chat-gate-card"][data-gate-id="cp_mesh_1"]')
        cp_card.locator('[data-testid="chat-gate-action-approve"]').click()
        cp_card.locator('[data-testid="chat-gate-resolved-chip"]').wait_for(state="visible", timeout=10000)
        assert cp_card.locator('[data-testid="chat-gate-action-approve"]').count() == 0

        # Second call to backend /act is idempotent
        second_act = _api(
            live_studio_url,
            f"/api/sessions/{sid}/chat/gates/cp_mesh_1/act",
            {"action_id": "approve"},
        )
        assert second_act["ok"] is True
        assert second_act["already_resolved"] is True

        # Resolve part_flip and pipeline_gate in place
        flip_card = page.locator('[data-testid="chat-gate-card"][data-gate-id="flip_e2e_1"]')
        flip_card.locator('[data-testid="chat-gate-action-flipped"]').click()
        flip_card.locator('[data-testid="chat-gate-resolved-chip"]').wait_for(state="visible", timeout=10000)

        pipe_card = page.locator('[data-testid="chat-gate-card"][data-gate-id="pipe_e2e_1"]')
        pipe_card.locator('[data-testid="chat-gate-action-approve"]').click()
        pipe_card.locator('[data-testid="chat-gate-resolved-chip"]').wait_for(state="visible", timeout=10000)

        # Reload page and verify all 3 resolved states survive persistence
        page.reload(wait_until="domcontentloaded", timeout=20000)
        page.wait_for_function("() => Boolean(window.__orbitscanStudio)", timeout=15000)
        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=\"chat-gate-resolved-chip\"]').length === 3",
            timeout=10000,
        )
        assert page.locator('[data-testid="chat-gate-action-approve"]').count() == 0
        assert not page.locator('[data-testid="agent-chat-pinned-gates"]').is_visible()


# ---------------------------------------------------------------------------
# 4. Clear View Watermark (hiddenBeforeSeq) + Live WS Arrival + Show earlier
# ---------------------------------------------------------------------------
def test_clear_view_watermark_stays_hidden_on_ws_event_and_show_earlier_restores(
    live_studio_url: str,
) -> None:
    sid = _seed_project(live_studio_url, "Clear Watermark Part")
    data = server._load_session(sid)
    for i in (1, 2, 3):
        chat_stream.append_project_chat_event(
            data,
            {
                "id": f"ev_hist_{i}",
                "source": "cad",
                "sender": "CAD Agent",
                "type": "assistant",
                "text": f"Historical update #{i}",
            },
        )
    server._save_session(sid, data)

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_function(
            "() => document.querySelectorAll('#agentChatFeed [data-msg-id^=\"ev_hist_\"]').length === 3",
            timeout=10000,
        )

        # Click Clear View -> all 3 historical items hidden, "+ Show earlier (3)" appears
        page.click('[data-testid="agent-chat-clear-btn"]')
        show_earlier_btn = page.locator('[data-testid="agent-chat-show-earlier"]')
        show_earlier_btn.wait_for(state="visible", timeout=5000)
        assert show_earlier_btn.inner_text().strip() == "+ Show earlier (3)"
        assert page.locator('#agentChatFeed [data-msg-id^="ev_hist_"]').count() == 0

        # Emit a fresh live event via POST /chat/send (broadcasts project_chat_event over WS)
        _api(
            live_studio_url,
            f"/api/sessions/{sid}/chat/send",
            {
                "client_message_id": "ev_live_4",
                "target": {"kind": "cad_brief", "id": None},
                "text": "Fresh post-clear instruction",
            },
        )
        page.wait_for_function(
            "() => document.querySelectorAll('#agentChatFeed [data-msg-id=\"ev_live_4\"]').length === 1",
            timeout=10000,
        )
        # Earlier 3 items MUST remain hidden behind watermark; only the new event renders
        assert page.locator('#agentChatFeed [data-msg-id^="ev_hist_"]').count() == 0
        assert show_earlier_btn.is_visible()
        assert show_earlier_btn.inner_text().strip() == "+ Show earlier (3)"

        # Click "+ Show earlier (3)" -> restores all 3 earlier items alongside the new item
        show_earlier_btn.click()
        assert page.locator('#agentChatFeed [data-msg-id^="ev_hist_"]').count() == 3
        assert page.locator('#agentChatFeed [data-msg-id="ev_live_4"]').count() == 1
        assert show_earlier_btn.count() == 0


# ---------------------------------------------------------------------------
# 5. WS Disconnect -> Offline Badge + Dimmed Hardware Dots -> after_seq Replay
# ---------------------------------------------------------------------------
def test_ws_disconnect_offline_badge_dim_dots_and_after_seq_reconnect_replay(
    live_studio_url: str,
) -> None:
    sid = _seed_project(live_studio_url, "WS Replay Part")
    data = server._load_session(sid)
    chat_stream.append_project_chat_event(
        data,
        {
            "id": "ev_before_drop",
            "source": "cad",
            "sender": "CAD Agent",
            "type": "assistant",
            "text": "Initial message before WS disconnect.",
        },
    )
    server._save_session(sid, data)

    ws_spy_script = """
    (() => {
      const OrigWS = window.WebSocket;
      window.__wsSpy = { sockets: [], blockConnect: false };
      class ControlledWS extends OrigWS {
        constructor(url, protocols) {
          super(url, protocols);
          window.__wsSpy.sockets.push(this);
          if (window.__wsSpy.blockConnect) {
            setTimeout(() => { try { this.close(); } catch (_) {} }, 10);
          }
        }
      }
      window.WebSocket = ControlledWS;
    })();
    """

    chat_event_queries: list[str] = []

    with _open_studio(live_studio_url, width=1440, height=900, init_script=ws_spy_script) as page:
        def _record_chat_events(route: Any) -> None:
            chat_event_queries.append(route.request.url)
            route.continue_()

        page.route(f"**/api/sessions/{sid}/chat-events*", _record_chat_events)

        page.click('[data-testid="toggle-agent-chat-btn"]')
        page.wait_for_function(
            "() => document.querySelectorAll('#agentChatFeed [data-msg-id=\"ev_before_drop\"]').length === 1",
            timeout=10000,
        )
        # Ensure WS connected and give rig/phone online state before disconnect
        page.wait_for_function(
            "() => window.__wsSpy.sockets.some((s) => s.readyState === 1)",
            timeout=10000,
        )
        page.evaluate(
            """() => {
              window.__orbitscanStudio.syncState({
                rig: { connected: true, elev_mode: "servo", arm_homed: true, busy: false },
                devices: [{ role: "single", connected: true, battery_pct: 90 }],
                wsConnected: true,
              });
            }"""
        )
        assert not page.locator("#studioTopWsOfflineBadge").is_visible()
        assert "ok" in (page.locator("#studioTopRigDot").get_attribute("class") or "")
        assert "ok" in (page.locator("#studioTopPhoneDot").get_attribute("class") or "")

        # Simulate WS disconnect (block immediate reconnect momentarily to inspect offline HUD)
        page.evaluate(
            """() => {
              window.__wsSpy.blockConnect = true;
              for (const s of window.__wsSpy.sockets) {
                try { s.close(); } catch (_) {}
              }
            }"""
        )
        offline_badge = page.locator("#studioTopWsOfflineBadge")
        offline_badge.wait_for(state="visible", timeout=5000)
        assert offline_badge.inner_text().strip() == "Studio offline — reconnecting…"
        assert "off" in (page.locator("#studioTopRigDot").get_attribute("class") or "")
        assert "off" in (page.locator("#studioTopPhoneDot").get_attribute("class") or "")

        # Append a missed event on the backend while disconnected
        fresh = server._load_session(sid)
        chat_stream.append_project_chat_event(
            fresh,
            {
                "id": "ev_missed_during_drop",
                "source": "cad",
                "sender": "CAD Agent",
                "type": "assistant",
                "text": "Recovered event missed during WebSocket disconnect.",
            },
        )
        server._save_session(sid, fresh)

        # Allow reconnect -> WS reopens, offline badge hides, after_seq replay brings missed event in
        page.evaluate("() => { window.__wsSpy.blockConnect = false; }")
        page.wait_for_function(
            "() => document.querySelectorAll('#agentChatFeed [data-msg-id=\"ev_missed_during_drop\"]').length === 1",
            timeout=15000,
        )
        assert not offline_badge.is_visible()
        assert any("after_seq=1" in q for q in chat_event_queries), (
            f"Expected reconnect replay with after_seq=1, got queries: {chat_event_queries}"
        )


# ---------------------------------------------------------------------------
# 6a. Mesh Edit AI (P0-2): Toolbar toggle locks composer target to Mesh Edit AI
# ---------------------------------------------------------------------------
def test_mesh_edit_ai_toolbar_locks_composer_target(live_studio_url: str) -> None:
    _seed_project(live_studio_url, "Mesh Edit Lock Part", with_scan=True)

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        page.wait_for_function("() => window.__orbitscanStudio.scanViewport.hasMesh()", timeout=15000)

        # Open chat and explicitly select cad_brief so we prove #btnStageMeshEdit locks target to mesh_edit
        page.click('[data-testid="toggle-agent-chat-btn"]')
        route_pill = page.locator('[data-testid="agent-chat-route"]')
        route_pill.click()
        page.locator('[data-testid="agent-chat-target-option-cad_brief"]').click()
        assert route_pill.get_attribute("data-route-kind") == "cad_brief"

        me_btn = page.locator("#btnStageMeshEdit")
        assert not me_btn.is_disabled()
        me_btn.click()
        assert me_btn.get_attribute("aria-pressed") == "true"
        assert route_pill.get_attribute("data-route-kind") == "mesh_edit", (
            f"Clicking #btnStageMeshEdit failed to lock composer target to mesh_edit "
            f"(still {route_pill.get_attribute('data-route-kind')!r} — agentChatRef.setTarget is undefined)"
        )


# ---------------------------------------------------------------------------
# 6b. Mesh Edit AI (P0-2): /chat/send preview, mesh_edit_updated WS, and Gate Card
# ---------------------------------------------------------------------------
def test_mesh_edit_ai_preview_ws_and_gate_resolution(
    live_studio_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = _seed_project(live_studio_url, "Mesh Edit E2E Part", with_scan=True)
    edit_id = "e_a1b2c3d4e5f6"
    me_dir = server.SCANS_DIR / sid / "mesh_edit"
    me_dir.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((58.0, 40.0, 22.0)).export(me_dir / f"{edit_id}.stl")
    preview_url = f"/api/sessions/{sid}/mesh-edit/preview/{edit_id}.stl"

    async def _fake_get_me(_sid: str) -> dict[str, Any]:
        return {"seq": 0, "version": 0, "pending": None}

    async def _fake_preview_me(s: str, payload: dict[str, Any]) -> dict[str, Any]:
        shown = {
            "seq": 1,
            "version": 0,
            "model_url": f"/api/sessions/{s}/artifacts/calibrated_part_mm.stl",
            "previous_model_url": None,
            "notice": None,
            "has_real_size": True,
            "can_undo": False,
            "history": [],
            "pending": {
                "edit_id": edit_id,
                "status": "ready",
                "summary": "Flat cut 2 mm off bottom",
                "question": None,
                "error": None,
                "operations": [{"op": "cut_plane"}],
                "report": None,
                "preview_url": preview_url,
            },
        }
        await server.hub.broadcast(s, {"type": "mesh_edit_updated", "mesh_edit": shown})
        await mesh_edit_sessions._emit_mesh_edit_blackboard(s, shown)
        return shown

    async def _fake_accept_me(s: str, payload: dict[str, Any]) -> dict[str, Any]:
        shown = {
            "seq": 2,
            "version": 1,
            "model_url": f"/api/sessions/{s}/artifacts/calibrated_part_mm.stl",
            "previous_model_url": None,
            "notice": None,
            "has_real_size": True,
            "can_undo": True,
            "history": [{"version": 1, "summary": "Flat cut 2 mm off bottom"}],
            "pending": None,
        }
        await server.hub.broadcast(s, {"type": "mesh_edit_updated", "mesh_edit": shown})
        return shown

    monkeypatch.setattr(mesh_edit_sessions, "get_mesh_edit", _fake_get_me)
    monkeypatch.setattr(mesh_edit_sessions, "preview_mesh_edit", _fake_preview_me)
    monkeypatch.setattr(mesh_edit_sessions, "accept_mesh_edit", _fake_accept_me)

    send_payloads: list[dict[str, Any]] = []

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        def _spy_send(route: Any) -> None:
            if route.request.method == "POST":
                send_payloads.append(json.loads(route.request.post_data or "{}"))
            route.continue_()

        page.route(f"**/api/sessions/{sid}/chat/send", _spy_send)
        page.wait_for_function("() => window.__orbitscanStudio.scanViewport.hasMesh()", timeout=15000)

        page.click("#btnStageMeshEdit")
        page.wait_for_selector('[data-testid="agent-chat-panel"].open', timeout=5000)
        page.wait_for_function(
            "() => document.querySelector('[data-testid=\"agent-chat-route\"]')?.dataset.routeKind === 'mesh_edit'",
            timeout=10000,
        )

        # Send Mesh Edit instruction -> triggers /chat/send, mesh_edit_updated preview banner, and gate card
        page.fill('[data-testid="agent-chat-input"]', "Flatten bottom by 2 mm")
        page.click('[data-testid="agent-chat-send"]')

        # Wait for mesh_edit_preview Gate Card first (proves backend WS + preview completed)
        gate_card = page.locator(f'[data-testid="chat-gate-card"][data-gate-id="mesh_edit:{edit_id}"]')
        gate_card.wait_for(state="visible", timeout=10000)
        assert send_payloads[-1]["target"]["kind"] == "mesh_edit"

        # Preview notice MUST be shown by handleMeshEditUpdated (reading mesh_edit.pending.preview_url)
        preview_notice = page.locator('[data-testid="mesh-edit-preview-notice"]')
        assert preview_notice.is_visible(), (
            "mesh_edit_updated WS event did not show #meshEditPreviewNotice "
            "(handleMeshEditUpdated reads top-level edit.preview_url instead of edit.pending.preview_url)"
        )
        assert "Previewing AI Mesh Edit" in preview_notice.inner_text()

        # Resolve via mesh_edit_preview Gate Card -> gate resolves and preview notice hides
        gate_card.locator('[data-testid="chat-gate-action-accept"]').click()
        gate_card.locator('[data-testid="chat-gate-resolved-chip"]').wait_for(state="visible", timeout=10000)
        page.wait_for_function(
            "() => Boolean(document.getElementById('meshEditPreviewNotice')?.hidden)",
            timeout=10000,
        )


# ---------------------------------------------------------------------------
# 7. Unhomed AutoRig XL (P0-4) + Stop Rig on hardware_lease / rig.busy (P1-5)
# ---------------------------------------------------------------------------
def test_unhomed_autorig_xl_amber_home_arm_and_stop_rig_on_lease_or_busy(
    live_studio_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = _seed_project(live_studio_url, "Rig HUD Part")
    rig_state: dict[str, Any] = {
        "connected": True,
        "elev_mode": "stepper",
        "arm_homed": False,
        "busy": False,
        "sweep_active": False,
    }
    monkeypatch.setattr(server.hub.rig, "status_dict", lambda: dict(rig_state))

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        # Wait for live WS connection and initial rig status sync
        page.wait_for_function(
            "() => document.getElementById('wsStudioBadge')?.classList.contains('online')",
            timeout=10000,
        )
        page.evaluate(
            """(rig) => {
              window.__orbitscanStudio.syncState({
                wsConnected: true,
                rig,
                hardwareLease: null,
                autoScan: { status: "idle" },
              });
            }""",
            rig_state,
        )
        rig_lbl = page.locator("#studioTopRigLabel")
        rig_dot = page.locator("#studioTopRigDot")
        stop_btn = page.locator("#btnTopStopRig")
        assert rig_lbl.inner_text().strip() == "Home Arm"
        assert "warn" in (rig_dot.get_attribute("class") or "")
        assert "ok" not in (rig_dot.get_attribute("class") or "")
        assert not stop_btn.is_visible()

        # Real backend hardware_lease acquisition -> broadcasts hardware_lease_updated -> Stop Rig shows
        _run_on_server(server.hub.hardware_lease.acquire("prescan", session_id=sid, label="AI Pre-Scan Setup"))
        stop_btn.wait_for(state="visible", timeout=5000)

        # Release lease -> Stop Rig hides
        _run_on_server(server.hub.hardware_lease.release("prescan", session_id=sid))
        stop_btn.wait_for(state="hidden", timeout=5000)

        # rig.busy -> Stop Rig shows
        rig_state.update({"arm_homed": True, "busy": True})
        page.evaluate(
            """(rig) => {
              window.__orbitscanStudio.syncState({
                wsConnected: true,
                rig,
                hardwareLease: null,
              });
            }""",
            rig_state,
        )
        assert stop_btn.is_visible()
        assert rig_lbl.inner_text().strip() == "Rig ready"


# ---------------------------------------------------------------------------
# 7b. Hardware Lease E-Stop Preemption Must Clear Stop Rig & Active Lease
# ---------------------------------------------------------------------------
def test_hardware_lease_estop_preemption_clears_stop_rig(live_studio_url: str) -> None:
    sid = _seed_project(live_studio_url, "Rig E-Stop Lease Part")

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        page.wait_for_function(
            "() => document.getElementById('wsStudioBadge')?.classList.contains('online')",
            timeout=10000,
        )
        stop_btn = page.locator("#btnTopStopRig")
        assert not stop_btn.is_visible()

        _run_on_server(server.hub.hardware_lease.acquire("prescan", session_id=sid, label="AI Pre-Scan Setup"))
        stop_btn.wait_for(state="visible", timeout=5000)

        _run_on_server(server.hub.hardware_lease.preempt_estop(session_id=sid))
        page.wait_for_timeout(300)
        assert not stop_btn.is_visible(), (
            "#btnTopStopRig remained visible after E-Stop preempt_estop "
            "(hardware_lease_updated sends {preempted: true} which app.js/studio_shell.js treat as truthy active lease)"
        )


# ---------------------------------------------------------------------------
# 8. Keyboard & A11y (P1-6 / P1-5): Drawers aria-modal, Tab trap, Space/R block, Mobile Esc
# ---------------------------------------------------------------------------
def test_keyboard_a11y_drawer_modal_tab_trap_shortcut_blocking_and_mobile_escape(
    live_studio_url: str,
) -> None:
    _seed_project(live_studio_url, "A11y Keyboard Part")

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        # Track clicks on Capture [Space] and Hero Motorized Scan [R]
        page.evaluate(
            """() => {
              window.__shortcutHits = { capture: 0, record: 0 };
              document.getElementById("btnSyncCapture")?.addEventListener("click", () => {
                window.__shortcutHits.capture += 1;
              }, true);
              document.getElementById("btnHeroMotorizedScan")?.addEventListener("click", () => {
                window.__shortcutHits.record += 1;
              }, true);
              document.getElementById("btnAutoScanRecord")?.addEventListener("click", () => {
                window.__shortcutHits.record += 1;
              }, true);
            }"""
        )

        # Projects Drawer
        page.click('[data-testid="top-projects-btn"]')
        proj_drawer = page.locator("#studioProjectsDrawer")
        proj_drawer.wait_for(state="visible", timeout=5000)
        assert proj_drawer.get_attribute("aria-modal") == "true"

        # Cycle Tab & Shift+Tab repeatedly — focus must NEVER escape #studioProjectsDrawer
        for _ in range(10):
            page.keyboard.press("Tab")
            inside = page.evaluate(
                "() => document.getElementById('studioProjectsDrawer').contains(document.activeElement)"
            )
            assert inside, "Tab focus escaped #studioProjectsDrawer"
        for _ in range(4):
            page.keyboard.press("Shift+Tab")
            inside = page.evaluate(
                "() => document.getElementById('studioProjectsDrawer').contains(document.activeElement)"
            )
            assert inside, "Shift+Tab focus escaped #studioProjectsDrawer"

        # Move focus to a button inside drawer and verify Space / r do NOT trigger scan shortcuts
        page.locator("#btnCloseStudioProjects").focus()
        page.keyboard.press("r")
        hits_proj = page.evaluate("() => window.__shortcutHits")
        assert hits_proj == {"capture": 0, "record": 0}, f"Shortcuts fired while Projects drawer open: {hits_proj}"
        page.keyboard.press("Escape")
        proj_drawer.wait_for(state="hidden", timeout=5000)

        # Rig & Defaults Drawer
        page.click('[data-testid="open-rig-defaults-btn"]')
        rig_drawer = page.locator("#studioRigDrawer")
        rig_drawer.wait_for(state="visible", timeout=5000)
        assert rig_drawer.get_attribute("aria-modal") == "true"

        for _ in range(10):
            page.keyboard.press("Tab")
            inside = page.evaluate(
                "() => document.getElementById('studioRigDrawer').contains(document.activeElement)"
            )
            assert inside, "Tab focus escaped #studioRigDrawer"
        for _ in range(4):
            page.keyboard.press("Shift+Tab")
            inside = page.evaluate(
                "() => document.getElementById('studioRigDrawer').contains(document.activeElement)"
            )
            assert inside, "Shift+Tab focus escaped #studioRigDrawer"

        page.locator('[data-testid="rig-drawer-tab-defaults"]').focus()
        page.keyboard.press("r")
        page.keyboard.press(" ")
        hits_rig = page.evaluate("() => window.__shortcutHits")
        assert hits_rig == {"capture": 0, "record": 0}, f"Shortcuts fired while Rig drawer open: {hits_rig}"
        page.keyboard.press("Escape")
        rig_drawer.wait_for(state="hidden", timeout=5000)

    # Mobile 375x812: Escape closes fixed #agentChatPanel
    with _open_studio(live_studio_url, width=375, height=812) as mobile:
        mobile.click('[data-testid="toggle-agent-chat-btn"]')
        chat_panel = mobile.locator("#agentChatPanel")
        chat_panel.wait_for(state="visible", timeout=5000)
        mobile.keyboard.press("Escape")
        chat_panel.wait_for(state="hidden", timeout=5000)


# ---------------------------------------------------------------------------
# 9a. Standalone UX Checks (Desktop): P0-1, P1-1, P2-2, P2-1
# ---------------------------------------------------------------------------
def test_standalone_ux_desktop_flip_pass_pip_poly_budget_and_all_11_printer_gates(
    live_studio_url: str,
) -> None:
    sid = _seed_project(live_studio_url, "Standalone UX Part", with_scan=True, with_cad=True)

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        # P0-1: Clicking #btnFlipPassAutoScan must NOT throw ReferenceError
        page.route("**/auto-scan/start", lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "status": "idle"}),
        ))
        page.evaluate(
            """() => {
              const banner = document.getElementById("flipPassActiveBanner");
              if (banner) banner.hidden = false;
              const btn = document.getElementById("btnFlipPassAutoScan");
              if (btn) btn.disabled = false;
            }"""
        )
        page.locator("#btnFlipPassAutoScan").click()
        page.wait_for_timeout(150)

        # P1-1: Phone PIP disables controls when offline & mirrors busy focus when online
        page.click('[data-testid="stage-phone-pip-btn"]')
        page.locator('[data-testid="phone-live-view-pip"]').wait_for(state="visible", timeout=5000)
        page.evaluate("() => window.__orbitscanStudio.syncState({ devices: [] })")
        for sel in ("#btnPipTorch", "#btnPipFocusPlatter", "#btnPipFocusAuto", "#btnPipCapture"):
            assert page.locator(sel).is_disabled(), f"PIP control {sel} should be disabled when phone is offline"
        zoom_disabled = page.locator("#pipZoomGroup button[data-zoom]").evaluate_all(
            "(btns) => btns.every((b) => b.disabled)"
        )
        assert zoom_disabled, "PIP zoom stop buttons must be disabled when phone is offline"

        # Online phone + busy focus platter -> #btnPipFocusPlatter mirrors "🎯 Focusing…" & disabled
        pip_online = page.evaluate(
            """() => {
              const src = document.getElementById("btnRemoteFocusPlatter");
              if (src) {
                src.disabled = true;
                src.textContent = "Focusing…";
              }
              window.__orbitscanStudio.syncState({
                devices: [{ role: "single", connected: true, transport: "usb", battery_pct: 88, zoom_stops: [1, 2] }],
              });
              return {
                focusDisabled: document.getElementById("btnPipFocusPlatter")?.disabled,
                focusText: document.getElementById("btnPipFocusPlatter")?.textContent || "",
                captureDisabled: document.getElementById("btnPipCapture")?.disabled,
              };
            }"""
        )
        assert pip_online["focusDisabled"] is True
        assert "Focusing…" in pip_online["focusText"]
        assert pip_online["captureDisabled"] is False
        page.click("#btnClosePhonePip")

        # P2-2: Stage 1 #btnS1JumpPolyBudget expands collapsed #buildCard and focuses #reconPolyBudget
        page.click('[data-testid="stage-tab-1"]')
        # Collapse #buildCard via its real collapsible toggle button
        if page.locator("#buildCard.is-collapsed").count() == 0:
            page.locator('[data-testid="card-collapse-toggle-s1-build"]').click()
        page.evaluate(
            """() => {
              const setupBtn = document.getElementById("btnS1ToggleSetup");
              if (setupBtn && setupBtn.getAttribute("aria-expanded") === "false") setupBtn.click();
              const adv = document.getElementById("btnS1JumpPolyBudget")?.closest("details");
              if (adv) adv.open = true;
            }"""
        )
        assert page.locator("#buildCard.is-collapsed").count() == 1
        page.locator("#btnS1JumpPolyBudget").click()
        page.wait_for_function(
            "() => !document.getElementById('buildCard').classList.contains('is-collapsed')",
            timeout=5000,
        )
        assert page.locator("#reconPolyBudget").is_visible()
        assert page.evaluate("() => document.activeElement?.id") == "reconPolyBudget"

        # P2-1: Stage 3 shows ALL 11 printer safety gates with failing gates sorted FIRST
        all_11_gates = {
            "cad_completed": True,
            "qa_preflight_passed": True,
            "independent_review_passed": False,
            "bundle_verified": True,
            "fits_build_plate": True,
            "scale_confirmed": True,
            "model_file_ready": True,
            "bed_clear_armed": False,
            "overhang_safe": True,
            "sliced_ready": False,
            "printer_idle_verified": True,
        }
        fake_conn = {
            "id": "conn_h2d_1",
            "name": "Workshop H2D",
            "protocol": "bambu_lan",
            "host": "192.0.2.50",
            "port": 990,
            "auto_dispatch_mode": "upload_only",
            "synced_filaments": [],
        }
        page.route(
            "**/api/printers/connections",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "ok": True,
                    "connections": [fake_conn],
                    "default_connection_id": fake_conn["id"],
                    "detected_slicers": [],
                }),
            ),
        )
        page.route(
            f"**/api/sessions/{sid}/printer/dispatch-status",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "ok": True,
                    "connection": fake_conn,
                    "auto_print_arm": {"armed": False},
                    "gates": all_11_gates,
                }),
            ),
        )
        page.click('[data-testid="stage-tab-3"]')
        page.evaluate(
            """async () => {
              await window.__orbitscanStudio.printerConnect.refreshConnections();
              await window.__orbitscanStudio.printerConnect.refreshDispatchStatus();
            }"""
        )
        gate_list = page.locator('[data-testid="s4-gate-list"]')
        gate_list.wait_for(state="visible", timeout=5000)
        rendered_gates = gate_list.locator('[data-testid^="s4-gate-"]').evaluate_all(
            """(els) => els.map((el) => ({
              key: el.dataset.testid.replace('s4-gate-', ''),
              passed: el.classList.contains('b-pass'),
              warn: el.classList.contains('b-warn'),
            }))"""
        )
        assert len(rendered_gates) == 11, f"Expected all 11 printer gates, got {len(rendered_gates)}"
        first_pass_idx = next(i for i, g in enumerate(rendered_gates) if g["passed"])
        failing_indices = [i for i, g in enumerate(rendered_gates) if not g["passed"]]
        assert len(failing_indices) == 3
        assert all(i < first_pass_idx for i in failing_indices), (
            f"Failing gates must appear before passing gates, got order: {rendered_gates}"
        )


# ---------------------------------------------------------------------------
# 9b. Standalone UX Checks (Mobile 375x812): P2-3 Toast Non-Overlap & >=40px Targets
# ---------------------------------------------------------------------------
def test_standalone_ux_mobile_toast_non_overlap_and_40px_touch_targets(
    live_studio_url: str,
) -> None:
    _seed_project(live_studio_url, "Mobile UX Part", with_scan=True)

    with _open_studio(live_studio_url, width=375, height=812) as mobile:
        # 1. Open Agent Chat and trigger a visible toast -> toast-stack MUST NOT overlap composer input/send
        mobile.click('[data-testid="toggle-agent-chat-btn"]')
        mobile.locator("#agentChatPanel.open").wait_for(state="visible", timeout=5000)
        mobile.evaluate(
            """() => {
              const stack = document.getElementById("toastStack");
              const t = document.createElement("div");
              t.className = "toast toast-info";
              t.textContent = "Mobile toast overlap test notification";
              stack.appendChild(t);
            }"""
        )
        toast_box = mobile.locator("#toastStack").bounding_box()
        input_box = mobile.locator("#agentChatInput").bounding_box()
        send_box = mobile.locator("#btnAgentChatSend").bounding_box()
        assert toast_box and input_box and send_box
        assert not _rects_overlap(toast_box, input_box), f".toast-stack overlaps #agentChatInput: {toast_box} vs {input_box}"
        assert not _rects_overlap(toast_box, send_box), f".toast-stack overlaps #btnAgentChatSend: {toast_box} vs {send_box}"

        # 2. Close chat, open Phone PIP -> verify toolbar & PIP touch targets are >= 40px
        mobile.keyboard.press("Escape")
        mobile.locator("#agentChatPanel").wait_for(state="hidden", timeout=5000)
        mobile.click('[data-testid="stage-phone-pip-btn"]')
        mobile.locator('[data-testid="phone-live-view-pip"]').wait_for(state="visible", timeout=5000)

        short_targets = mobile.evaluate(
            """() => {
              const selectors = [
                ".studio-stage-toolbar .studio-stage-tool-btn",
                ".studio-stage-toolbar .seg-group button",
                ".studio-phone-pip-controls button",
                ".studio-phone-pip-controls .seg-group button",
              ];
              const bad = [];
              for (const sel of selectors) {
                for (const btn of document.querySelectorAll(sel)) {
                  const r = btn.getBoundingClientRect();
                  if (r.width < 2 || r.height < 2) continue;
                  if (r.height < 39.5) {
                    bad.push({ sel, id: btn.id || "", text: btn.textContent.trim(), height: Math.round(r.height * 10) / 10 });
                  }
                }
              }
              return bad;
            }"""
        )
        assert not short_targets, f"Mobile touch targets below 40px at 375x812: {short_targets}"
