# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and real-browser Playwright E2E tests for the unified 4-Stage Agentic Studio UI."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest
import trimesh
import uvicorn

import backend.server as server
from backend.server import app

ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "frontend" / "index.html"
JS_DIR = ROOT / "frontend" / "assets" / "js"
PIN_MANAGER_JS = JS_DIR / "pin_manager.js"
AGENT_CHAT_JS = JS_DIR / "agent_chat_panel.js"
STUDIO_SHELL_JS = JS_DIR / "studio_shell.js"
STAGE_VIEW_JS = JS_DIR / "stage_view.js"
SETUP_PANEL_JS = JS_DIR / "setup_panel.js"
PRINTER_CONNECT_JS = JS_DIR / "printer_connect.js"
CHECKPOINTS_JS = JS_DIR / "checkpoints.js"
PRESCAN_SETUP_JS = JS_DIR / "prescan_setup.js"
VIEWPORT3D_JS = JS_DIR / "viewport3d.js"


def _run_node_esm(js: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    res = subprocess.run(
        [node, "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_new_frontend_modules_spdx_and_zero_innerhtml() -> None:
    for mod in (
        PIN_MANAGER_JS,
        AGENT_CHAT_JS,
        STUDIO_SHELL_JS,
        STAGE_VIEW_JS,
        SETUP_PANEL_JS,
        PRINTER_CONNECT_JS,
        CHECKPOINTS_JS,
        PRESCAN_SETUP_JS,
    ):
        src = mod.read_text(encoding="utf-8")
        assert src.startswith("// SPDX-License-Identifier: AGPL-3.0-or-later"), mod.name
        assert "innerHTML" not in src, f"Forbidden innerHTML in {mod.name}"


def test_pin_manager_unit_lifecycle_notes_delete_and_undo() -> None:
    _run_node_esm(
        f"""
import {{ createRequire }} from "module";
import {{
  formatPinSubtitle,
  formatPinsForRevision,
  computePopoverPosition,
  createPinManager,
}} from {PIN_MANAGER_JS.as_uri()!r};
const require = createRequire(import.meta.url);
const assert = require("assert");

// Coordinate / revision formatting
const formatted = formatPinsForRevision(
  [
    {{ id: "p1", seq: 1, face: "right", faceLabel: "Right", stlPoint: [12.34, -5.6, 8.9], signedMm: 0.72, note: "Widen M4 bore to 4.4 mm" }},
    {{ id: "p2", seq: 2, face: "top", faceLabel: "Top", stlPoint: [0, 0, 20], signedMm: null, note: "" }},
  ],
  "Keep outer rim crisp"
);
assert.ok(formatted.instructions.includes("Keep outer rim crisp"));
assert.ok(formatted.instructions.includes("Pin #1 (Right face · +0.72 mm · [12.3, -5.6, 8.9] mm): Widen M4 bore to 4.4 mm"));
assert.ok(formatted.instructions.includes("Pin #2 (Top face · [0.0, 0.0, 20.0] mm): Inspect and match scan geometry"));
assert.strictEqual(formatted.pins.length, 2);
assert.deepStrictEqual(formatted.pins[0].stl_point_mm, [12.34, -5.6, 8.9]);

// Popover clamping inside stage bounds
const clamped = computePopoverPosition(700, 390, 720, 400, 296, 190);
assert.ok(clamped.left >= 10 && clamped.left + 296 <= 710);
assert.ok(clamped.top >= 10 && clamped.top + 190 <= 390);

// Controller lifecycle: drop -> edit note -> delete 1 -> clear all -> undo restore
const toasts = [];
const mgr = createPinManager({{
  getActiveViewport: () => null,
  showToastFn: (title, body, tone, dur, action) => toasts.push({{ title, body, tone, action }}),
  doc: null,
}});
assert.strictEqual(mgr.isPinMode(), false);
mgr.togglePinMode();
assert.strictEqual(mgr.isPinMode(), true);

const p1 = mgr.addPin({{ face: "front", faceLabel: "Front", stlPoint: [1, 2, 3], note: "" }});
const p2 = mgr.addPin({{ face: "back", faceLabel: "Back", stlPoint: [4, 5, 6], note: "Tighten fillet" }});
assert.strictEqual(mgr.getPins().length, 2);
assert.strictEqual(mgr.getOpenPinId(), p2.id);

mgr.updatePinNote(p1.id, "Add 1 mm chamfer");
assert.strictEqual(mgr.getPins()[0].note, "Add 1 mm chamfer");

assert.strictEqual(mgr.deletePin(p1.id), true);
assert.deepStrictEqual(mgr.getPins().map((p) => p.id), [p2.id]);

assert.strictEqual(mgr.clearAllPins(), 1);
assert.strictEqual(mgr.getPins().length, 0);
assert.strictEqual(toasts.length, 1);
assert.strictEqual(typeof toasts[0].action?.onClick, "function");

// Undo restores cleared pins
toasts[0].action.onClick();
assert.strictEqual(mgr.getPins().length, 1);
assert.strictEqual(mgr.getPins()[0].note, "Tighten fillet");
"""
    )


def test_agent_chat_routing_and_scroll_helpers() -> None:
    _run_node_esm(
        f"""
import {{ createRequire }} from "module";
import {{
  resolveChatRoute,
  compactToolSteps,
  isNearScrollBottom,
}} from {AGENT_CHAT_JS.as_uri()!r};
const require = createRequire(import.meta.url);
const assert = require("assert");

// Priority 1: waiting_input CAD question
assert.strictEqual(
  resolveChatRoute({{ cadJob: {{ id: "j1", status: "waiting_input" }}, activeStage: 3 }}).kind,
  "cad_reply"
);
// Priority 2: paused Extension pipeline gate in Stage 4
assert.strictEqual(
  resolveChatRoute({{ pipelineRun: {{ id: "r1", status: "waiting_input" }}, activeStage: 4 }}).kind,
  "pipeline_gate"
);
// Priority 3: CAD revision with 3D pins
const rev = resolveChatRoute({{ cadJob: {{ id: "j2", status: "completed", rebuilt_stl_url: "/a.stl" }}, activeStage: 3, pinCount: 2 }});
assert.strictEqual(rev.kind, "cad_revision");
assert.ok(rev.label.includes("2 pins"));
// Priority 4: Mesh Edit AI in Stage 1
assert.strictEqual(
  resolveChatRoute({{ activeStage: 1, hasScanMesh: true, meshEditOpen: true }}).kind,
  "mesh_edit"
);
// Compact deduplicated tool steps
assert.deepStrictEqual(compactToolSteps(["", "step A", "step A", "step B"]), ["step A", "step B"]);
// Scroll-bottom threshold
assert.strictEqual(isNearScrollBottom({{ scrollHeight: 1200, scrollTop: 760, clientHeight: 400 }}), true);
assert.strictEqual(isNearScrollBottom({{ scrollHeight: 1200, scrollTop: 300, clientHeight: 400 }}), false);
"""
    )


def test_studio_shell_pure_helpers_stopped_scan_budget_and_filters() -> None:
    _run_node_esm(
        f"""
import {{ createRequire }} from "module";
import {{
  computeStoppedScanRecoveryState,
  filterProjectsList,
  stageToCanonicalTab,
  clampShotBudget,
}} from {STUDIO_SHELL_JS.as_uri()!r};
const require = createRequire(import.meta.url);
const assert = require("assert");

// Stopped auto-scan recovery
const stopped = computeStoppedScanRecoveryState({{
  session: {{ frames: Array(24).fill({{}}) }},
  autoScan: {{ status: "stopped", captured_photos: 24, can_resume: true }},
}});
assert.strictEqual(stopped.visible, true);
assert.strictEqual(stopped.kind, "auto_scan_stopped");
assert.strictEqual(stopped.headline, "Scan stopped — 24 photos saved");
assert.strictEqual(stopped.canResume, true);

// Cancelled mesh build recovery
const cancelled = computeStoppedScanRecoveryState({{
  session: {{ frames: Array(12).fill({{}}) }},
  autoScan: {{ status: "idle" }},
  reconStatus: "cancelled",
}});
assert.strictEqual(cancelled.visible, true);
assert.strictEqual(cancelled.kind, "recon_cancelled");
assert.strictEqual(cancelled.headline, "3D build cancelled — 12 photos saved");

// Idle hides card
assert.strictEqual(
  computeStoppedScanRecoveryState({{ session: {{ frames: [] }}, autoScan: {{ status: "idle" }}, reconStatus: "idle" }}).visible,
  false
);

// Shot budget clamping (0..100 exact numbers, matching backend MAX_SHOTS_USER_CAP)
assert.strictEqual(clampShotBudget(0), 0);
assert.strictEqual(clampShotBudget(-5), 0);
assert.strictEqual(clampShotBudget(27), 27);
assert.strictEqual(clampShotBudget(100), 100);
assert.strictEqual(clampShotBudget(140), 100);
assert.strictEqual(clampShotBudget(99, 60), 60);

// Stage-to-tab mapping
assert.deepStrictEqual([1, 2, 3, 4].map(stageToCanonicalTab), ["scan", "cad-agent", "cad-agent", "extensions"]);

// Project library filtering
const projs = [
  {{ id: "a", name: "Clamp Bracket", has_cad_rebuild: true, has_model: true }},
  {{ id: "b", name: "Gear Housing", has_cad_rebuild: false, has_model: true }},
  {{ id: "c", name: "New Draft", has_cad_rebuild: false, has_model: false }},
];
assert.deepStrictEqual(filterProjectsList(projs, {{ filter: "cad" }}).map((p) => p.id), ["a"]);
assert.deepStrictEqual(filterProjectsList(projs, {{ filter: "mesh" }}).map((p) => p.id), ["b"]);
assert.deepStrictEqual(filterProjectsList(projs, {{ filter: "drafts" }}).map((p) => p.id), ["c"]);
assert.deepStrictEqual(filterProjectsList(projs, {{ query: "gear" }}).map((p) => p.id), ["b"]);
"""
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def live_studio_url() -> str:
    port = _find_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15.0
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "Live FastAPI studio server did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5.0)


def test_agentic_studio_e2e_playwright_desktop(live_studio_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Real Chromium desktop walkthrough verifying all 4 stages, pins, chat, budget, recovery & drawers."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    page_errors: list[str] = []
    budget_posts: list[dict] = []
    resume_posts: list[str] = []
    discard_posts: list[str] = []

    with playwright_sync.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.add_init_script(
            "localStorage.setItem('orbitscan_onboarding_done', '1'); localStorage.setItem('orbitscan_onboarded_v1', '1');"
        )
        page = context.new_page()
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        # Intercept mutating budget / stopped-scan recovery endpoints so we verify exact payloads cleanly
        def handle_budget(route):
            body = json.loads(route.request.post_data or "{}")
            budget_posts.append(body)
            mx = int(body.get("max_shots", 12))
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": True,
                        "session_id": "test",
                        "armed": True,
                        "shots_used": 2,
                        "max_shots": mx,
                        "shots_remaining": max(0, mx - 2),
                        "max_shots_user_cap": 100,
                    }
                ),
            )

        def handle_resume(route):
            resume_posts.append(route.request.url)
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"status": "running", "manual_arm": False, "captured_photos": 24, "total_shots": 72, "completed_shots": 25}),
            )

        def handle_discard(route):
            discard_posts.append(route.request.url)
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"ok": True, "status": "idle", "can_resume": False, "deleted": 24}),
            )

        page.route("**/active-vision/budget", handle_budget)
        page.route("**/auto-scan/resume", handle_resume)
        page.route("**/auto-scan/discard", handle_discard)

        page.goto(live_studio_url, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_selector('[data-testid="studio-stage-strip"]', timeout=15000)
        page.wait_for_function("() => Boolean(window.__orbitscanStudio)", timeout=15000)
        page.wait_for_timeout(400)
        if page.locator("#onboardingModal.show").count() > 0:
            page.click("#btnOnboardSkip")
            page.wait_for_timeout(150)

        # 1. Exactly 4 stages, with the persistent live 3D stage visible across ALL of them
        assert page.locator("#studioStageStrip [role=tab]").count() == 4
        for stage in (1, 2, 3, 4):
            page.click(f'[data-testid="stage-tab-{stage}"]')
            box = page.locator('[data-testid="persistent-3d-stage"]').bounding_box()
            assert box is not None and box["width"] > 500 and box["height"] >= 350, f"3D stage missing on stage {stage}"

        # 2. Stage 1: Project & Pre-Flight Setup + Flexible AI Shot Budget (- / direct number / +)
        page.click('[data-testid="top-new-project-btn"]')
        assert page.locator('[data-testid="stage-1-panel"]').is_visible()
        assert page.locator('[data-testid="s1-autopilot-card"]').is_visible()
        assert page.locator('[data-testid="s1-calibrate-rig-btn"]').is_visible()
        assert page.locator('[data-testid="s1-arm-ai-rig-btn"]').is_visible()

        page.click('[data-testid="s1-budget-inc"]')
        page.wait_for_timeout(150)
        page.click('[data-testid="s1-budget-dec"]')
        page.wait_for_timeout(150)
        s1_budget_input = page.locator('[data-testid="s1-budget-input"]')
        s1_budget_input.fill("0")
        s1_budget_input.press("Enter")
        page.wait_for_timeout(150)
        s1_budget_input.fill("25")
        s1_budget_input.press("Enter")
        page.wait_for_timeout(150)
        s1_budget_input.fill("85")
        s1_budget_input.press("Enter")
        page.wait_for_timeout(150)
        sent_maxes = [b.get("max_shots") for b in budget_posts]
        assert 0 in sent_maxes and 25 in sent_maxes and 85 in sent_maxes, f"Expected 0, 25, 85 in budget posts, got {sent_maxes}"

        # 3. Stage 1 also holds Live Capture & Mesh: Stopped-Scan Recovery (Continue & Discard) + Pinned Stop Rig
        page.click('[data-testid="stage-tab-1"]')
        assert page.locator("#viewScan").is_visible()
        page.evaluate(
            """() => {
              window.__orbitscanStudio.syncState({
                session: { id: "demo_s2", name: "Bracket v2", frames: Array.from({ length: 24 }, (_, i) => ({ id: i })) },
                autoScan: { status: "running", captured_photos: 24, can_resume: false },
              });
            }"""
        )
        assert page.locator('[data-testid="top-stop-rig-btn"]').is_visible()

        page.evaluate(
            """() => {
              window.__orbitscanStudio.syncState({
                session: { id: "demo_s2", name: "Bracket v2", frames: Array.from({ length: 24 }, (_, i) => ({ id: i })) },
                autoScan: { status: "stopped", captured_photos: 24, can_resume: true },
              });
            }"""
        )
        assert page.locator('[data-testid="stopped-scan-recovery-card"]').is_visible()
        assert "Scan stopped — 24 photos saved" in page.locator('[data-testid="stopped-scan-summary"]').inner_text()
        page.click('[data-testid="stopped-scan-continue-btn"]')
        page.wait_for_timeout(200)
        assert len(resume_posts) >= 1

        # Re-show stopped card and test Discard flow with inline confirm
        page.evaluate(
            """() => {
              window.__orbitscanStudio.syncState({
                session: { id: "demo_s2", name: "Bracket v2", frames: Array.from({ length: 24 }, (_, i) => ({ id: i })) },
                autoScan: { status: "stopped", captured_photos: 24, can_resume: true },
              });
            }"""
        )
        page.click('[data-testid="stopped-scan-discard-btn"]')
        assert page.locator('[data-testid="stopped-scan-discard-confirm-btn"]').is_visible()
        page.click('[data-testid="stopped-scan-discard-confirm-btn"]')
        page.wait_for_timeout(200)
        assert len(discard_posts) >= 1

        # 4. Stage 2: Full AI Provider (12+) + CAD Adapter (6) + Shot Budget + 3D Pins + Long Agent Chat
        page.click('[data-testid="stage-tab-2"]')
        assert page.locator('[data-testid="s3-connector-bar"]').is_visible()
        provider_vals = page.locator('[data-testid="s3-ai-provider-select"] option').evaluate_all(
            "(opts) => opts.map((o) => o.value)"
        )
        for required_prov in (
            "claude_code",
            "opencode",
            "t3_code",
            "external_agent",
            "ollama",
            "lmstudio",
            "llamacpp_vllm",
            "openai",
            "anthropic",
            "google_gemini",
            "openrouter",
            "custom_openai",
        ):
            assert required_prov in provider_vals, f"Missing AI provider {required_prov}"

        adapter_vals = page.locator('[data-testid="s3-cad-adapter-select"] option').evaluate_all(
            "(opts) => opts.map((o) => o.value)"
        )
        assert len(adapter_vals) >= 6, f"Expected all 6 CAD adapters, got {adapter_vals}"
        # The AI shot budget has one home, Stage 1; its Stage 2 twin stays in the DOM, in sync but out of sight
        assert page.locator('[data-testid="s3-shot-budget"]').count() == 1
        assert not page.locator('[data-testid="s3-shot-budget"]').is_visible()
        assert page.locator('[data-testid="s3-budget-input"]').input_value() == s1_budget_input.input_value()

        # 3D Pin System: drop 2 pins, type note on #2, delete #1, clear all & undo
        page.click('[data-testid="stage-pin-btn"]')
        slot = page.locator("#studioStageViewportSlot")
        sbox = slot.bounding_box()
        assert sbox is not None
        page.mouse.click(sbox["x"] + sbox["width"] * 0.42, sbox["y"] + sbox["height"] * 0.45)
        assert page.locator('[data-testid="pin-note-popover"]').is_visible()
        page.fill('[data-testid="pin-note-input"]', "Widen M4 bore to 4.4 mm")
        page.click('[data-testid="pin-save-note-btn"]')

        page.mouse.click(sbox["x"] + sbox["width"] * 0.62, sbox["y"] + sbox["height"] * 0.52)
        assert page.locator('[data-testid="pin-note-popover"]').is_visible()
        page.fill('[data-testid="pin-note-input"]', "Add 1.5 mm fillet on gusset")
        page.click('[data-testid="pin-save-note-btn"]')
        assert page.locator('[data-testid="surface-pin-1"]').is_visible()
        assert page.locator('[data-testid="surface-pin-2"]').is_visible()

        # Delete pin #1 individually via popover Delete button
        page.click('[data-testid="surface-pin-1"]')
        page.click('[data-testid="pin-delete-btn"]')
        assert page.locator('[data-testid="surface-pin-1"]').count() == 0
        assert page.locator('[data-testid="surface-pin-2"]').is_visible()

        # Clear All Pins button
        page.click('[data-testid="stage-clear-pins-btn"]')
        assert page.locator('[data-testid="surface-pin-2"]').count() == 0
        # Restore via Undo toast
        page.locator(".toast-action-btn", has_text="Undo Clear Pins").click()
        assert page.locator('[data-testid="surface-pin-2"]').is_visible()

        # Dedicated Agent Chat Side Panel (strictly separated, long conversation scrolling + Jump to latest)
        page.click('[data-testid="toggle-agent-chat-btn"]')
        chat_panel = page.locator('[data-testid="agent-chat-panel"]')
        assert chat_panel.is_visible()
        # Strict separation check: workspace forms NEVER live inside Agent Chat
        assert chat_panel.locator("#stage1Panel, #stoppedScanRecoveryCard, #s3ConnectorBar, #extPipelinesPanel").count() == 0
        # Pin #2 chip synced into Agent Chat composer
        assert chat_panel.locator('[data-testid="pin-chip-2"]').is_visible()

        # Populate 28 turns with collapsible tool steps to test long-conversation scroll + Jump to latest
        page.evaluate(
            """() => {
              const chat = window.__orbitscanStudio.chat;
              for (let i = 1; i <= 14; i++) {
                chat.addMessage({ role: "user", sender: "You", text: `Iteration #${i}: check gusset wall thickness and bore alignment.` });
                chat.addMessage({
                  role: "assistant",
                  sender: "CAD Agent",
                  text: `Pass #${i} complete — updated parametric B-Rep and verified signed deviation.`,
                  toolSteps: [`sc_eval(pass_${i}) -> watertight`, `deviation_audit -> P95 0.${Math.max(12, 60 - i * 3)} mm`],
                });
              }
            }"""
        )
        feed = page.locator('[data-testid="agent-chat-feed"]')
        metrics = feed.evaluate("(el) => ({ sh: el.scrollHeight, ch: el.clientHeight, st: el.scrollTop })")
        assert metrics["sh"] > metrics["ch"] + 200, f"Expected scrollable long chat feed, got {metrics}"

        # Scroll to top -> Jump to latest pill appears
        feed.evaluate("(el) => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll')); }")
        jump_btn = page.locator('[data-testid="agent-chat-jump-latest"]')
        assert jump_btn.is_visible()
        jump_btn.click()
        page.wait_for_timeout(250)
        assert not jump_btn.is_visible()

        # 5. Stage 3: Review & Print 3-Card Dock (Reviewer BEFORE Print & Export)
        assert not page.locator('[data-testid="stage-rig-btn"]').is_visible()
        page.click('[data-testid="stage-tab-1"]')
        rig_btn = page.locator('[data-testid="stage-rig-btn"]')
        assert rig_btn.is_visible()
        before_rig = rig_btn.get_attribute("aria-pressed")
        rig_btn.click()
        assert rig_btn.get_attribute("aria-pressed") != before_rig
        rig_btn.click()
        assert rig_btn.get_attribute("aria-pressed") == before_rig

        page.click('[data-testid="stage-tab-3"]')
        assert page.locator('[data-testid="stage-4-panel"]').is_visible()
        assert page.locator('[data-testid="s4-card-deviation"]').is_visible()
        assert page.locator('[data-testid="s4-card-reviewer"]').is_visible()
        assert page.locator('[data-testid="s4-card-print"]').is_visible()
        assert page.locator('[data-testid="s4-open-slicer-btn"]').is_visible()
        card_order = page.evaluate(
            """() => [...document.querySelectorAll('#stage4Panel .stage4-grid > .stage4-card')].map((el) => ({
              testid: el.dataset.testid,
              title: el.querySelector('.panel-title button.studio-card-toggle > span:not(.studio-card-chev)')?.textContent?.trim() || '',
            }))"""
        )
        assert card_order == [
            {"testid": "s4-card-deviation", "title": "1. Per-Face Deviation & Pins"},
            {"testid": "s4-card-reviewer", "title": "2. Independent Reviewer"},
            {"testid": "s4-card-print", "title": "3. Print & Export Readiness"},
        ]
        assert not page.locator("#scanNextStepBar").is_visible()

        # 6. Stage 4: 2-Mode Extensions Workbench + Persistent 3D Stage + Discuss in Agent Chat
        page.click('[data-testid="stage-tab-4"]')
        page.wait_for_timeout(400)
        assert page.locator('[data-testid="persistent-3d-stage"]').is_visible()
        assert page.locator('[data-testid="s5-ext-chips"]').is_visible()
        assert page.locator('[data-testid="s4-mode-extension"]').is_visible()
        assert page.locator('[data-testid="s4-mode-pipelines"]').is_visible()
        assert page.locator('[data-testid="s5-discuss-chat-btn"]').is_visible()
        ext_status_text = (page.locator("#extStatusChip").text_content() or "").strip()
        assert ext_status_text and "Extension Host Unavailable" not in ext_status_text, f"fetchExtensions failed: {ext_status_text}"
        assert page.locator("#extWorkspace").is_visible() or page.locator("#extEmptyState").is_visible()
        assert not page.locator("#extPipelinesPanel").is_visible()
        page.click('[data-testid="s4-mode-pipelines"]')
        assert page.locator("#extPipelinesPanel").is_visible()
        page.click('[data-testid="s4-mode-extension"]')
        assert not page.locator("#extPipelinesPanel").is_visible()
        # Verify duplicate sidebar removed and redundant legacy ribbons stay hidden in unified mode
        assert page.locator("#extListCard").count() == 0
        assert not page.locator("#viewExtensions > .ext-wrap > .ext-ribbon").is_visible()
        # Verify 3D pins suppress overlapping empty-viewport overlay
        assert page.locator("#studioStageHost.has-surface-pins").count() == 1
        assert not page.locator("#cadViewerEmpty").is_visible()

        # 7. Phone Live View PIP
        page.click('[data-testid="stage-phone-pip-btn"]')
        assert page.locator('[data-testid="phone-live-view-pip"]').is_visible()
        page.click("#btnClosePhonePip")
        assert not page.locator('[data-testid="phone-live-view-pip"]').is_visible()

        # 8. Projects Slide-Over Drawer (search & filter)
        page.click('[data-testid="top-projects-btn"]')
        assert page.locator('[data-testid="projects-drawer"]').is_visible()
        assert page.locator('[data-testid="projects-drawer-search"]').is_visible()
        page.click("#btnCloseStudioProjects")
        assert not page.locator('[data-testid="projects-drawer"]').is_visible()

        # 9. Rig & Defaults 6-Tab Slide-Over Drawer
        page.click('[data-testid="open-rig-defaults-btn"]')
        assert page.locator('[data-testid="rig-defaults-drawer"]').is_visible()
        for tab_id in ("defaults", "hardware", "printers", "ai", "alerts", "guides"):
            page.click(f'[data-testid="rig-drawer-tab-{tab_id}"]')
        page.click("#btnCloseStudioRigDrawer")
        assert not page.locator('[data-testid="rig-defaults-drawer"]').is_visible()

        # 10. Zero runtime JS errors and zero horizontal overflow
        overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 2, f"Horizontal overflow detected: {overflow}px"
        assert not page_errors, f"Page JS errors: {page_errors}"

        browser.close()


# ---------------------------------------------------------------------------------------------------------------
# Round 3: one test per promise of the 4-stage studio, each in real Chromium against the live server
# ---------------------------------------------------------------------------------------------------------------
_CHROMIUM_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]

# Stands in for the iPhone app: joins the project like it does, and sends JPEG frames while live view is on.
_FAKE_PHONE_JS = """async (sid) => {
  const canvas = Object.assign(document.createElement("canvas"), { width: 640, height: 480 });
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "rgb(230, 40, 40)";
  ctx.fillRect(0, 0, 640, 480);
  const frame = await new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.8));
  const ws = new WebSocket(`ws://${location.host}/ws/${sid}?role=single`);
  let live = false;
  ws.onmessage = (m) => {
    if (typeof m.data !== "string") return;
    const msg = JSON.parse(m.data);
    if (msg.type === "set_live_view") live = msg.enabled;
  };
  await new Promise((done, fail) => { ws.onopen = done; ws.onerror = fail; });
  ws.send(JSON.stringify({ type: "hello", supports_live_view: true }));
  setInterval(() => { if (live) ws.send(frame); }, 120);
}"""


@contextmanager
def _open_studio(url: str, *, width: int = 1440, height: int = 900) -> Iterator[Any]:
    """One isolated studio page. Any uncaught page error fails the test on the way out."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    with playwright_sync.sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=_CHROMIUM_ARGS)
        context = browser.new_context(viewport={"width": width, "height": height})
        context.add_init_script("localStorage.setItem('orbitscan_onboarded_v1', '1');")
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(url, wait_until="domcontentloaded", timeout=20000)
        page.wait_for_function("() => Boolean(window.__orbitscanStudio)", timeout=15000)
        page.wait_for_function("() => !document.getElementById('studioTopProjectName').textContent.startsWith('Loading')", timeout=15000)
        yield page
        page.unroute_all(behavior="ignoreErrors")
        browser.close()
        assert not errors, f"Page JS errors: {errors}"


def _api(url: str, path: str, payload: dict | None = None) -> Any:
    req = urllib.request.Request(
        f"{url}{path}",
        data=None if payload is None else json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    with urllib.request.urlopen(req, timeout=10.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _seed_scanned_project(url: str, name: str, *, with_cad: bool = True) -> str:
    """A project with a calibrated scan mesh and, unless told otherwise, a rebuilt CAD model."""
    sid = str(_api(url, "/api/projects/new", {"name": name})["id"])
    out = server.SCANS_DIR / sid / "output"
    out.mkdir(parents=True, exist_ok=True)
    trimesh.creation.box((60.0, 40.0, 24.0)).export(out / "calibrated_part_mm.stl")
    meta_path = server.SCANS_DIR / sid / "session.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["metrology"] = {
        "calibrated": True,
        "calibration_method": "handheld_known_dimension",
        "dimensions_mm": {"x": 60.0, "y": 40.0, "z": 24.0},
        "outputs": {"stl": f"/api/sessions/{sid}/files/output/calibrated_part_mm.stl"},
    }
    meta["reconstruction"] = {"status": "completed"}
    if with_cad:
        trimesh.creation.box((60.2, 40.1, 24.0)).export(out / "rebuilt_cad_mm.stl")
        meta["cad_rebuild"] = {
            "job_id": "job_seed_01",
            "stl_url": f"/api/sessions/{sid}/artifacts/rebuilt_cad_mm.stl",
            "promoted": True,
            "completed_at": "2026-01-01T00:00:00",
        }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return sid


def _wait_for_meshes(page: Any, *, cad: bool = True) -> None:
    page.wait_for_function("() => window.__orbitscanStudio.scanViewport.hasMesh()", timeout=15000)
    if cad:
        page.wait_for_function("() => window.__orbitscanStudio.cadViewport.hasMesh()", timeout=15000)


def _rects_overlap(a: dict, b: dict, slack: float = 0.5) -> bool:
    return (
        a["x"] < b["x"] + b["width"] - slack
        and b["x"] < a["x"] + a["width"] - slack
        and a["y"] < b["y"] + b["height"] - slack
        and b["y"] < a["y"] + a["height"] - slack
    )


def _strip_problems(page: Any, selector: str) -> list[str]:
    """Overlapping, cut-off or off-screen buttons of a tab strip or button group."""
    return page.evaluate(
        """(selector) => {
          const out = [];
          for (const strip of document.querySelectorAll(selector)) {
            const box = strip.getBoundingClientRect();
            if (box.width < 2) continue;
            const btns = [...strip.querySelectorAll("button")].filter((b) => b.getBoundingClientRect().width > 0);
            const rects = btns.map((b) => b.getBoundingClientRect());
            btns.forEach((b, i) => {
              const r = rects[i];
              const name = `${selector} "${b.textContent.trim()}"`;
              if (r.left < -0.5 || r.right > innerWidth + 0.5) out.push(`${name} is off screen`);
              if (b.scrollWidth > b.clientWidth + 1 && getComputedStyle(b).textOverflow !== "ellipsis") out.push(`${name} is cut off`);
              for (let j = i + 1; j < btns.length; j += 1) {
                const q = rects[j];
                const w = Math.min(r.right, q.right) - Math.max(r.left, q.left);
                const h = Math.min(r.bottom, q.bottom) - Math.max(r.top, q.top);
                if (w > 0.5 && h > 0.5) out.push(`${name} overlaps "${btns[j].textContent.trim()}"`);
              }
            });
          }
          return out;
        }""",
        selector,
    )


def _seed_frames(sid: str, count: int = 12) -> None:
    """Attach tiny JPEG frames + thumbnails so #filmstrip scrolls and fills #filmstripPanel."""
    from PIL import Image

    sdir = server.SCANS_DIR / sid
    frames_dir = sdir / "frames"
    thumbs_dir = sdir / "thumbs"
    frames_dir.mkdir(parents=True, exist_ok=True)
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    meta_path = sdir / "session.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    frames = []
    for i in range(count):
        fid = f"frame_{i:03d}"
        img = Image.new("RGB", (64, 48), (40 + (i * 15) % 180, 90, 140))
        img.save(frames_dir / f"{fid}.jpg", "JPEG")
        img.save(thumbs_dir / f"{fid}.jpg", "JPEG")
        frames.append({
            "id": fid,
            "pair_id": f"auto_r1_{i:03d}",
            "thumb_url": f"/api/sessions/{sid}/thumbs/{fid}.jpg",
            "analysis": {"verdict": "pass", "quality_score": 95, "pose": {"detected_markers": 8, "elevation_deg": 25}},
        })
    meta["frames"] = frames
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def test_new_project_clears_scan_and_cad_meshes_from_both_viewports_at_once(live_studio_url: str) -> None:
    """Clicking + New immediately creates/selects Untitled Part and clears both viewports before session load finishes."""
    old = _seed_scanned_project(live_studio_url, "Old Part")
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page)
        assert not page.locator("#scanNextStepBar").is_visible()
        page.click('[data-testid="stage-tab-2"]')
        page.evaluate("() => window.__orbitscanStudio.pins.addPin({ stlPoint: [30, 20, 12], note: 'old pin' })")
        assert page.locator("#studioStageHost.has-surface-pins").count() == 1

        # Hold back the new project's GET /api/sessions/<new_id>, so only immediate clearing empties the viewports
        held: list[Any] = []
        page.route(
            "**/api/sessions/*",
            lambda route: route.continue_() if old in route.request.url else held.append(route),
        )
        page.click('[data-testid="top-new-project-btn"]')
        page.wait_for_function(
            """() => {
              const { scanViewport, cadViewport } = window.__orbitscanStudio;
              return [scanViewport, cadViewport].every((v) => !v.hasMesh() && !v.hasScanGhost() && !v.stage().mesh);
            }""",
            timeout=5000,
        )
        deadline = time.time() + 5
        while not held and time.time() < deadline:
            page.wait_for_timeout(50)
        assert held, "The new project was still loading when both viewports were already empty"
        assert page.locator("#studioTopProjectName").inner_text() == "Untitled Part"
        assert not page.locator('[data-testid="stage-draft-note"]').is_visible()
        assert page.locator("#studioStageHost.has-surface-pins").count() == 0
        assert page.locator('[data-testid^="surface-pin-"]').count() == 0
        cur = _api(live_studio_url, "/api/projects/current")
        assert cur["id"] and cur["id"] != old
        assert cur["name"] == "Untitled Part"

        for route in held:
            route.continue_()
        page.unroute("**/api/sessions/*")
        page.wait_for_function("() => document.getElementById('studioTopProjectName').textContent === 'Untitled Part'", timeout=10000)
        page.wait_for_timeout(400)
        state = page.evaluate(
            """() => {
              const { scanViewport, cadViewport } = window.__orbitscanStudio;
              return {
                meshes: scanViewport.hasMesh() || cadViewport.hasMesh(),
                layer: document.querySelector("[data-stage-layer][aria-pressed=true]").dataset.stageLayer,
                raw: document.getElementById("viewer3d").classList.contains("stage-vp-active"),
              };
            }"""
        )
        assert state == {"meshes": False, "layer": "raw", "raw": True}, "Nothing of the old project comes back late"

        # Typing a part name updates header and saves onto the Untitled Part project
        page.fill('[data-testid="s1-part-name"]', "Fresh Part")
        page.wait_for_function("() => document.getElementById('studioTopProjectName').textContent === 'Fresh Part'", timeout=5000)
        page.wait_for_timeout(800)
        assert _api(live_studio_url, "/api/projects/current")["name"] == "Fresh Part"


def test_new_project_creates_untitled_and_reopening_old_project_restores_mesh(live_studio_url: str) -> None:
    """Clicking + New creates a saved Untitled Part without leaving draft overlay stuck when reopening an old project."""
    sid = _seed_scanned_project(live_studio_url, "Keep Me")
    _seed_frames(sid, count=12)
    with _open_studio(live_studio_url, width=1440, height=900) as page:
        _wait_for_meshes(page)
        assert not page.locator("#scanNextStepBar").is_visible()
        # Verify #filmstrip fills #filmstripPanel cleanly at 1440x900 with zero dead bottom void
        gap_px = page.evaluate(
            """() => {
              const panel = document.getElementById("filmstripPanel");
              const strip = document.getElementById("filmstrip");
              const padB = parseFloat(getComputedStyle(panel).paddingBottom) || 0;
              return (panel.getBoundingClientRect().bottom - padB) - strip.getBoundingClientRect().bottom;
            }"""
        )
        assert gap_px < 32, f"Expected #filmstrip to fill #filmstripPanel, got {gap_px:.1f}px bottom gap"

        page.click('[data-testid="top-new-project-btn"]')
        page.wait_for_function("() => document.getElementById('studioTopProjectName').textContent === 'Untitled Part'", timeout=10000)
        cur = _api(live_studio_url, "/api/projects/current")
        assert cur["id"] != sid and cur["name"] == "Untitled Part"
        assert not page.evaluate("() => window.__orbitscanStudio.scanViewport.hasMesh()")
        assert not page.locator('[data-testid="stage-draft-note"]').is_visible()

        page.select_option('[data-testid="s1-filament-select"]', "TPU")
        page.fill('[data-testid="s1-agent-notes"]', "only for the next part")
        page.wait_for_timeout(900)  # longer than the setup's save delay
        saved = _api(live_studio_url, f"/api/sessions/{sid}")
        assert "only for the next part" not in json.dumps(saved)

        # Reopen "Keep Me" via Projects drawer -> mesh returns and draft overlay stays hidden
        page.click('[data-testid="top-projects-btn"]')
        page.locator('[data-testid="projects-drawer"] .studio-proj-open-btn', has_text="Keep Me").click()
        page.wait_for_function("() => document.getElementById('studioTopProjectName').textContent === 'Keep Me'", timeout=10000)
        _wait_for_meshes(page)
        assert not page.locator('[data-testid="stage-draft-note"]').is_visible()
        assert page.locator("#cadNotes").input_value() == ""


@pytest.mark.parametrize("width", [1440, 1280, 1024, 375])
def test_tab_strips_never_overlap_or_get_cut_off(live_studio_url: str, width: int) -> None:
    _seed_scanned_project(live_studio_url, "Layout Part")
    with _open_studio(live_studio_url, width=width, height=812 if width < 400 else 900) as page:
        problems: list[str] = []
        for stage in (1, 2, 3, 4):
            page.click(f'[data-testid="stage-tab-{stage}"]')
            page.wait_for_timeout(120)
            if stage == 1 and not page.locator("#s1SetupBody").is_visible():
                page.click('[data-testid="s1-setup-toggle"]')
            for selector in ("#studioStageStrip", ".studio-topbar", ".seg-group", ".preset-hero-bar", "#studioStageToolbar", '[data-testid="s5-ext-chips"]'):
                problems += [f"stage {stage}: {p}" for p in _strip_problems(page, selector)]
            overflow = page.evaluate("() => document.documentElement.scrollWidth - innerWidth")
            if overflow > 0:
                problems.append(f"stage {stage}: page is {overflow}px too wide")
        page.click('[data-testid="open-rig-defaults-btn"]')
        tabs = page.locator(".studio-drawer-tabs").first
        style = tabs.evaluate("(el) => { const s = getComputedStyle(el); return [s.display, s.flexWrap, s.gap, s.padding]; }")
        assert style == ["flex", "wrap", "6px", "10px 14px"]
        assert tabs.locator("button").count() == 6
        for tab_id in ("defaults", "hardware", "printers", "ai", "alerts", "guides"):
            page.click(f'[data-testid="rig-drawer-tab-{tab_id}"]')
            problems += [f"drawer {tab_id}: {p}" for p in _strip_problems(page, ".studio-drawer-tabs")]
            wide = page.evaluate("() => { const b = document.getElementById('studioRigDrawer'); return b.scrollWidth - b.clientWidth; }")
            if wide > 1:
                problems.append(f"drawer {tab_id}: scrolls sideways by {wide}px")
        assert not problems, "\n".join(problems)


def test_phone_and_rig_controls_live_only_in_the_hardware_drawer(live_studio_url: str) -> None:
    """Stage 1 has no left column any more. Pairing and rig controls are the same live elements, moved."""
    with _open_studio(live_studio_url) as page:
        assert page.locator("aside.sidebar").evaluate_all("(els) => els.every((el) => !el.getClientRects().length)")
        for el in ("#qrPhone", '[data-testid="phone-pair-status"]', "#esp32Drawer", "#printerSelect"):
            assert page.locator(el).count() == 1
            assert not page.locator(el).is_visible(), f"{el} must not show in Stage 1"
        main = page.locator("#studioMainCol").bounding_box()
        capture = page.locator("#viewScan").bounding_box()
        assert main and capture and capture["width"] > main["width"] - 60, "The capture panel uses the full width"

        page.click('[data-testid="top-phone-chip"]')
        assert page.locator('[data-testid="rig-drawer-tab-hardware"]').get_attribute("aria-selected") == "true"
        drawer = page.locator('[data-testid="rig-defaults-drawer"]')
        for el in ("#qrPhone", "#esp32Drawer", "#rigUrlInput"):
            page.locator(el).wait_for(state="visible", timeout=5000)
            assert drawer.locator(el).count() == 1
        assert drawer.locator('[data-testid="phone-pair-status"]').count() == 1
        page.wait_for_function("() => document.getElementById('qrPhone').naturalWidth > 50", timeout=10000)


def test_notes_are_saved_with_the_project_and_reach_the_agent_and_the_chat(live_studio_url: str) -> None:
    note = "Bore must be 11.0 mm. Ignore the logo."
    _seed_scanned_project(live_studio_url, "Earlier Part", with_cad=False)
    with _open_studio(live_studio_url) as page:
        page.click('[data-testid="top-new-project-btn"]')
        page.fill('[data-testid="s1-part-name"]', "Noted Part")
        page.fill('[data-testid="s1-agent-notes"]', note)
        page.select_option('[data-testid="s1-scan-quality"]', "ultra")
        page.click('[data-testid="s1-create-scan-btn"]')
        page.wait_for_function("() => document.getElementById('studioTopProjectName').textContent === 'Noted Part'", timeout=10000)
        sid = next(p["id"] for p in _api(live_studio_url, "/api/sessions") if p["name"] == "Noted Part")
        saved = _api(live_studio_url, f"/api/sessions/{sid}")["auto_pipeline"]
        assert saved["notes"] == note
        assert saved["scan_recipe"] == "ultra"
        assert page.locator("#cadNotes").input_value() == note
        assert page.locator("#autoScanRecipe").input_value() == "ultra"

        # Both ways: the original controls update the setup, and an edit is saved by itself
        page.evaluate(
            """() => {
              const notes = document.getElementById("cadNotes");
              notes.value += " Keep both ribs.";
              notes.dispatchEvent(new Event("input", { bubbles: true }));
              const recipe = document.getElementById("autoScanRecipe");
              recipe.value = "fast";
              recipe.dispatchEvent(new Event("change", { bubbles: true }));
            }"""
        )
        if not page.locator("#s1SetupBody").is_visible():
            page.click('[data-testid="s1-setup-toggle"]')
        assert page.locator('[data-testid="s1-agent-notes"]').input_value() == f"{note} Keep both ribs."
        assert page.locator('[data-testid="s1-scan-quality"]').input_value() == "fast"
        final = f"{note} Keep both ribs. Matte black."
        page.fill('[data-testid="s1-agent-notes"]', final)
        page.select_option('[data-testid="s1-scan-quality"]', "high")
        assert page.locator("#cadNotes").input_value() == final
        page.wait_for_timeout(1200)
        saved = _api(live_studio_url, f"/api/sessions/{sid}")["auto_pipeline"]
        assert (saved["notes"], saved["scan_recipe"]) == (final, "high")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("() => document.getElementById('studioTopProjectName').textContent === 'Noted Part'", timeout=15000)
        assert page.locator('[data-testid="s1-agent-notes"]').input_value() == final

        # Starting a run sends the notes with the job and shows them in Agent Chat as the run brief
        runs: list[dict] = []

        def handle_run(route: Any) -> None:
            runs.append(json.loads(route.request.post_data or "{}"))
            job = {"id": "job_notes_01", "scan_id": sid, "status": "queued", "stage": "inspect", "log": [], "artifacts": []}
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "job_id": job["id"], "job": job}))

        page.route("**/api/cad-agent/run", handle_run)
        page.click('[data-testid="stage-tab-2"]')
        assert final in page.locator('[data-testid="s2-brief-strip"]').inner_text()
        brief_gap = page.evaluate(
            """() => {
              const text = document.getElementById("s2BriefText").getBoundingClientRect();
              const btn = document.getElementById("btnS2EditBrief").getBoundingClientRect();
              return btn.left - text.right;
            }"""
        )
        assert 0 <= brief_gap <= 28, f"Expected Edit in Scan & Mesh close to Run brief, got gap={brief_gap:.1f}px"
        page.evaluate("() => document.getElementById('btnRunCadAgent').click()")
        page.wait_for_function("() => document.querySelector('[data-testid=chat-run-brief]')", timeout=5000)
        assert runs and runs[0]["notes"] == final
        assert final in (page.locator('[data-testid="chat-run-brief"]').last.text_content() or "")


def test_manual_arm_scan_quality_uses_shots_per_ring(live_studio_url: str) -> None:
    with _open_studio(live_studio_url) as page:
        quality = page.locator('[data-testid="s1-scan-quality"]')
        labels = quality.locator("option").all_inner_texts()
        assert labels == [
            "Fast 2-Ring · 36 shots",
            "High-Detail 4-Ring · 72 shots",
            "Ultra CAD 4-Ring · 96 shots",
            "Max Detail 5-Ring · 180 shots",
        ]
        # The arm mode is a rig control, shown in the hardware drawer once a rig is connected
        page.evaluate("() => [...document.querySelectorAll('#rigArmModeGroup button')].find((b) => /manual/i.test(b.textContent)).click()")
        page.wait_for_function("() => document.getElementById('s1ScanQuality').options.length === 4 && document.getElementById('s1ScanQuality').options[0].value === '12'", timeout=5000)
        quality.select_option("24")
        assert page.locator("#manualArmShotsSelect").input_value() == "24"


def test_calibrate_rig_wizard_shows_the_phone_under_a_centering_reticle(live_studio_url: str) -> None:
    sid = _seed_scanned_project(live_studio_url, "Rig Part", with_cad=False)
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page, cad=False)
        if not page.locator("#s1SetupBody").is_visible():
            page.click('[data-testid="s1-setup-toggle"]')
        page.click('[data-testid="s1-calibrate-rig-btn"]')
        canvas = page.locator('#rigCalWizardModal [data-testid="rig-cal-live-view"]')
        canvas.wait_for(state="visible", timeout=5000)
        assert canvas.get_attribute("id") == "rigCalLiveCanvas"
        assert "Prepare & Center Platter" in page.locator("#rigCalWizardModal").inner_text()
        reticle = page.locator('[data-testid="rig-cal-reticle"]')
        assert reticle.is_visible()
        assert reticle.locator(".ring").count() == 3 and reticle.locator(".line").count() == 2
        assert page.locator('[data-testid="rig-cal-torch-btn"]').is_visible()
        assert page.locator('[data-testid="rig-cal-focus-btn"]').is_visible()

        # No phone: one button leads to pairing
        connect = page.locator('[data-testid="rig-cal-connect-phone-btn"]')
        assert connect.inner_text() == "Connect iPhone in Rig & Defaults"
        connect.click()
        page.locator("#qrPhone").wait_for(state="visible", timeout=5000)
        assert not page.locator("#rigCalWizardModal").is_visible()
        page.click("#btnCloseStudioRigDrawer")

        # With a phone, its frames are mirrored into the wizard
        phone = page.context.new_page()
        phone.goto(f"{live_studio_url}/api/config/public")
        phone.evaluate(_FAKE_PHONE_JS, sid)
        page.wait_for_function("() => document.getElementById('studioTopPhoneDot').className.includes('ok') || !document.getElementById('studioTopPhoneLabel').textContent.includes('Pair')", timeout=10000)
        page.click('[data-testid="s1-calibrate-rig-btn"]')
        page.wait_for_function(
            """() => {
              const c = document.getElementById("rigCalLiveCanvas");
              if (!c || c.width !== 640) return false;
              const [r, g, b] = c.getContext("2d").getImageData(320, 60, 1, 1).data;
              return r > 180 && g < 90 && b < 90;
            }""",
            timeout=10000,
        )
        assert page.locator("#rigCalReticleHint").inner_text() == "Center platter in reticle"
        assert not connect.is_visible()
        page.keyboard.press("Escape")
        assert not page.locator("#rigCalWizardModal").is_visible()


def test_stage_maximize_restores_with_button_and_escape(live_studio_url: str) -> None:
    _seed_scanned_project(live_studio_url, "Big View")
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page)
        page.click('[data-testid="stage-tab-2"]')
        page.evaluate("() => window.__orbitscanStudio.pins.addPin({ stlPoint: [30, 20, 12], openPopover: false })")
        slot = page.locator("#studioStageViewportSlot")
        before = slot.bounding_box()
        btn = page.locator('[data-testid="stage-maximize-btn"]')
        assert btn.inner_text() == "⤢ Maximize"
        for restore in ("button", "escape"):
            btn.click()
            page.wait_for_timeout(200)
            big = slot.bounding_box()
            assert big and before and big["height"] > before["height"] * 1.6
            assert btn.inner_text() == "⤡ Restore"
            assert not page.locator("#viewCadAgent").is_visible()
            assert page.locator('[data-testid="top-new-project-btn"]').is_visible()
            assert page.locator('[data-testid="layer-raw-btn"]').is_visible()
            canvas = page.locator("#cadViewer3d canvas").bounding_box()
            assert canvas and abs(canvas["height"] - big["height"]) < 3, "The 3D view fills the bigger stage"
            # The pin moved with the bigger picture and still sits on its surface point
            off = page.evaluate(
                """() => {
                  const want = window.__orbitscanStudio.cadViewport.projectStlPoint([30, 20, 12]);
                  const c = document.querySelector("#cadViewer3d canvas").getBoundingClientRect();
                  const a = document.querySelector("[data-testid=pin-anchor-1]").getBoundingClientRect();
                  return Math.hypot(a.x + a.width / 2 - c.x - want.x, a.y + a.height / 2 - c.y - want.y);
                }"""
            )
            assert off < 1.5
            if restore == "button":
                btn.click()
            else:
                page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            assert abs(slot.bounding_box()["height"] - before["height"]) < 2
            assert btn.inner_text() == "⤢ Maximize"
            assert page.locator("#viewCadAgent").is_visible()


def test_swap_puts_the_phone_on_the_main_stage_and_back(live_studio_url: str) -> None:
    sid = _seed_scanned_project(live_studio_url, "Swap Part")
    where = """() => {
      const pip = document.getElementById("studioPhonePip");
      const inPip = (id) => pip.contains(document.getElementById(id));
      return { phoneInPip: inPip("liveViewCanvas"), modelInPip: inPip("viewer3d") };
    }"""
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page)
        phone = page.context.new_page()
        phone.goto(f"{live_studio_url}/api/config/public")
        phone.evaluate(_FAKE_PHONE_JS, sid)

        # The floating window never covers the toolbar with Swap and Maximize
        for stage in (3, 2, 1):
            page.click(f'[data-testid="stage-tab-{stage}"]')
            if stage == 3:
                page.click('[data-testid="stage-phone-pip-btn"]')
                page.wait_for_function("() => document.getElementById('liveViewCanvas').width === 640", timeout=10000)
            pip = page.locator('[data-testid="phone-live-view-pip"]').bounding_box()
            toolbar = page.locator("#studioStageToolbar").bounding_box()
            assert pip and toolbar and pip["y"] + pip["height"] <= toolbar["y"], f"stage {stage}"

        page.click('[data-testid="stage-swap-view-btn"]')
        assert page.evaluate(where) == {"phoneInPip": False, "modelInPip": True}
        live = page.locator("#liveViewCanvas").bounding_box()
        model = page.locator("#viewer3d canvas").bounding_box()
        assert live and model and live["height"] > model["height"], "The phone picture is the big one now"
        assert model["width"] > 200 and model["height"] > 100
        assert page.evaluate("() => window.__orbitscanStudio.scanViewport.hasMesh()")
        # Camera controls and the platter crosshair come along
        crosshair = page.locator('[data-testid="pip-crosshair-btn"]')
        assert page.locator("#btnPipTorch").is_visible() and crosshair.is_visible()
        crosshair.click()
        assert page.locator('[data-testid="stage-platter-reticle"]').is_visible()

        # It works together with Maximize, and the button in the floating window swaps back
        page.click('[data-testid="stage-maximize-btn"]')
        page.wait_for_timeout(200)
        assert page.locator("#liveViewCanvas").bounding_box()["height"] > live["height"] * 1.4
        page.click('[data-testid="pip-swap-view-btn"]')
        assert page.evaluate(where) == {"phoneInPip": True, "modelInPip": False}
        page.wait_for_timeout(200)
        assert page.locator("#viewer3d canvas").bounding_box()["height"] > 450
        page.click('[data-testid="stage-maximize-btn"]')
        page.click('[data-testid="pip-swap-view-btn"]')
        page.click("#btnClosePhonePip")
        assert page.evaluate(where) == {"phoneInPip": False, "modelInPip": True}
        assert not page.locator('[data-testid="phone-live-view-pip"]').is_visible()
        assert page.locator("#liveViewCanvas").is_visible()
        page.click('[data-testid="stage-swap-view-btn"]')
        assert page.evaluate(where) == {"phoneInPip": True, "modelInPip": False}
        assert page.locator("#viewer3d canvas").is_visible()


def test_mouse_wheel_scrolls_over_every_card(live_studio_url: str) -> None:
    """A real wheel over the left and main cards scrolls the workspace, in every stage and in the drawer."""
    _seed_scanned_project(live_studio_url, "Scroll Part")
    top_js = "() => Math.max(document.scrollingElement.scrollTop, document.getElementById('studioMainCol').scrollTop)"
    with _open_studio(live_studio_url, height=700) as page:
        _wait_for_meshes(page)
        spots = {1: ["#stage1Panel", "#s1AutopilotCard", "#viewScan"], 2: ["#s3ConnectorBar", "#viewCadAgent"], 3: ["#stage4Panel"], 4: ["#viewExtensions"]}
        for stage, cards in spots.items():
            page.click(f'[data-testid="stage-tab-{stage}"]')
            if stage == 1 and not page.locator("#s1SetupBody").is_visible():
                page.click('[data-testid="s1-setup-toggle"]')
            for card in cards:
                for x_part in (0.12, 0.6):
                    page.evaluate("() => { document.scrollingElement.scrollTop = 0; document.getElementById('studioMainCol').scrollTop = 0; }")
                    box = page.locator(card).bounding_box()
                    assert box, card
                    if box["y"] > 660:
                        page.evaluate("(dy) => { document.scrollingElement.scrollTop += dy; document.getElementById('studioMainCol').scrollTop += dy; }", box["y"] - 500)
                        box = page.locator(card).bounding_box()
                    start = page.evaluate(top_js)
                    page.mouse.move(box["x"] + box["width"] * x_part, min(box["y"] + 60, 690))
                    page.mouse.wheel(0, 240)
                    page.wait_for_function(f"(start) => ({top_js})() > start", arg=start, timeout=3000)
        page.set_viewport_size({"width": 1440, "height": 460})
        page.click('[data-testid="top-rig-chip"]')
        body = page.locator("#studioRigDrawerScroll")
        box = body.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + 80)
        page.mouse.wheel(0, 240)
        page.wait_for_function("() => document.getElementById('studioRigDrawerScroll').scrollTop > 0", timeout=3000)


@pytest.mark.parametrize("width,height", [(1440, 900), (375, 812)])
def test_pin_note_opens_beside_the_pin_and_covers_neither_point_nor_badge(live_studio_url: str, width: int, height: int) -> None:
    _seed_scanned_project(live_studio_url, "Pinned Part")
    with _open_studio(live_studio_url, width=width, height=height) as page:
        _wait_for_meshes(page)
        page.click('[data-testid="stage-tab-2"]')
        page.click('[data-testid="stage-pin-btn"]')
        stage = page.locator("#studioStageViewportSlot").bounding_box()
        for n, (fx, fy) in enumerate(((0.5, 0.5), (0.3, 0.72), (0.7, 0.25)), start=1):
            click = (stage["x"] + stage["width"] * fx, stage["y"] + stage["height"] * fy)
            page.mouse.click(*click)
            popover = page.locator('[data-testid="pin-note-popover"]')
            popover.wait_for(state="visible", timeout=3000)
            anchor = page.locator(f'[data-testid="pin-anchor-{n}"]').bounding_box()
            badge = page.locator(f'[data-testid="surface-pin-{n}"]').bounding_box()
            box = popover.bounding_box()
            assert anchor and badge and box
            center = (anchor["x"] + anchor["width"] / 2, anchor["y"] + anchor["height"] / 2)
            assert abs(center[0] - click[0]) < 2 and abs(center[1] - click[1]) < 2, "The anchor is exactly where the user clicked"
            assert 5 <= anchor["width"] <= 12
            assert not _rects_overlap(box, anchor), "The note must not cover the surface point"
            assert not _rects_overlap(box, badge), "The note must not cover the badge"
            assert not _rects_overlap(badge, anchor), "The badge is lifted off the surface point"
            lift = center[1] - (badge["y"] + badge["height"] / 2)
            assert 24 <= abs(lift) <= 32
            if width >= 1024:
                assert popover.get_attribute("data-side") in ("left", "right")
                assert box["x"] >= anchor["x"] + anchor["width"] or box["x"] + box["width"] <= anchor["x"]
            leader = page.locator(f'[data-testid="pin-leader-{n}"]')
            assert leader.evaluate("(el) => getComputedStyle(el).strokeWidth") == "1.5px"
            assert page.locator('[data-testid="pin-popover-connector"]').evaluate("(el) => el.getTotalLength()") > 8
            note = page.locator('[data-testid="pin-note-input"]')
            attrs = note.evaluate(
                """(el) => ({
                  tag: el.tagName, form: Boolean(el.closest("form")), name: el.name, id: el.id,
                  off: ["autocomplete", "data-1p-ignore", "data-lpignore", "data-bwignore", "data-form-type"].map((a) => el.getAttribute(a)),
                })"""
            )
            assert attrs == {"tag": "TEXTAREA", "form": False, "name": "", "id": "", "off": ["off", "true", "true", "true", "other"]}
            note.fill(f"change {n}")
            save = page.locator('[data-testid="pin-save-note-btn"]').bounding_box()
            assert save["y"] + save["height"] <= box["y"] + box["height"] + 1, "Save is in view without scrolling the note"
            page.click('[data-testid="pin-save-note-btn"]')
        for field in ("#cadAiApiKey", "#connApiTokenInput", "#onboardAiApiKey"):
            loc = page.locator(field)
            assert loc.get_attribute("autocomplete") == "new-password", field
            assert loc.get_attribute("data-1p-ignore") == "true", field


@pytest.mark.parametrize("width,height", [(1440, 900), (375, 812)])
def test_stop_rig_stays_reachable_while_the_rig_moves(live_studio_url: str, width: int, height: int) -> None:
    """Stop Rig is on screen, uncovered and one click away in every stage, drawer and view while a scan runs."""
    _seed_scanned_project(live_studio_url, "Stop Reach")
    reach_js = """() => {
      window.__orbitscanStudio.syncState({ autoScan: { status: "running", captured_photos: 5 } });
      const b = document.getElementById("btnTopStopRig");
      const r = b.getBoundingClientRect();
      const hit = [0.1, 0.5, 0.9].every((x) => b.contains(document.elementFromPoint(r.x + r.width * x, r.y + r.height / 2)));
      return !b.hidden && hit && r.x >= 0 && r.right <= innerWidth && r.y >= 0 && r.bottom <= innerHeight;
    }"""
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page)
        page.set_viewport_size({"width": width, "height": height})

        def check(where: str) -> None:
            assert page.evaluate(reach_js), f"Stop Rig is hidden, covered or off screen: {where} at {width}px"

        for stage in (4, 3, 2, 1):
            page.click(f'[data-testid="stage-tab-{stage}"]')
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            check(f"stage {stage}, scrolled down")
        page.evaluate("() => window.scrollTo(0, 0)")

        page.click('[data-testid="open-rig-defaults-btn"]')
        page.click('[data-testid="rig-drawer-tab-hardware"]')
        check("Hardware & Rig drawer")
        page.click("#btnCloseStudioRigDrawer")
        page.click('[data-testid="stage-maximize-btn"]')
        page.click('[data-testid="stage-swap-view-btn"]')
        check("maximized and swapped")

        # One click sends the stop for the open project
        with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/auto-scan/stop"), timeout=5000):
            check("before the click")
            page.evaluate("() => document.getElementById('btnTopStopRig').click()")


def test_each_project_setting_has_one_visible_home(live_studio_url: str) -> None:
    """Every control for a setting is found by what it offers, so a duplicate with a new id is found too."""
    _seed_scanned_project(live_studio_url, "One Home")
    visible_js = """() => {
      const shown = (el) => el.checkVisibility({ visibilityProperty: true, opacityProperty: true });
      // A pipeline step's own inputs (for a quote, a slicer job...) belong to that extension, not to the project
      const selects = [...document.querySelectorAll("select")].filter(shown).filter((s) => !s.closest("#extPipelinesPanel, #extWorkspace"));
      const has = (...values) => selects.filter((s) => values.every((v) => [...s.options].some((o) => o.value === v))).map((s) => s.id);
      const byText = (re) => [...document.querySelectorAll("button")].filter(shown).filter((b) => re.test(b.textContent)).map((b) => b.id || b.textContent.trim());
      return {
        surface: has("standard", "smooth_plastic"),
        filament: has("PETG", "PLA", "ASA"),
        supports: has("off", "PETG", "PLA"),
        quality: [...has("fast", "high", "ultra"), ...has("12", "18", "24"),
          ...["heroScanPresetGroup"].filter((id) => shown(document.getElementById(id)))],
        scale: has("standard", "macro"),
        goal: [...new Set([...document.querySelectorAll("[data-goal]")].filter(shown).map((b) => b.parentElement.id))],
        budget: [...document.querySelectorAll("input")].filter(shown).filter((i) => /shot budget/i.test(i.getAttribute("aria-label") || "")).map((i) => i.id),
        notes: ["s1AgentNotes", "cadNotes"].filter((id) => shown(document.getElementById(id))),
        autopilot: ["s1AutopilotToggle", "chkAutopilotEnabled"].filter((id) => document.getElementById(id).getClientRects().length),
        calibrate: byText(/Calibrate Rig/),
      };
    }"""
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page)
        if not page.locator("#s1SetupBody").is_visible():
            page.click('[data-testid="s1-setup-toggle"]')
        if not page.locator("#s1ScaleSelect").is_visible():
            page.click('#s1AdvancedCaptureDetails > summary')
        stage1 = page.evaluate(visible_js)
        assert {k: len(v) for k, v in stage1.items()} == dict.fromkeys(stage1, 1), stage1
        assert stage1["surface"] == ["s1SurfaceSelect"]
        assert stage1["filament"] == ["s1FilamentSelect"]
        assert stage1["supports"] == ["s1SupportMaterial"]
        assert stage1["quality"] == ["s1ScanQuality"]

        # AI provider and model are chosen in Stage 2 only; Stage 3 links there
        pickers_js = """() => [...document.querySelectorAll("select, input")]
          .filter((el) => el.checkVisibility({ visibilityProperty: true, opacityProperty: true }))
          .filter((el) => el.options ? [...el.options].some((o) => o.value === "ollama") : /model id/i.test(el.placeholder))
          .map((el) => el.id)"""
        homes = {1: [], 2: ["s3AiProviderSelect", "s3AiModelInput"], 3: [], 4: []}
        for stage, expected in homes.items():
            page.click(f'[data-testid="stage-tab-{stage}"]')
            page.wait_for_timeout(150)
            assert page.evaluate(pickers_js) == expected, f"AI provider/model pickers in stage {stage}"
        page.click('[data-testid="stage-tab-3"]')
        page.click('[data-testid="s4-change-model-btn"]')
        assert page.evaluate("() => [document.body.dataset.studioStage, document.activeElement.id]") == ["2", "s3AiProviderSelect"]

        for stage in (2, 3, 4):
            page.click(f'[data-testid="stage-tab-{stage}"]')
            page.wait_for_timeout(150)
            elsewhere = {k: v for k, v in page.evaluate(visible_js).items() if v}
            if stage == 2 and elsewhere.get("notes") == ["cadNotes"]:
                # With a finished CAD this box takes what to change in the next revision, not the project's notes
                assert page.locator("#cadNotesLabel").inner_text() == "Follow-Up Refinement Instructions"
                del elsewhere["notes"]
            assert not elsewhere, f"Stage {stage} repeats settings that live in Stage 1: {elsewhere}"


def test_stage_aim_rig_button_and_resize_handle(live_studio_url: str) -> None:
    sid = _seed_scanned_project(live_studio_url, "Aim & Resize Part")
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page)
        aim_btn = page.locator('[data-testid="stage-aim-rig-btn"]')
        assert aim_btn.is_visible()
        assert aim_btn.is_disabled(), "Aim Rig must start disabled while rig is disconnected"

        # Enable simulated rig state in UI and verify Aim Rig sends POST .../rig/aim-to-view
        aim_calls: list[dict] = []

        def handle_aim(route: Any) -> None:
            aim_calls.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "ok": True,
                        "moved": True,
                        "solved": {
                            "turntable_deg": 45.0,
                            "unwrapped_turntable_deg": 45.0,
                            "arm_deg": 35.0,
                            "requested_elevation_deg": 35.0,
                            "arm_clamped": False,
                            "arm_clamped_reason": None,
                            "pose_source": "nominal_orbit",
                        },
                        "warnings": [],
                        "rig": {"connected": True, "busy": False, "arm_homed": True, "turntable_deg": 45.0, "arm_deg": 35.0},
                    }
                ),
            )

        page.route(f"**/api/sessions/{sid}/rig/aim-to-view", handle_aim)
        page.evaluate(
            """() => {
              window.__orbitscanStudio.syncState({
                rig: { connected: true, busy: false, arm_homed: true, elev_mode: "servo", turntable_deg: 0, arm_deg: 25 },
              });
            }"""
        )
        assert aim_btn.is_enabled()
        aim_btn.click()
        page.wait_for_timeout(200)
        assert len(aim_calls) == 1
        assert aim_calls[0]["confirm_hardware"] is True
        assert aim_calls[0]["move"] is True
        assert aim_calls[0]["mesh_space"] == "scan"
        assert len(aim_calls[0]["view_dir_stl"]) == 3

        # Aim Rig stays visible on Stage 2 (CAD) and Stage 3 (Heatmap)
        for stage in (2, 3):
            page.click(f'[data-testid="stage-tab-{stage}"]')
            assert aim_btn.is_visible()

        # Drag the bottom resize handle down, verify taller slot, then double-click to reset
        handle = page.locator('[data-testid="stage-resize-handle"]')
        slot = page.locator("#studioStageViewportSlot")
        page.click('[data-testid="stage-tab-1"]')
        h_before = slot.bounding_box()["height"]
        hb = handle.bounding_box()
        page.mouse.move(hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2)
        page.mouse.down()
        page.mouse.move(hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2 + 120)
        page.mouse.up()
        page.wait_for_timeout(150)
        h_after = slot.bounding_box()["height"]
        assert h_after > h_before + 90, f"Expected viewport resize > +90px, got {h_before} -> {h_after}"
        handle.dblclick()
        page.wait_for_timeout(150)
        h_reset = slot.bounding_box()["height"]
        assert abs(h_reset - h_before) < 4, f"Expected double-click reset to ~{h_before}, got {h_reset}"


def test_triage_setup_failure_shows_restart_button_and_uses_updated_model(live_studio_url: str) -> None:
    sid = _seed_scanned_project(live_studio_url, "Triage Retry Part", with_cad=False)
    runs: list[dict] = []
    failed_job = {
        "id": "job_fail_400",
        "scan_id": sid,
        "status": "failed",
        "ui_state": "failed_setup",
        "stage": "error",
        "ai_provider": "google_gemini",
        "model": "gemini-4-neon",
        "error": "Client error '400 Bad Request'",
        "failure_guidance": {
            "category": "auth_or_config",
            "needs_setup": True,
            "headline": "AI provider, model, or CLI setup needs attention",
            "summary": "Adjust settings and click Restart Rebuild.",
        },
        "artifacts": [],
        "log": [],
    }

    def handle_run(route: Any) -> None:
        runs.append(json.loads(route.request.post_data or "{}"))
        job = {"id": "job_restarted_01", "scan_id": sid, "status": "queued", "stage": "inspect", "log": [], "artifacts": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "job_id": job["id"], "job": job}))

    def handle_job(route: Any) -> None:
        route.fulfill(status=200, content_type="application/json", body=json.dumps(failed_job))

    def handle_jobs(route: Any) -> None:
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"jobs": [failed_job]}))

    saved_cfg: dict[str, Any] = {
        "ai_provider": "google_gemini",
        "model": "gemini-4-neon",
        "cad_adapter": "solidcraft",
    }

    def handle_cfg(route: Any) -> None:
        body = json.loads(route.request.post_data or "{}")
        saved_cfg.update({k: v for k, v in body.items() if v is not None})
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "config": dict(saved_cfg), "configured": True}),
        )

    def handle_status(route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "config": dict(saved_cfg), "configured": True}),
        )

    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page, cad=False)
        page.route("**/api/cad-agent/run", handle_run)
        page.route("**/api/cad-agent/jobs/job_fail_400", handle_job)
        page.route("**/api/cad-agent/jobs*", handle_jobs)
        page.route("**/api/cad-agent/config", handle_cfg)
        page.route("**/api/cad-agent/status*", handle_status)
        page.click('[data-testid="stage-tab-2"]')
        page.evaluate(
            """(job) => {
              window.__orbitscanStudio.syncState({ cadJob: job });
            }""",
            failed_job,
        )
        restart_btn = page.locator('[data-testid="s3-restart-job-btn"]')
        assert restart_btn.is_visible()
        page.select_option('[data-testid="s3-ai-provider-select"]', "t3_code")
        page.fill('[data-testid="s3-ai-model-input"]', "claudeAgent:claude-opus-5-6")
        page.locator('[data-testid="s3-ai-model-input"]').dispatch_event("change")
        page.wait_for_timeout(150)
        page.evaluate(
            """(job) => {
              window.__orbitscanStudio.syncState({ cadJob: job });
            }""",
            failed_job,
        )
        restart_btn.click()
        page.wait_for_timeout(400)
        assert runs, "Expected Restart Rebuild to POST /api/cad-agent/run"
        assert runs[-1]["ai_provider"] == "t3_code"
        assert runs[-1]["model"] == "claudeAgent:claude-opus-5-6"


def test_save_and_continue_preserves_armed_state_budget_and_name(live_studio_url: str) -> None:
    """Clicking Save & Continue on an empty new project saves in place without disarming AI or wiping budget/brief."""
    _seed_scanned_project(live_studio_url, "Existing Scanned Part", with_cad=False)
    new_project_posts: list[str] = []

    with _open_studio(live_studio_url) as page:
        page.on(
            "request",
            lambda req: new_project_posts.append(req.url)
            if req.method == "POST" and req.url.endswith("/api/projects/new")
            else None,
        )
        btn = page.locator('[data-testid="s1-create-scan-btn"]')
        page.click('[data-testid="top-new-project-btn"]')
        page.wait_for_function(
            "() => document.getElementById('studioTopProjectName').textContent === 'Untitled Part'",
            timeout=10000,
        )
        assert btn.inner_text().strip() == "Save & Continue →"
        sid = str(_api(live_studio_url, "/api/projects/current")["id"])
        posts_before_save = len(new_project_posts)
        assert posts_before_save == 1

        # Simulate arming AI Rig Control, raising shot budget to 24, and enabling scan photos on the new empty project
        meta_path = server.SCANS_DIR / sid / "session.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["active_vision_armed"] = True
        meta["active_vision_max_shots"] = 24
        meta["active_vision_max_shots_explicit"] = True
        ap = dict(meta.get("auto_pipeline") or {})
        ap["cad_include_scan_photos"] = True
        ap["cad_scan_photo_count"] = 16
        meta["auto_pipeline"] = ap
        meta_path.write_text(json.dumps(meta), encoding="utf-8")

        page.reload(wait_until="domcontentloaded")
        page.wait_for_function(
            "() => document.getElementById('studioTopProjectName').textContent === 'Untitled Part'",
            timeout=15000,
        )
        page.fill('[data-testid="s1-part-name"]', "Saved Armed Bracket")
        page.fill('[data-testid="s1-agent-notes"]', "Keep 40mm hole spacing.")
        page.click('[data-testid="s1-create-scan-btn"]')
        page.wait_for_function(
            "() => document.getElementById('studioTopProjectName').textContent === 'Saved Armed Bracket'",
            timeout=10000,
        )

        # Must save in place without hitting POST /api/projects/new again
        assert len(new_project_posts) == posts_before_save
        assert str(_api(live_studio_url, "/api/projects/current")["id"]) == sid
        saved = _api(live_studio_url, f"/api/sessions/{sid}")
        assert saved["name"] == "Saved Armed Bracket"
        assert saved["auto_pipeline"]["notes"] == "Keep 40mm hole spacing."
        assert saved["active_vision_armed"] is True
        assert saved["active_vision_max_shots"] == 24
        assert saved["auto_pipeline"]["cad_include_scan_photos"] is True
        assert saved["auto_pipeline"]["cad_scan_photo_count"] == 16

        # Re-opening setup preserves the saved part name
        assert not page.locator("#s1SetupBody").is_visible()
        page.click('[data-testid="s1-setup-toggle"]')
        assert page.locator('[data-testid="s1-part-name"]').input_value() == "Saved Armed Bracket"


def test_caliper_edit_mesh_removed_180_recipe_heatmap_below_toolbar_and_collapsible_cards(
    live_studio_url: str,
) -> None:
    """Covers caliper inline input/buttons, Edit Mesh removal, 180-shot recipe, heatmap strip placement, and collapsible cards."""
    sid = _seed_scanned_project(live_studio_url, "UX Polish Part", with_cad=True)
    rescale_calls: list[dict[str, Any]] = []

    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page, cad=True)

        # 1. Edit Mesh UI is completely removed
        assert page.locator("#btnStageEditMesh").count() == 0
        assert page.locator("#btnEditMesh").count() == 0
        assert page.locator("#meshEditPanel").count() == 0

        # 2. 180-photo capture option exists and persists
        if not page.locator("#s1SetupBody").is_visible():
            page.click('[data-testid="s1-setup-toggle"]')
        page.select_option('[data-testid="s1-scan-quality"]', "maximum")
        page.wait_for_timeout(800)
        assert _api(live_studio_url, f"/api/sessions/{sid}")["auto_pipeline"]["scan_recipe"] == "maximum"

        # 3. Caliper inline True mm input, Set True Distance, Popover (above ViewCube), and Clear
        def handle_rescale(route: Any) -> None:
            rescale_calls.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "ok": True,
                    "scale_factor": 1.1,
                    "before_extents_mm": {"x": 60.0, "y": 40.0, "z": 24.0},
                    "after_extents_mm": {"x": 66.0, "y": 44.0, "z": 26.4},
                    "can_undo": False,
                }),
            )

        page.route("**/api/sessions/*/rescale-caliper", handle_rescale)
        page.click('[data-testid="stage-caliper-btn"]')
        assert page.locator('[data-testid="stage-caliper-btn"]').get_attribute("aria-pressed") == "true"

        canvas = page.locator("#viewer3d canvas")
        cbox = canvas.bounding_box()
        assert cbox is not None
        page.mouse.click(cbox["x"] + cbox["width"] * 0.45, cbox["y"] + cbox["height"] * 0.50)
        page.mouse.click(cbox["x"] + cbox["width"] * 0.55, cbox["y"] + cbox["height"] * 0.50)

        readout = page.locator("#caliperReadout")
        readout.wait_for(state="visible", timeout=5000)
        assert readout.evaluate("(el) => getComputedStyle(el).pointerEvents") == "auto"

        inline_inp = page.locator('[data-testid="caliper-inline-true-mm"]')
        set_btn = page.locator('[data-testid="caliper-set-distance-btn"]')
        clear_btn = page.locator('[data-testid="caliper-clear-btn"]')
        inline_inp.wait_for(state="visible", timeout=5000)

        # Clicking Set True Distance while blank opens popover clear of bottom ViewCube
        set_btn.click()
        pop = page.locator("#caliperScalePopover")
        pop.wait_for(state="visible", timeout=5000)
        pop_box = pop.bounding_box()
        cube_box = page.locator(".viewport-viewcube").first.bounding_box()
        assert pop_box is not None
        if cube_box is not None:
            no_overlap = (
                pop_box["x"] + pop_box["width"] <= cube_box["x"] + 2
                or pop_box["x"] >= cube_box["x"] + cube_box["width"] - 2
                or pop_box["y"] + pop_box["height"] <= cube_box["y"] + 2
                or pop_box["y"] >= cube_box["y"] + cube_box["height"] - 2
            )
            assert no_overlap, (pop_box, cube_box)
        page.click("#btnCancelCaliperScale")
        assert pop.is_hidden()

        # Typing inline true mm and clicking Set True Distance sends POST /rescale-caliper
        span_text = readout.inner_text()
        import re as _re
        m = _re.search(r"A\s*→\s*B:\s*([\d.]+)\s*mm", span_text)
        measured = float(m.group(1)) if m else 20.0
        target_mm = round(measured * 1.1, 2)
        inline_inp.fill(str(target_mm))
        set_btn.click()
        page.wait_for_timeout(400)
        assert len(rescale_calls) == 1
        assert abs(float(rescale_calls[0]["true_distance_mm"]) - target_mm) < 1e-3

        # Clear hides the readout
        clear_btn.click()
        assert not readout.is_visible()
        page.click('[data-testid="stage-caliper-btn"]')

        # 4. Heatmap tolerance strip renders BELOW toolbar & layer group does not move
        # Ensure Heatmap button is enabled by seeding minimal mock metadata/toggle
        page.evaluate(
            """() => {
              const btn = document.getElementById('btnCadHeatmapToggle');
              if (btn) btn.disabled = false;
              const ctrl = document.getElementById('cadHeatmapControls');
              if (ctrl) ctrl.hidden = false;
            }"""
        )
        raw_box = page.locator("#stageLayerGroup").bounding_box()
        page.click('[data-testid="layer-heatmap-btn"]')
        page.wait_for_timeout(150)
        hm_layer_box = page.locator("#stageLayerGroup").bounding_box()
        toolbar_box = page.locator("#studioStageToolbar").bounding_box()
        hm_host_box = page.locator("#studioStageHeatmapHost").bounding_box()
        assert raw_box and hm_layer_box and toolbar_box
        assert abs(hm_layer_box["x"] - raw_box["x"]) < 1.0
        assert abs(hm_layer_box["y"] - raw_box["y"]) < 1.0
        if hm_host_box:
            assert hm_host_box["y"] >= toolbar_box["y"] + toolbar_box["height"] - 1.0
        page.click('[data-testid="layer-cad-btn"]')
        cad_layer_box = page.locator("#stageLayerGroup").bounding_box()
        assert cad_layer_box and abs(cad_layer_box["x"] - raw_box["x"]) < 1.0
        assert abs(cad_layer_box["y"] - raw_box["y"]) < 1.0
        assert page.locator("#studioStageHeatmapHost").is_hidden()

        # 5. Consistent collapsible cards across Stages 1-4 + persistence across reload
        page.click('[data-testid="stage-tab-1"]')
        for key in ("s1-radar", "s1-filmstrip", "s1-build"):
            btn = page.locator(f'[data-testid="card-collapse-toggle-{key}"]')
            body = page.locator(f"#cardBody-{key}")
            assert btn.get_attribute("aria-expanded") == "true"
            btn.click()
            assert btn.get_attribute("aria-expanded") == "false"
            assert not body.is_visible()

        page.click('[data-testid="stage-tab-2"]')
        for key in ("s2-rebuild-setup", "s2-agent-work"):
            btn = page.locator(f'[data-testid="card-collapse-toggle-{key}"]')
            btn.click()
            assert btn.get_attribute("aria-expanded") == "false"

        page.click('[data-testid="stage-tab-3"]')
        for key in ("s3-deviation", "s3-reviewer", "s3-print"):
            btn = page.locator(f'[data-testid="card-collapse-toggle-{key}"]')
            btn.click()
            assert btn.get_attribute("aria-expanded") == "false"

        page.click('[data-testid="stage-tab-4"]')
        page.click('[data-testid="s4-mode-pipelines"]')
        btn_s4 = page.locator('[data-testid="card-collapse-toggle-s4-pipelines"]')
        btn_s4.click()
        assert btn_s4.get_attribute("aria-expanded") == "false"

        # Persistence across reload
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function(
            "() => document.getElementById('studioTopProjectName').textContent === 'UX Polish Part'",
            timeout=15000,
        )
        assert page.locator('[data-testid="card-collapse-toggle-s1-radar"]').get_attribute("aria-expanded") == "false"
        assert not page.locator("#cardBody-s1-radar").is_visible()
        # Re-expand cleanly
        page.click('[data-testid="card-collapse-toggle-s1-radar"]')
        assert page.locator('[data-testid="card-collapse-toggle-s1-radar"]').get_attribute("aria-expanded") == "true"


def test_poly_budget_control_custom_input_and_resource_warnings(live_studio_url: str) -> None:
    """Poly Budget selector reveals custom input and updates tone/warnings across Auto -> 1M -> 5M -> Raw."""
    _seed_scanned_project(live_studio_url, "Poly Budget Part", with_cad=False)
    with _open_studio(live_studio_url) as page:
        sel = page.locator('[data-testid="recon-poly-budget-select"]')
        custom_in = page.locator('[data-testid="recon-poly-budget-custom"]')
        impact = page.locator('[data-testid="recon-poly-impact"]')
        sel.wait_for(state="visible", timeout=10000)
        assert not custom_in.is_visible()
        assert "tone-info" in (impact.get_attribute("class") or "")

        sel.select_option("1000000")
        assert "tone-caution" in (impact.get_attribute("class") or "")
        assert "1M" in impact.inner_text()

        sel.select_option("5000000")
        assert "tone-danger" in (impact.get_attribute("class") or "")
        assert "Experimental" in impact.inner_text()

        sel.select_option("custom")
        assert custom_in.is_visible()
        custom_in.fill("8000000")
        custom_in.dispatch_event("change")
        assert "tone-danger" in (impact.get_attribute("class") or "")
        assert "8M" in impact.inner_text()

        page.select_option("#reconDetail", "raw")
        assert "ignores any polygon cap" in impact.inner_text().lower()
        assert ("tone-danger" in (impact.get_attribute("class") or "")) or (
            "tone-caution" in (impact.get_attribute("class") or "")
        )


def test_discard_current_scan_clears_scan_viewport_and_recovery_card(live_studio_url: str) -> None:
    """Confirming Discard Current Scan immediately clears the loaded scan mesh and frustums from scanViewport."""
    sid = _seed_scanned_project(live_studio_url, "Discard Viewport Part", with_cad=False)
    with _open_studio(live_studio_url) as page:
        page.wait_for_function("() => Boolean(window.__orbitscanStudio?.scanViewport)", timeout=15000)
        page.wait_for_function(
            "() => window.__orbitscanStudio.scanViewport.hasMesh()",
            timeout=15000,
        )

        # Simulate a stopped scan with captured frames and a camera frustum
        page.evaluate(
            """(sessionId) => {
              window.__orbitscanStudio.scanViewport.addCameraFrustum({ turntable_deg: 0, arm_deg: 25, radius_mm: 240 });
              window.__orbitscanStudio.syncState({
                session: { id: sessionId, name: "Discard Viewport Part", frames: [{ id: "f1" }] },
                autoScan: { status: "stopped", captured_photos: 1, can_resume: true },
              });
            }""",
            sid,
        )
        assert page.locator('[data-testid="stopped-scan-recovery-card"]').is_visible()

        page.click('[data-testid="stopped-scan-discard-btn"]')
        assert page.locator('[data-testid="stopped-scan-discard-confirm-btn"]').is_visible()
        page.click('[data-testid="stopped-scan-discard-confirm-btn"]')

        page.wait_for_function(
            "() => !window.__orbitscanStudio.scanViewport.hasMesh()",
            timeout=10000,
        )
        assert not page.locator('[data-testid="stopped-scan-recovery-card"]').is_visible()


def test_printer_connect_drawer_and_stage3_dispatch_confirm_flow(
    live_studio_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Save/mask a LAN printer in Rig & Defaults -> Printers and confirm Stage 3 dispatch & bed-clear prompt."""
    import backend.printer_bridge as printer_bridge

    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    monkeypatch.setattr(printer_bridge, "SCANS_DIR", scans_dir)
    sid = _seed_scanned_project(live_studio_url, "Printer Flow Part", with_cad=True)

    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page, cad=True)

        # Open Rig & Defaults -> Printers & .3mf tab
        page.click('[data-testid="open-rig-defaults-btn"]')
        page.click('[data-testid="rig-drawer-tab-printers"]')
        page.locator('[data-testid="printer-conn-name"]').wait_for(state="visible", timeout=5000)

        page.fill('[data-testid="printer-conn-name"]', "Workshop Moonraker")
        page.select_option('[data-testid="printer-conn-protocol"]', "moonraker")
        page.fill('[data-testid="printer-conn-host"]', "192.168.1.50")
        page.fill('[data-testid="printer-conn-api-key"]', "test-secret-api-key-123")
        page.click('[data-testid="printer-conn-save-btn"]')

        # Saved row appears and write-only API key is cleared/masked (never echoed into the input value)
        page.locator('[data-testid="printer-conn-row-workshop-moonraker"], [data-testid^="printer-conn-row-"]').first.wait_for(
            state="visible", timeout=5000
        )
        assert page.locator('[data-testid="printer-conn-api-key"]').input_value() == ""
        assert "Saved — leave blank to keep" in (
            page.locator('[data-testid="printer-conn-api-key"]').get_attribute("placeholder") or ""
        )
        assert "test-secret-api-key-123" not in page.locator('[data-testid="rig-drawer-printer-conn-host"]').inner_text()

        # Close drawer, open Stage 3 Review & Print, verify printer controls & bed-clear confirm row
        page.click("#btnCloseStudioRigDrawer")
        page.click('[data-testid="stage-tab-3"]')
        host = page.locator('[data-testid="s4-printer-dispatch-host"]')
        host.wait_for(state="visible", timeout=5000)
        assert "Workshop Moonraker" in host.inner_text()
        assert page.locator('[data-testid="s4-bed-clear-arm-chk"]').is_visible()
        assert page.locator('[data-testid="s4-send-printer-btn"]').is_visible()

        # Toggle per-run Bed Clear arm checkbox -> persists to session dispatch-status
        page.click('[data-testid="s4-bed-clear-arm-chk"]')
        page.wait_for_function(
            "() => Boolean(document.querySelector('[data-testid=\"s4-bed-clear-arm-chk\"]')?.checked)",
            timeout=5000,
        )
        status = _api(live_studio_url, f"/api/sessions/{sid}/printer/dispatch-status")
        assert status["auto_print_arm"]["armed"] is True

        # Clicking Slice & Print shows inline bed-clear confirmation row before heating
        page.click('[data-testid="s4-print-printer-btn"]')
        confirm_row = page.locator('[data-testid="s4-print-confirm-row"]')
        confirm_row.wait_for(state="visible", timeout=5000)
        assert "Confirm bed is clear before heating" in confirm_row.inner_text()
        assert page.locator('[data-testid="s4-confirm-print-btn"]').is_visible()


def test_ai_flip_request_banner_and_photo_approval_ui_removed(
    live_studio_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Photo approval toggles are removed (keeping new-photo budget), and agent flip requests show a live ack banner."""
    scans_dir = tmp_path / "scans"
    scans_dir.mkdir()
    monkeypatch.setattr(server, "SCANS_DIR", scans_dir)
    sid = _seed_scanned_project(live_studio_url, "Flip Request Part", with_cad=True)

    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page, cad=True)

        # Photo-approval UI controls are removed; Active Vision new-photo budget stays
        for removed_sel in ("#cadIncludeScanPhotos", "#cadScanPhotoCount", "#pfIncludePhotos", "#pfPhotoCount"):
            assert page.locator(removed_sel).count() == 0, f"{removed_sel} should be removed"
        assert page.locator("#avShotBudgetInput").count() == 1

        # Trigger part flip request directly via backend endpoint (works even when rig is unarmed)
        _api(
            live_studio_url,
            f"/api/sessions/{sid}/active-vision/request-flip",
            {
                "reason": "Underside rib pattern is occluded by the platter.",
                "target_orientation": "Rotate 180 degrees upside down",
                "missing_features": ["underside ribs", "recessed boss"],
                "next_action": "closeup_photos",
            },
        )
        banner = page.locator('[data-testid="ai-flip-request-banner"]')
        banner.wait_for(state="visible", timeout=5000)
        txt = banner.inner_text()
        assert "Underside rib pattern is occluded by the platter." in txt
        assert "underside ribs" in txt
        assert "recessed boss" in txt

        # Acknowledge flip -> banner hides and status endpoint reflects flipped
        page.click('[data-testid="ai-flip-ack-btn"]')
        banner.wait_for(state="hidden", timeout=5000)
        st = _api(live_studio_url, f"/api/sessions/{sid}/active-vision/status")
        assert st["part_flip_request"]["status"] == "flipped"


def test_agent_chat_live_mcp_cards_filters_and_running_steer(
    live_studio_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agent Chat renders multiple assistant bubbles, color-coded MCP cards, filter pills, and running steer routing."""
    sid = _seed_scanned_project(live_studio_url, "Live Chat Part", with_cad=True)
    sdir = server.SCANS_DIR / sid
    job_id = "cad_live_chat_test"
    job_dir = sdir / "cad_job" / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    preview_png = sdir / "renders" / "preview_chat.png"
    preview_png.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image

    Image.new("RGB", (64, 48), (20, 120, 160)).save(preview_png, "PNG")
    job_state = {
        "id": job_id,
        "scan_id": sid,
        "part_name": "Live Chat Part",
        "status": "running",
        "stage": "rebuild",
        "process_alive": True,
        "created_at": "2026-12-31T04:00:00+00:00",
        "ai_provider": "claude_code",
        "cad_adapter": "solidcraft",
        "latest_activity": "SolidCraft · sc_run",
        "log": ["[Agent] Inspecting bosses.", "[Agent] Building base flange."],
        "chat_events": [
            {"id": "c_m1", "source": "cad", "type": "assistant", "sender": "CAD Agent", "text": "Inspecting **mounting bosses** first."},
            {
                "id": "c_mcp1",
                "source": "cad",
                "type": "mcp_call",
                "server": "OrbitScan MCP",
                "tool": "fetch_scan_photo",
                "status": "ok",
                "ok": True,
                "duration_ms": 120,
                "args_summary": "photo #4",
                "result_summary": "Returned photo #4",
                "args_detail": {"photo_number": 4},
                "result_detail": {"ok": True},
                "thumbnail_url": f"/api/sessions/{sid}/files/renders/preview_chat.png",
            },
            {
                "id": "c_tool1",
                "source": "cad",
                "type": "tool_call",
                "server": "Tool",
                "tool": "Bash",
                "status": "ok",
                "ok": True,
                "duration_ms": 40,
                "args_summary": "ls work/",
                "result_summary": "Done",
            },
            {"id": "c_m2", "source": "cad", "type": "assistant", "sender": "CAD Agent", "text": "Base flange drafted; cutting M4 holes next."},
        ],
    }
    (job_dir / "job_state.json").write_text(json.dumps(job_state), encoding="utf-8")
    import backend.cad_agent as cad_agent_pkg

    monkeypatch.setitem(cad_agent_pkg._JOBS, job_id, job_state)

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        _wait_for_meshes(page, cad=True)
        page.click('[data-testid="stage-tab-2"]')

        # Stage 2 shows compact 1-line live activity bar + Open Live Chat, keeping legacy reply box & timeline hidden
        bar = page.locator('[data-testid="s2-live-activity-bar"]')
        bar.wait_for(state="visible", timeout=10000)
        assert "SolidCraft · sc_run" in bar.inner_text()
        assert not page.locator("#cadReplyBox").is_visible()
        assert not page.locator("#s2StepTimeline").is_visible()

        # Clicking Open Live Chat opens Agent Chat panel with rich bubbles + MCP cards (Compact default)
        page.click('[data-testid="s2-open-chat-btn"]')
        page.locator("#agentChatPanel.open").wait_for(state="visible", timeout=5000)
        assert page.locator('[data-testid="chat-msg-assistant"]').count() >= 2
        assert page.locator('[data-testid="chat-mcp-card"]').count() == 1
        assert page.locator('[data-testid="chat-tool-card"]').count() == 0
        assert page.locator('[data-testid="chat-mcp-details"]').count() == 0
        assert page.locator('[data-testid="agent-chat-live-footer"]').is_visible()

        # Toggle to Verbose to inspect low-signal tool calls and Args & Result details
        page.click('[data-testid="agent-chat-verbosity-toggle"]')
        assert page.locator('[data-testid="chat-tool-card"]').count() == 1
        card = page.locator('[data-testid="chat-mcp-card"]').first
        card.locator("summary", has_text="Args & Result").click()
        assert "photo_number" in card.inner_text()

        # Source filter tabs: Vision & Rig hides CAD cards; CAD & Mesh shows both; All shows everything
        page.click('[data-testid="agent-chat-filter-vision_rig"]')
        assert page.locator('[data-testid="chat-tool-card"]').count() == 0
        assert page.locator('[data-testid="chat-mcp-card"]').count() == 0

        page.click('[data-testid="agent-chat-filter-cad_mesh"]')
        assert page.locator('[data-testid="chat-tool-card"]').count() == 1
        assert page.locator('[data-testid="chat-mcp-card"]').count() == 1
        page.click('[data-testid="agent-chat-filter-all"]')
        assert page.locator('[data-testid="chat-tool-card"]').count() == 1

        # Running steer composer routes to /reply and stamps honest delivery tag
        assert "Queue Steer" in page.locator('[data-testid="agent-chat-route"]').inner_text()
        page.fill('[data-testid="agent-chat-input"]', "Keep the back boss flat")
        page.click('[data-testid="agent-chat-send"]')
        page.wait_for_function(
            "() => document.body.innerText.includes('Queued for agent (checked between steps)')",
            timeout=5000,
        )
        assert page.locator('[data-testid="chat-msg-user"]').count() == 1
        assert (job_dir / "work" / "user_messages.md").is_file()


def test_workflow_checkpoints_preflight_tooltip_and_approval_banner(live_studio_url: str) -> None:
    """Stage 1 Right Card renders compact 4-pill Checkpoints, adaptive Post-Run Pipelines, outside-dismiss tooltips, and banner CTAs."""
    sid = _seed_scanned_project(live_studio_url, "Checkpoint Gate Part")
    with _open_studio(live_studio_url) as page:
        _wait_for_meshes(page)
        if not page.locator("#s1SetupBody").is_visible():
            page.click('[data-testid="s1-setup-toggle"]')

        # Checkpoints now live inside the right-hand Execution card (#s1AutopilotCard)
        exec_card = page.locator('[data-testid="s1-autopilot-card"]')
        sec = exec_card.locator('[data-testid="s1-checkpoints-section"]')
        assert sec.is_visible()
        cad_chk = sec.locator('[data-testid="s1Chk-cad_approval"]')
        assert cad_chk.is_visible()
        assert not cad_chk.is_checked()

        # Info icon >=28x28 hit area, no duplicate native title, opens tooltip and dismisses on outside click
        info_btn = sec.locator(".os-info-btn").first
        ibox = info_btn.bounding_box()
        assert ibox and ibox["width"] >= 28 and ibox["height"] >= 28, ibox
        assert info_btn.get_attribute("title") is None
        info_btn.click()
        tip = sec.locator('[role="tooltip"]').first
        tip.wait_for(state="visible", timeout=3000)
        assert "finalized CAD output before any extensions run" in tip.inner_text()
        assert "both automatic and manual runs" in tip.inner_text()
        assert not cad_chk.is_checked()
        page.click("#studioTopProjectName")
        tip.wait_for(state="hidden", timeout=3000)

        # Post-Run Pipelines renders quiet 1-line when 0 armed, and adaptive hybrid selector when >=1 armed
        pr_host = exec_card.locator('[data-testid="s1-post-run-pipelines-host"]')
        assert pr_host.is_visible()
        page.route(
            "**/api/pipelines*",
            lambda r: r.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "pipelines": [{ "id": "p_auto_cad", "name": "Print Prep → Bambu", "trigger": { "type": "on_cad_complete" }, "steps": [] }],
                    "runs": [],
                }),
            ),
        )
        page.evaluate(
            """() => {
              document.getElementById("btnRefreshExtensions")?.click();
            }"""
        )
        mode_sel = pr_host.locator('[data-testid="s1-post-run-mode"]')
        mode_sel.wait_for(state="visible", timeout=5000)
        assert "Auto (1 armed)" in mode_sel.inner_text()
        assert "Print Prep → Bambu" in pr_host.locator('[data-testid="s1-post-run-preview"]').inner_text()

        # Check CAD checkpoint and switch Post-Run Pipelines to None (Manual only)
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/settings") and r.status == 200, timeout=5000):
            cad_chk.check()
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/settings") and r.status == 200, timeout=5000):
            mode_sel.select_option("none")

        # Reload verifies persistence and compact checkpoint strip visibility
        page.reload(wait_until="domcontentloaded")
        _wait_for_meshes(page)
        if not page.locator("#s1SetupBody").is_visible():
            page.click('[data-testid="s1-setup-toggle"]')
        assert page.locator('[data-testid="s1Chk-cad_approval"]').is_checked()
        assert page.locator('[data-testid="workflow-checkpoint-banner"]').is_visible()

        # Pause on scan_approval via manual /reconstruct -> 409, reload shows waiting banner with Approve button
        page.evaluate(
            """async (id) => {
                await fetch(`/api/sessions/${id}/settings`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ auto_pipeline: { checkpoints: { scan_approval: true } } }),
                });
                const r = await fetch(`/api/sessions/${id}/reconstruct`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ detail: "fast" }),
                });
                if (r.status !== 409) throw new Error(`Expected 409, got ${r.status}`);
            }""",
            sid,
        )
        page.reload(wait_until="domcontentloaded")
        _wait_for_meshes(page)
        banner = page.locator('[data-testid="workflow-checkpoint-banner"]')
        banner.wait_for(state="visible", timeout=5000)
        assert banner.locator('[data-testid="checkpoint-approve-btn"]').is_visible()
        assert "Scan" in banner.inner_text()

        # Approve via UI click turns gate green and clears the waiting banner back to compact strip
        banner.locator('[data-testid="checkpoint-approve-btn"]').click()
        page.wait_for_function(
            """() => {
                const pill = document.querySelector('[data-testid="checkpoint-pill-scan_approval"]');
                return pill && pill.classList.contains('b-pass');
            }""",
            timeout=5000,
        )
        assert "✓" in page.locator('[data-testid="checkpoint-pill-scan_approval"]').inner_text()

        # Clicking approved pill shows inline reset confirmation instead of silent immediate un-approval
        page.click('[data-testid="checkpoint-pill-scan_approval"]')
        assert page.locator('[data-testid="checkpoint-reset-confirm-scan_approval"]').is_visible()
        page.click('[data-testid="checkpoint-reset-cancel-scan_approval"]')
        assert page.locator('[data-testid="checkpoint-pill-scan_approval"]').is_visible()


def test_stage4_workbench_cost_cnc_pipeline_save_and_agent_chat_gate(live_studio_url: str) -> None:
    """Verifies Stage 4 2-mode UX: CNC material switching (P0-2), artifact_filter/timeout_s save (P0-3),
    Agent Chat paused pipeline gate sync (P0-1), Templates popover, accordion steps, and Store polish."""
    _seed_scanned_project(live_studio_url, "Stage 4 UX Part", with_cad=True)
    saved_pipelines: list[dict[str, Any]] = []
    run_payloads: list[dict[str, Any]] = []

    mock_extensions = [
        {
            "id": "cost-estimator",
            "name": "Cost Estimator",
            "icon": "💰",
            "version": "1.0.0",
            "connected": True,
            "url": "http://127.0.0.1:8535",
            "description": "Estimate FDM, SLA, SLS, and CNC unit cost.",
            "fields": [
                {
                    "name": "process",
                    "label": "Manufacturing Process",
                    "type": "select",
                    "default": "FDM 3D Printing",
                    "options": ["FDM 3D Printing", "3-Axis CNC Milling", "SLA Resin"],
                },
                {
                    "name": "material",
                    "label": "Material",
                    "type": "select",
                    "default": "PETG",
                    "options": ["PETG", "6061-T6 Aluminum (CNC)", "Tough SLA Resin"],
                },
                {"name": "infill_pct", "label": "FDM Infill (%)", "type": "number", "default": 20},
                {"name": "wall_loops", "label": "FDM Wall Loops", "type": "number", "default": 3},
                {"name": "batch_qty", "label": "Batch Quantity", "type": "number", "default": 10},
            ],
        },
        {
            "id": "bambu-studio",
            "name": "Bambu Slicer",
            "icon": "🖨️",
            "version": "1.0.0",
            "connected": True,
            "url": "http://127.0.0.1:8520",
            "description": "Slice and send to printer.",
            "fields": [{"name": "action", "label": "Action", "type": "select", "default": "open_in_slicer", "options": ["open_in_slicer", "upload_and_print"]}],
        },
    ]
    mock_pipeline = {
        "id": "pipe_saved_1",
        "name": "CAD → Quote → Bambu",
        "trigger": {"type": "on_cad_complete"},
        "steps": [
            {
                "step_id": "step_1",
                "extension_id": "cost-estimator",
                "trigger_on": "pipeline_start",
                "include_session_stl": True,
                "artifact_filter": [],
                "timeout_s": 180,
                "fields": {"process": "FDM 3D Printing", "batch_qty": 10},
                "input_mappings": [],
            },
            {
                "step_id": "step_2",
                "extension_id": "bambu-studio",
                "trigger_on": "prev_artifact_ready",
                "artifact_filter": [".3mf", ".stl"],
                "timeout_s": 240,
                "forward_upstream_artifacts": True,
                "promote_upstream_mesh": True,
                "fields": {"action": "open_in_slicer"},
                "input_mappings": [],
            },
        ],
    }
    mock_paused_run = {
        "run_id": "prun_gate_42",
        "pipeline_id": "pipe_saved_1",
        "pipeline_name": "CAD → Quote → Bambu",
        "status": "waiting_input",
        "paused_step_index": 0,
        "step_results": [
            {
                "step_index": 0,
                "extension_id": "cost-estimator",
                "job_id": "job_cost_7",
                "status": "waiting_input",
                "open_questions": ["Batch cost exceeds target margin — approve override?"],
                "outputs": {"dfm_verdict": "WARN", "supports_recommended": True},
            }
        ],
    }

    with _open_studio(live_studio_url, width=1440, height=900) as page:
        _wait_for_meshes(page)

        page.route(
            "**/api/extensions",
            lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"extensions": mock_extensions})),
        )
        page.route(
            "**/api/extensions/*/jobs*",
            lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"jobs": []})),
        )

        def handle_pipelines(route: Any) -> None:
            if route.request.method == "POST":
                body = json.loads(route.request.post_data or "{}")
                saved_pipelines.append(body)
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"pipeline": {**body, "id": body.get("id") or "pipe_saved_1"}}))
            else:
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"pipelines": [mock_pipeline], "runs": [mock_paused_run]}))

        def handle_pipe_run(route: Any) -> None:
            run_payloads.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(status=200, content_type="application/json", body=json.dumps(mock_paused_run))

        page.route("**/api/pipelines", handle_pipelines)
        page.route("**/api/pipelines?*", handle_pipelines)
        page.route("**/api/pipelines/*/run", handle_pipe_run)
        page.route(
            "**/api/extensions/store",
            lambda r: r.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "installed_count": 1,
                    "connected_count": 0,
                    "registry": {"remote_enabled": False, "source": "bundled"},
                    "extensions": [
                        {
                            "id": "print-prep",
                            "name": "Print Prep",
                            "tier": "community",
                            "installed": False,
                            "connected": False,
                            "launch_cmd": "python server.py --port 8565",
                        }
                    ],
                }),
            ),
        )

        page.click('[data-testid="stage-tab-4"]')
        page.click("#btnS5RefreshExt")
        page.locator('#s5ExtChipsRow button[data-ext-id="cost-estimator"]').wait_for(state="visible", timeout=5000)
        page.click('#s5ExtChipsRow button[data-ext-id="cost-estimator"]')
        page.locator('[data-testid="ext-mesh-source"]').wait_for(state="visible", timeout=5000)

        # P0-2: Switching Cost Estimator process to 3-Axis CNC Milling reveals CNC material select and hides FDM infill/walls
        proc_sel = page.locator('#extDynamicFields [data-ext-field="process"]')
        proc_sel.wait_for(state="visible", timeout=5000)
        assert page.locator('#extDynamicFields [data-ext-field="infill_pct"]').is_visible()
        proc_sel.select_option("3-Axis CNC Milling")
        mat_sel = page.locator('#extDynamicFields [data-ext-field="material"]')
        mat_sel.wait_for(state="visible", timeout=5000)
        assert "6061-T6 Aluminum (CNC)" in mat_sel.inner_text()
        assert page.locator('#extDynamicFields [data-ext-field="infill_pct"]').count() == 0
        assert page.locator('#extDynamicFields [data-ext-field="wall_loops"]').count() == 0

        # Auto-triggers pill is visible in Stage 4 bar & clicking opens Pipelines mode
        trig_pill = page.locator('[data-testid="s4-auto-triggers-pill"]')
        assert trig_pill.is_visible()
        assert "1 Auto-Trigger" in trig_pill.inner_text()
        trig_pill.click()
        assert page.locator("#extPipelinesPanel").is_visible()

        # P0-1: Paused pipeline gate synced into Agent Chat with Extension Gate routing & human-formatted step outputs
        assert "DFM Verdict: WARN" in page.locator("#pipeRunStepsList").inner_text()
        assert "Supports Recommended: Yes" in page.locator("#pipeRunStepsList").inner_text()
        assert page.locator('[data-testid="pipe-step-inspect-job"]').is_visible()
        page.click('[data-testid="s5-discuss-chat-btn"]')
        page.locator("#agentChatPanel.open").wait_for(state="visible", timeout=5000)
        assert "Batch cost exceeds target margin" in page.locator('[data-testid="agent-chat-feed"]').inner_text()
        assert "Extension Gate" in page.locator('[data-testid="agent-chat-route"]').inner_text()
        page.click('[data-testid="toggle-agent-chat-btn"]')

        # Templates popover & Accordion steps + P0-3 artifact_filter & timeout_s preservation on Save
        page.click('[data-testid="pipe-templates-btn"]')
        assert page.locator('[data-testid="pipe-templates-popover"]').is_visible()
        page.keyboard.press("Escape")
        assert not page.locator('[data-testid="pipe-templates-popover"]').is_visible()

        # Step 1 expanded, Step 2 collapsed -> click flow node 1 to expand Step 2 and inspect Advanced
        assert not page.locator('[data-testid="pipe-step-card-1"] .pipe-step-body').is_visible()
        page.click('[data-testid="pipe-flow-node-1"]')
        assert page.locator('[data-testid="pipe-step-card-1"] .pipe-step-body').is_visible()
        page.click('[data-testid="pipe-step-advanced-1"] > summary')
        assert page.locator('[data-testid="pipe-step-artifact-filter-1"]').input_value() == ".3mf, .stl"
        assert page.locator('[data-testid="pipe-step-timeout-1"]').input_value() == "240"

        # Save preserves artifact_filter & timeout_s
        page.click('[data-testid="pipe-save-btn"]')
        page.wait_for_timeout(300)
        assert saved_pipelines, "Expected POST /api/pipelines on Save"
        assert saved_pipelines[-1]["steps"][1]["artifact_filter"] == [".3mf", ".stl"]
        assert saved_pipelines[-1]["steps"][1]["timeout_s"] == 240

        # Run Once on saved pipeline sends fields_by_step without re-saving
        saves_before_run = len(saved_pipelines)
        page.click('[data-testid="pipe-run-btn"]')
        page.wait_for_timeout(300)
        assert len(saved_pipelines) == saves_before_run, "Run Once must not overwrite saved pipeline"
        assert run_payloads and "fields_by_step" in run_payloads[-1]

        # Extension Store: Sync disabled when remote unchecked, offline card shows launch_cmd + Copy
        page.click('[data-testid="s4-store-btn"]')
        page.locator("#extStoreModal.show").wait_for(state="visible", timeout=5000)
        page.locator('[data-testid="store-launch-cmd-print-prep"]').wait_for(state="visible", timeout=5000)
        assert page.locator("#btnSyncExtRegistry").is_disabled()
        page.click('#extStoreFilters button[data-store-filter="custom"]')
        page.wait_for_timeout(100)
        assert page.evaluate("() => document.activeElement?.id") == "extStoreCustomUrl"
        page.click("#btnCloseExtStore")







