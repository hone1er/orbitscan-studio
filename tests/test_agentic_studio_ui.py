# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit and real-browser Playwright E2E tests for the unified 5-Stage Agentic Studio UI."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from backend.server import app

ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = ROOT / "frontend" / "index.html"
JS_DIR = ROOT / "frontend" / "assets" / "js"
PIN_MANAGER_JS = JS_DIR / "pin_manager.js"
AGENT_CHAT_JS = JS_DIR / "agent_chat_panel.js"
STUDIO_SHELL_JS = JS_DIR / "studio_shell.js"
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
    for mod in (PIN_MANAGER_JS, AGENT_CHAT_JS, STUDIO_SHELL_JS):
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
// Priority 2: paused Extension pipeline gate in Stage 5
assert.strictEqual(
  resolveChatRoute({{ pipelineRun: {{ id: "r1", status: "waiting_input" }}, activeStage: 5 }}).kind,
  "pipeline_gate"
);
// Priority 3: CAD revision with 3D pins
const rev = resolveChatRoute({{ cadJob: {{ id: "j2", status: "completed", rebuilt_stl_url: "/a.stl" }}, activeStage: 4, pinCount: 2 }});
assert.strictEqual(rev.kind, "cad_revision");
assert.ok(rev.label.includes("2 pins"));
// Priority 4: Mesh Edit AI in Stage 2
assert.strictEqual(
  resolveChatRoute({{ activeStage: 2, hasScanMesh: true, meshEditOpen: true }}).kind,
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
assert.deepStrictEqual([1, 2, 3, 4, 5].map(stageToCanonicalTab), ["scan", "scan", "cad-agent", "cad-agent", "extensions"]);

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
    """Real Chromium desktop walkthrough verifying all 5 stages, pins, chat, budget, recovery & drawers."""
    playwright_sync = pytest.importorskip("playwright.sync_api")
    monkeypatch.delenv("ORBITSCAN_API_TOKEN", raising=False)

    page_errors: list[str] = []
    budget_posts: list[dict] = []
    resume_posts: list[str] = []
    discard_posts: list[str] = []

    with playwright_sync.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.add_init_script("localStorage.setItem('orbitscan_onboarding_done', '1');")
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

        # 1. Persistent Live 3D Stage visible across ALL 5 stages
        for stage in (1, 2, 3, 4, 5):
            page.click(f'[data-testid="stage-tab-{stage}"]')
            box = page.locator('[data-testid="persistent-3d-stage"]').bounding_box()
            assert box is not None and box["width"] > 500 and box["height"] >= 350, f"3D stage missing on stage {stage}"

        # 2. Stage 1: New & Pre-Flight + Flexible AI Shot Budget (- / direct number / +)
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

        # 3. Stage 2: Capture & Mesh + Stopped-Scan Recovery Card (Continue & Discard) + Pinned Stop Rig
        page.click('[data-testid="stage-tab-2"]')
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

        # 4. Stage 3: Full AI Provider (12+) + CAD Adapter (6) + Shot Budget + 3D Pins + Long Agent Chat
        page.click('[data-testid="stage-tab-3"]')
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
        assert page.locator('[data-testid="s3-shot-budget"]').is_visible()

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

        # 5. Stage 4: Review & Print 3-Card Dock
        page.click('[data-testid="stage-tab-4"]')
        assert page.locator('[data-testid="stage-4-panel"]').is_visible()
        assert page.locator('[data-testid="s4-card-deviation"]').is_visible()
        assert page.locator('[data-testid="s4-card-print"]').is_visible()
        assert page.locator('[data-testid="s4-card-reviewer"]').is_visible()
        assert page.locator('[data-testid="s4-open-slicer-btn"]').is_visible()

        # 6. Stage 5: Extensions Workbench + Persistent 3D Stage + Discuss in Agent Chat
        page.click('[data-testid="stage-tab-5"]')
        page.wait_for_timeout(400)
        assert page.locator('[data-testid="persistent-3d-stage"]').is_visible()
        assert page.locator('[data-testid="s5-ext-chips"]').is_visible()
        assert page.locator('[data-testid="s5-discuss-chat-btn"]').is_visible()
        assert page.locator("#extPipelinesPanel").is_visible()
        ext_status_text = (page.locator("#extStatusChip").text_content() or "").strip()
        assert ext_status_text and "Extension Host Unavailable" not in ext_status_text, f"fetchExtensions failed: {ext_status_text}"
        assert page.locator("#extWorkspace").is_visible() or page.locator("#extEmptyState").is_visible()
        # Verify redundant legacy ribbons stay hidden in unified mode while DOM nodes remain intact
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
