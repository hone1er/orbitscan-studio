// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Comprehensive unit tests for Wave 1 — Worker 2 Frontend Modular Components:
 * - Agent Chat Blackboard (source filter tabs, Compact/Verbose toggle, Pinned Action Needed strip,
 *   self-resolving Gate Cards + failure recovery, Target-Locked Composer Pill + override auto-clear,
 *   excluding paused/handoff_ready/waiting_for_agent from cad_revision, Clear View watermark + Show earlier,
 *   honest delivery tags + Retry, composite busy footer)
 * - Studio Shell HUD (unhomed XL amber "Home Arm" + Rig error, WS offline state, PIP offline/busy sync
 *   + auto_scan AI zoom accent, Stop Rig on rig.busy/sweep_active/hardwareLease, drawer focus trap +
 *   isAnyDrawerOpen + mobile Escape, #btnStageMeshEdit)
 * - Printer Connect (all 11 gates shown, failing gates sorted first)
 * - Setup Panel (#btnS1JumpPolyBudget expands #buildCard and focuses #reconPolyBudget)
 * - Zero innerHTML + SPDX header verification across all 4 modules
 */
import { describe, it } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

import {
  createAgentChatPanel,
  filterChatEvents,
  resolveChatRoute,
} from "../../frontend/assets/js/agent_chat_panel.js";
import { createStudioShell } from "../../frontend/assets/js/studio_shell.js";
import { createSetupPanel } from "../../frontend/assets/js/setup_panel.js";
import { createPrinterConnectController } from "../../frontend/assets/js/printer_connect.js";

class FakeEl {
  constructor(tag, doc, id = "") {
    this.tagName = String(tag).toUpperCase();
    this.nodeType = 1;
    this.ownerDocument = doc;
    this.id = id;
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this.listeners = new Map();
    this.className = "";
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = "";
    this.text = "";
    this.tabIndex = 0;
    this.isConnected = true;
    this.scrollTop = 0;
    this.scrollHeight = 400;
    this.clientHeight = 400;
    this.style = { cssText: "", setProperty() {} };
    this.scrolledIntoView = false;
  }
  set innerHTML(_v) {
    throw new Error("innerHTML is strictly forbidden");
  }
  get classList() {
    const el = this;
    const all = () => new Set(el.className.split(/\s+/).filter(Boolean));
    const save = (s) => { el.className = [...s].join(" "); };
    return {
      add: (c) => save(all().add(c)),
      remove: (c) => { const s = all(); s.delete(c); save(s); },
      contains: (c) => all().has(c),
      toggle: (c, on = !all().has(c)) => { const s = all(); if (on) s.add(c); else s.delete(c); save(s); return on; },
    };
  }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this.text = String(v); this.children = []; }
  get firstChild() { return this.children[0] || null; }
  get options() { return this.children.filter((c) => c.tagName === "OPTION"); }
  get selectedOptions() { return this.options.filter((o) => o.value === this.value); }
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === "class") this.className = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  hasAttribute(k) { return k in this.attributes; }
  appendChild(k) {
    const node = typeof k === "string" ? Object.assign(new FakeEl("#text", this.ownerDocument), { text: k }) : k;
    if (node.tagName === "#FRAGMENT") {
      for (const child of node.children.slice()) this.appendChild(child);
      return node;
    }
    if (node.parentElement) node.parentElement.children = node.parentElement.children.filter((c) => c !== node);
    node.parentElement = this;
    this.children.push(node);
    return node;
  }
  append(...kids) { for (const k of kids) this.appendChild(k); }
  removeChild(k) {
    this.children = this.children.filter((c) => c !== k);
    k.parentElement = null;
  }
  remove() {
    if (this.parentElement) this.parentElement.removeChild(this);
  }
  replaceChildren(...kids) {
    for (const c of this.children) c.parentElement = null;
    this.children = [];
    this.append(...kids);
  }
  addEventListener(type, fn) { this.listeners.set(type, [...(this.listeners.get(type) || []), fn]); }
  removeEventListener() {}
  dispatch(type, ev = {}) {
    const event = { target: this, currentTarget: this, preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.propagationStopped = true; }, ...ev };
    for (const fn of this.listeners.get(type) || []) fn(event);
    return event;
  }
  click() { return this.dispatch("click"); }
  focus() {
    if (this.ownerDocument) this.ownerDocument.activeElement = this;
    this.focused = true;
  }
  scrollIntoView() { this.scrolledIntoView = true; }
  scrollTo({ top } = {}) { if (Number.isFinite(top)) this.scrollTop = top; }
  contains(node) {
    if (!node) return false;
    if (node === this) return true;
    return this.children.some((c) => c.contains?.(node));
  }
  all() { return this.children.flatMap((c) => [c, ...(typeof c.all === "function" ? c.all() : [])]); }
  findTestId(tid) { return this.all().find((e) => e.getAttribute("data-testid") === tid) || null; }
  findAllTestId(tid) { return this.all().filter((e) => e.getAttribute("data-testid") === tid); }
  querySelectorAll(sel) {
    if (sel === "button[data-zoom]") return this.all().filter((c) => c.tagName === "BUTTON" && "zoom" in c.dataset);
    if (sel.includes("button")) {
      return this.all().filter((c) => ["BUTTON", "INPUT", "SELECT", "TEXTAREA", "A", "SUMMARY"].includes(c.tagName));
    }
    return [];
  }
  querySelector(sel) {
    if (sel.includes("card-collapse-toggle-s1-build")) {
      return this.all().find((c) => c.getAttribute("data-testid") === "card-collapse-toggle-s1-build") || null;
    }
    return this.querySelectorAll(sel)[0] || null;
  }
}

function makeFakeChatDoc() {
  const doc = new FakeEl("document", null);
  doc.activeElement = null;
  doc.body = new FakeEl("body", doc);
  doc.appendChild(doc.body);
  doc.createElement = (tag) => new FakeEl(tag, doc);
  doc.createTextNode = (txt) => Object.assign(new FakeEl("#text", doc), { text: String(txt) });
  doc.createDocumentFragment = () => new FakeEl("#FRAGMENT", doc);
  doc.getElementById = (id) => doc.all().find((e) => e.id === id) || null;
  const panel = Object.assign(doc.createElement("aside"), { id: "agentChatPanel" });
  const btn = Object.assign(doc.createElement("button"), { id: "btnAgentChatToggle" });
  const dot = Object.assign(doc.createElement("span"), { id: "agentChatLiveDot" });
  const unread = Object.assign(doc.createElement("span"), { id: "agentChatUnreadBadge" });
  doc.body.append(panel, btn, dot, unread);
  return { doc, panel, btn, dot, unread };
}

describe("Agent Chat Blackboard UI", () => {
  it("filters by source tabs (All / Vision & Rig / CAD & Mesh / Extensions) while preserving legacy modes", () => {
    const evs = [
      { id: "e1", seq: 1, source: "prescan", type: "assistant", text: "Probing zoom" },
      { id: "e2", seq: 2, source: "active_vision", type: "mcp_call", tool: "capture_active_closeup" },
      { id: "e3", seq: 3, source: "recon", type: "milestone", label: "Mesh Built" },
      { id: "e4", seq: 4, source: "cad", type: "assistant", text: "Building STEP" },
      { id: "e5", seq: 5, source: "mesh_edit", type: "assistant", text: "Flattened base" },
      { id: "e6", seq: 6, source: "review", type: "assistant", text: "Reviewer passed" },
      { id: "e7", seq: 7, source: "extension", type: "assistant", text: "DFM ok" },
      { id: "e8", seq: 8, source: "pipeline", type: "gate", gate: { gate_id: "g1", status: "pending", title: "Approve" } },
      { id: "e9", seq: 9, source: "checkpoint", type: "milestone", label: "Gate reached" },
      { id: "e10", seq: 10, source: "user", type: "user", text: "Keep 4mm bore" },
    ];
    assert.deepEqual(filterChatEvents(evs, "all").map((e) => e.id), evs.map((e) => e.id));
    assert.deepEqual(filterChatEvents(evs, "vision_rig").map((e) => e.id), ["e1", "e2", "e3", "e10"]);
    assert.deepEqual(filterChatEvents(evs, "cad_mesh").map((e) => e.id), ["e4", "e5", "e6", "e10"]);
    assert.deepEqual(filterChatEvents(evs, "extensions").map((e) => e.id), ["e7", "e8", "e9", "e10"]);

    const { doc, panel, btn, dot, unread } = makeFakeChatDoc();
    const chat = createAgentChatPanel({ doc, panelEl: panel, toggleBtnEl: btn, liveDotEl: dot, unreadBadgeEl: unread });
    chat.setOpen(true);
    chat.syncFromProjectChat({ events: evs, latest_seq: 10 });

    assert.ok(panel.findTestId("agent-chat-filter-all"));
    assert.ok(panel.findTestId("agent-chat-filter-vision_rig"));
    assert.ok(panel.findTestId("agent-chat-filter-cad_mesh"));
    assert.ok(panel.findTestId("agent-chat-filter-extensions"));

    panel.findTestId("agent-chat-filter-cad_mesh").click();
    const texts = panel.findTestId("agent-chat-feed").textContent;
    assert.match(texts, /Building STEP/);
    assert.match(texts, /Flattened base/);
    assert.doesNotMatch(texts, /Probing zoom/);
    assert.doesNotMatch(texts, /DFM ok/);
  });

  it("toggles Compact / Verbose hiding low-signal tool_call details while preserving MCP thumbnails, assistant messages, and Gate Cards", () => {
    const { doc, panel, btn, dot, unread } = makeFakeChatDoc();
    const chat = createAgentChatPanel({ doc, panelEl: panel, toggleBtnEl: btn, liveDotEl: dot, unreadBadgeEl: unread });
    chat.setOpen(true);
    chat.syncFromProjectChat({
      latest_seq: 4,
      events: [
        { id: "a1", seq: 1, source: "cad", type: "assistant", text: "Starting rebuild" },
        { id: "t1", seq: 2, source: "cad", type: "tool_call", tool: "Bash", status: "ok", ok: true, args_summary: "ls -la", args_detail: { cmd: "ls" } },
        { id: "m1", seq: 3, source: "prescan", type: "mcp_call", server: "OrbitScan MCP", tool: "probe_prescan_view", status: "ok", ok: true, thumbnail_url: "/api/sessions/s1/files/p1.jpg", args_detail: { zoom: 1.5 } },
        { id: "g1", seq: 4, source: "checkpoint", type: "gate", gate: { gate_id: "gate_1", status: "pending", title: "Confirm Scale", actions: [{ id: "approve", label: "Approve", cls: "emerald" }] } },
      ],
    });

    const toggle = panel.findTestId("agent-chat-verbosity-toggle");
    assert.ok(toggle);
    assert.equal(toggle.textContent, "Compact");
    // Compact mode: hides low-signal tool_call and MCP Args & Result details, preserves MCP card/thumb, assistant, and Gate Card
    assert.equal(panel.findAllTestId("chat-tool-card").length, 0);
    assert.equal(panel.findAllTestId("chat-mcp-details").length, 0);
    assert.equal(panel.findAllTestId("chat-mcp-card").length, 1);
    assert.equal(panel.findAllTestId("chat-msg-assistant").length, 1);
    assert.equal(panel.findAllTestId("chat-gate-card").length, 1);

    // Switch to Verbose
    toggle.click();
    assert.equal(toggle.textContent, "Verbose");
    assert.equal(panel.findAllTestId("chat-tool-card").length, 1);
    assert.equal(panel.findAllTestId("chat-mcp-details").length, 2);
  });

  it("renders Pinned Action Needed strip with Inspect + handles self-resolving Gate Card lifecycle (pending -> resolving -> resolved and failure re-enable)", async () => {
    const { doc, panel, btn, dot, unread } = makeFakeChatDoc();
    const quickActions = [];
    let resolveGatePromise = null;
    let shouldFail = true;

    const chat = createAgentChatPanel({
      doc,
      panelEl: panel,
      toggleBtnEl: btn,
      liveDotEl: dot,
      unreadBadgeEl: unread,
      onQuickAction: (act) => quickActions.push(act),
      onActGate: ({ gateId, actionId }) => new Promise((resolve) => {
        resolveGatePromise = () => {
          if (shouldFail) {
            resolve({ ok: false, error: "Printer busy — try again" });
          } else {
            resolve({
              ok: true,
              event: {
                id: "ev_gate_1",
                seq: 11,
                source: "checkpoint",
                type: "gate",
                gate: {
                  gate_id: gateId,
                  gate_kind: "checkpoint",
                  status: "resolved",
                  blocking: true,
                  title: "Approve CAD Checkpoint",
                  resolved_action: actionId,
                  resolved_label: "Approved & Continued",
                  resolved_at: 1700000000,
                },
              },
            });
          }
        };
      }),
    });
    chat.setOpen(true);

    const pendingGate = {
      gate_id: "gate_cp_1",
      gate_kind: "checkpoint",
      status: "pending",
      blocking: true,
      title: "Approve CAD Checkpoint",
      detail: "Inspect deviation heatmap before exporting.",
      inspect_target: { stage: 3, layer: "heatmap" },
      actions: [
        { id: "approve", label: "Approve", cls: "emerald" },
        { id: "reject", label: "Reject", cls: "danger" },
      ],
    };

    chat.syncFromProjectChat({
      latest_seq: 10,
      events: [{ id: "ev_gate_1", seq: 10, source: "checkpoint", type: "gate", gate: pendingGate }],
      pending_gates: [pendingGate],
    });

    // Pinned strip visible even when filtered to Vision & Rig
    panel.findTestId("agent-chat-filter-vision_rig").click();
    const pinned = panel.findTestId("agent-chat-pinned-gates");
    assert.equal(pinned.hidden, false);
    assert.match(pinned.textContent, /Action Needed \(1\)/);

    // Inspect button dispatches inspect_gate with inspect_target
    pinned.findTestId("pinned-gate-inspect").click();
    assert.equal(quickActions.length, 1);
    assert.equal(quickActions[0].id, "inspect_gate");
    assert.deepEqual(quickActions[0].inspect_target, { stage: 3, layer: "heatmap" });

    // Switch back to All so feed gate card is visible too
    panel.findTestId("agent-chat-filter-all").click();
    const approveBtn = panel.findTestId("chat-gate-action-approve");
    const rejectBtn = panel.findTestId("chat-gate-action-reject");
    assert.equal(approveBtn.disabled, false);

    // Click Approve -> immediately enters Resolving… state & disables buttons
    approveBtn.click();
    const resolvingApprove = panel.findTestId("chat-gate-action-approve");
    const resolvingReject = panel.findTestId("chat-gate-action-reject");
    assert.equal(resolvingApprove.disabled, true);
    assert.equal(resolvingReject.disabled, true);
    assert.equal(resolvingApprove.textContent, "Resolving…");

    // Fail first attempt -> re-enables buttons and displays inline error
    resolveGatePromise();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(panel.findTestId("chat-gate-action-approve").disabled, false);
    assert.equal(panel.findTestId("chat-gate-action-approve").textContent, "Approve");
    assert.match(panel.findTestId("chat-gate-error").textContent, /Printer busy/);

    // Retry and succeed -> replaces action buttons with immutable resolved chip & hides pinned strip
    shouldFail = false;
    panel.findTestId("chat-gate-action-approve").click();
    resolveGatePromise();
    await Promise.resolve();
    await Promise.resolve();

    assert.equal(panel.findTestId("agent-chat-pinned-gates").hidden, true);
    assert.equal(panel.findTestId("chat-gate-action-approve"), null);
    const chip = panel.findTestId("chat-gate-resolved-chip");
    assert.ok(chip);
    assert.match(chip.textContent, /^✓ Approved & Continued · \d{2}:\d{2}$/);
  });

  it("supports explicit Target Pill override, clears override when run ends, and excludes paused/handoff_ready/waiting_for_agent from cad_revision", async () => {
    // resolveChatRoute exclusions
    for (const status of ["paused", "handoff_ready", "waiting_for_agent"]) {
      const r = resolveChatRoute({
        cadJob: { id: "j1", status, rebuilt_stl_url: "/a.stl" },
        activeStage: 2,
        pinCount: 2,
      });
      assert.notEqual(r.kind, "cad_revision", `Status ${status} must not route to cad_revision`);
    }
    assert.notEqual(
      resolveChatRoute({ cadJob: { id: "j2", status: "completed", waiting_for_agent: true, rebuilt_stl_url: "/a.stl" }, activeStage: 2, pinCount: 1 }).kind,
      "cad_revision",
    );

    const { doc, panel, btn, dot, unread } = makeFakeChatDoc();
    const sent = [];
    const targetChanges = [];
    const chat = createAgentChatPanel({
      doc,
      panelEl: panel,
      toggleBtnEl: btn,
      liveDotEl: dot,
      unreadBadgeEl: unread,
      onSendMessage: (payload) => { sent.push(payload); },
      onTargetChange: (t) => targetChanges.push(t),
    });
    chat.setOpen(true);

    const cadTarget = { kind: "cad_live_steer", id: "job_1", label: "CAD · Live Steer", tone: "live", placeholder: "Steer CAD…", accepts_text: true };
    const psTarget = { kind: "prescan_live_steer", id: "ps_1", label: "Pre-Scan · Live Steer", tone: "live", placeholder: "Steer Pre-Scan…", accepts_text: true };
    chat.setActivityState({
      active_targets: [cadTarget, psTarget],
      active_busy_sources: [
        { source: "cad", label: "CAD Agent", detail: "Running sc_run" },
        { source: "prescan", label: "Pre-Scan", detail: "Probing 1.5×" },
      ],
    });

    // Composite busy footer shows both sources
    assert.equal(panel.findTestId("agent-chat-live-footer").hidden, false);
    assert.match(panel.findTestId("agent-chat-live-footer").textContent, /CAD Agent: Running sc_run · Pre-Scan: Probing 1\.5×/);
    assert.equal(dot.hidden, false);

    // Default target is first active_target
    const routePill = panel.findTestId("agent-chat-route");
    assert.equal(routePill.textContent, "CAD · Live Steer");

    // Click pill -> open popover and pick Pre-Scan explicitly
    routePill.click();
    const pop = panel.findTestId("agent-chat-target-popover");
    assert.equal(pop.hidden, false);
    pop.findTestId("agent-chat-target-option-prescan_live_steer").click();
    assert.equal(routePill.textContent, "Pre-Scan · Live Steer");
    assert.equal(targetChanges.at(-1).kind, "prescan_live_steer");

    // Send message -> passes overridden target
    panel.findTestId("agent-chat-input").value = "Zoom closer";
    panel.findTestId("agent-chat-send").click();
    await Promise.resolve();
    assert.equal(sent.length, 1);
    assert.deepEqual(sent[0].target, { kind: "prescan_live_steer", id: "ps_1", label: "Pre-Scan · Live Steer" });

    // Pre-scan run ends -> manual override auto-clears back to CAD
    chat.setActivityState({ active_targets: [cadTarget], active_busy_sources: [] });
    assert.equal(routePill.textContent, "CAD · Live Steer");
    assert.equal(panel.findTestId("agent-chat-live-footer").hidden, true);
  });

  it("enforces Clear View watermark per session + Show earlier (N) and prevents WS backfill re-flood", () => {
    const { doc, panel, btn, dot, unread } = makeFakeChatDoc();
    const chat = createAgentChatPanel({ doc, panelEl: panel, toggleBtnEl: btn, liveDotEl: dot, unreadBadgeEl: unread });
    chat.setOpen(true);
    chat.setSession("sess_A");
    chat.syncFromProjectChat({
      latest_seq: 3,
      events: [
        { id: "s1", seq: 1, source: "cad", type: "assistant", text: "First message" },
        { id: "s2", seq: 2, source: "cad", type: "assistant", text: "Second message" },
        { id: "s3", seq: 3, source: "cad", type: "assistant", text: "Third message" },
      ],
    });
    assert.equal(panel.findAllTestId("chat-msg-assistant").length, 3);

    // Click Clear -> hides seq <= 3 and shows "+ Show earlier (3)"
    panel.findTestId("agent-chat-clear-btn").click();
    assert.equal(panel.findAllTestId("chat-msg-assistant").length, 0);
    assert.equal(panel.findTestId("agent-chat-show-earlier").textContent, "+ Show earlier (3)");

    // Incoming WS backfill with old seq 2 does NOT re-flood; new seq 4 appears cleanly
    chat.upsertProjectEvent({ id: "s2", seq: 2, source: "cad", type: "assistant", text: "Second message" });
    chat.upsertProjectEvent({ id: "s4", seq: 4, source: "cad", type: "assistant", text: "Fourth live message" });
    assert.equal(panel.findAllTestId("chat-msg-assistant").length, 1);
    assert.match(panel.findTestId("chat-msg-assistant").textContent, /Fourth live message/);
    assert.equal(panel.findTestId("agent-chat-show-earlier").textContent, "+ Show earlier (3)");

    // Switching sessions preserves sess_A watermark in memory
    chat.setSession("sess_B");
    assert.equal(panel.findTestId("agent-chat-show-earlier"), null);
    chat.setSession("sess_A");
    chat.syncFromProjectChat({
      latest_seq: 4,
      events: [
        { id: "s1", seq: 1, source: "cad", type: "assistant", text: "First message" },
        { id: "s2", seq: 2, source: "cad", type: "assistant", text: "Second message" },
        { id: "s3", seq: 3, source: "cad", type: "assistant", text: "Third message" },
        { id: "s4", seq: 4, source: "cad", type: "assistant", text: "Fourth live message" },
      ],
    });
    assert.equal(panel.findAllTestId("chat-msg-assistant").length, 1);
    assert.equal(panel.findTestId("agent-chat-show-earlier").textContent, "+ Show earlier (3)");

    // Click "+ Show earlier (3)" restores all 4
    panel.findTestId("agent-chat-show-earlier").click();
    assert.equal(panel.findAllTestId("chat-msg-assistant").length, 4);
    assert.equal(panel.findTestId("agent-chat-show-earlier"), null);
  });

  it("never stamps Delivered/Queued before HTTP 2xx and supports Failed -> Retry button", async () => {
    const { doc, panel, btn, dot, unread } = makeFakeChatDoc();
    let attempt = 0;
    let resolveSend = null;
    const chat = createAgentChatPanel({
      doc,
      panelEl: panel,
      toggleBtnEl: btn,
      liveDotEl: dot,
      unreadBadgeEl: unread,
      onSendMessage: ({ updateMessage }) => new Promise((resolve) => {
        attempt += 1;
        resolveSend = () => {
          if (attempt === 1) {
            updateMessage({ delivery_state: "failed", delivery_tag: "HTTP 503" });
            resolve({ ok: false, error: "HTTP 503" });
          } else {
            updateMessage({ delivery_state: "delivered", delivery_tag: "Delivered" });
            resolve({ ok: true });
          }
        };
      }),
    });
    chat.setOpen(true);

    panel.findTestId("agent-chat-input").value = "Make flange 3mm thicker";
    panel.findTestId("agent-chat-send").click();

    // While in flight: NOT Delivered and NOT Queued
    const inflightTag = panel.findTestId("chat-delivery-tag").textContent;
    assert.doesNotMatch(inflightTag, /\b(Delivered|Queued)\b/);

    // Fail first attempt -> clickable Retry button appears
    resolveSend();
    await Promise.resolve();
    await Promise.resolve();
    const retryBtn = panel.findTestId("chat-retry-send-btn");
    assert.ok(retryBtn);
    assert.equal(retryBtn.textContent, "✕ Failed — Retry");

    // Click Retry -> succeeds and shows Delivered
    retryBtn.click();
    assert.equal(attempt, 2);
    resolveSend();
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(panel.findTestId("chat-retry-send-btn"), null);
    assert.equal(panel.findTestId("chat-delivery-tag").textContent, "Delivered");
  });
});

describe("Studio Shell HUD, Drawers, PIP & Mesh Edit", () => {
  function makeShellFixture({ innerWidth = 1440 } = {}) {
    const byId = new Map();
    const docListeners = new Map();
    const doc = {
      body: null,
      activeElement: null,
      createElement: (tag) => new FakeEl(tag, doc),
      createDocumentFragment: () => new FakeEl("#FRAGMENT", doc),
      getElementById: (id) => byId.get(id) || null,
      querySelectorAll: () => [],
      querySelector: () => null,
      addEventListener: (type, fn) => docListeners.set(type, [...(docListeners.get(type) || []), fn]),
      dispatchKey: (ev) => {
        const e = { preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...ev };
        for (const fn of docListeners.get("keydown") || []) fn(e);
        return e;
      },
    };
    doc.body = new FakeEl("body", doc);
    const ids = [
      ["btnTopRigChip", "button"],
      ["studioTopRigDot", "span"],
      ["studioTopRigLabel", "span"],
      ["studioTopPhoneDot", "span"],
      ["studioTopPhoneLabel", "span"],
      ["studioTopWsOfflineBadge", "span"],
      ["btnTopStopRig", "button"],
      ["rigHomeRequiredBanner", "div"],
      ["esp32Drawer", "details"],
      ["studioDrawerScrim", "div"],
      ["studioProjectsDrawer", "aside"],
      ["studioProjSearch", "input"],
      ["btnCloseStudioProjects", "button"],
      ["btnStudioProjects", "button"],
      ["studioRigDrawer", "aside"],
      ["studioRigDrawerTabs", "div"],
      ["studioRigDrawerBody", "div"],
      ["btnOpenRigDefaultsDrawer", "button"],
      ["btnStageMeshEdit", "button"],
      ["studioPhonePipDot", "span"],
      ["studioPhonePipMeta", "span"],
      ["studioPhonePipZoomBadge", "span"],
      ["btnPipTorch", "button"],
      ["btnRemoteTorch", "button"],
      ["pipZoomGroup", "div"],
      ["btnPipFocusPlatter", "button"],
      ["btnRemoteFocusPlatter", "button"],
      ["btnPipFocusAuto", "button"],
      ["btnRemoteFocusAuto", "button"],
      ["btnPipCapture", "button"],
      ["studioPhonePipLockBadge", "span"],
    ];
    for (const [id, tag] of ids) byId.set(id, new FakeEl(tag, doc, id));
    byId.get("studioProjectsDrawer").append(byId.get("studioProjSearch"), byId.get("btnCloseStudioProjects"));
    byId.get("studioRigDrawer").append(byId.get("studioRigDrawerTabs"), byId.get("studioRigDrawerBody"));

    let chatOpen = true;
    const agentChat = {
      isOpen: () => chatOpen,
      setOpen: (v) => { chatOpen = Boolean(v); },
      syncRouteUi: () => {},
    };
    const win = {
      innerWidth,
      innerHeight: 900,
      addEventListener: () => {},
      localStorage: { getItem: () => null, setItem: () => {} },
    };
    let meshEditToggled = 0;
    const shell = createStudioShell({
      doc,
      win,
      agentChat,
      callbacks: {
        hasScanMesh: () => Boolean(meshPresent),
        toggleMeshEdit: () => { meshEditToggled += 1; },
      },
    });
    let meshPresent = false;
    shell.init();
    return {
      doc,
      win,
      byId,
      shell,
      agentChat,
      setMeshPresent: (v) => { meshPresent = v; },
      getMeshEditToggled: () => meshEditToggled,
    };
  }

  it("shows amber Home Arm on unhomed XL stepper, bad Rig error on failure, and scrolls rigHomeRequiredBanner on click", () => {
    const { byId, shell } = makeShellFixture();

    shell.updateState({
      wsConnected: true,
      rig: { connected: true, elev_mode: "stepper", arm_homed: false },
    });
    assert.equal(byId.get("studioTopRigDot").className, "studio-dot warn");
    assert.equal(byId.get("studioTopRigLabel").textContent, "Home Arm");

    byId.get("btnTopRigChip").click();
    assert.equal(shell.isAnyDrawerOpen(), true);
    assert.equal(byId.get("rigHomeRequiredBanner").scrolledIntoView, true);

    shell.updateState({
      rig: { connected: true, elev_mode: "stepper", arm_homed: true, last_error: "Overcurrent" },
    });
    assert.equal(byId.get("studioTopRigDot").className, "studio-dot bad");
    assert.equal(byId.get("studioTopRigLabel").textContent, "Rig error");

    shell.updateState({
      rig: { connected: true, elev_mode: "stepper", arm_homed: true, stop_failed: true },
    });
    assert.equal(byId.get("studioTopRigDot").className, "studio-dot bad");
    assert.equal(byId.get("studioTopRigLabel").textContent, "Rig error");
  });

  it("shows WS offline badge and dims rig/phone dots to off when wsConnected === false", () => {
    const { byId, shell } = makeShellFixture();
    shell.updateState({
      wsConnected: false,
      rig: { connected: true, elev_mode: "servo" },
      devices: [{ role: "single", battery_pct: 90 }],
    });
    assert.equal(byId.get("studioTopWsOfflineBadge").hidden, false);
    assert.equal(byId.get("studioTopWsOfflineBadge").textContent, "Studio offline — reconnecting…");
    assert.equal(byId.get("studioTopRigDot").className, "studio-dot off");
    assert.equal(byId.get("studioTopPhoneDot").className, "studio-dot off");

    shell.updateState({ wsConnected: true });
    assert.equal(byId.get("studioTopWsOfflineBadge").hidden, true);
    assert.equal(byId.get("studioTopRigDot").className, "studio-dot ok");
    assert.equal(byId.get("studioTopPhoneDot").className, "studio-dot ok");
  });

  it("shows Stop Rig on rig.busy, rig.sweep_active, and hardwareLease", () => {
    const { byId, shell } = makeShellFixture();
    shell.updateState({ rig: { connected: true, busy: false, sweep_active: false }, hardwareLease: null });
    assert.equal(byId.get("btnTopStopRig").hidden, true);

    shell.updateState({ rig: { connected: true, busy: true } });
    assert.equal(byId.get("btnTopStopRig").hidden, false);

    shell.updateState({ rig: { connected: true, busy: false, sweep_active: true } });
    assert.equal(byId.get("btnTopStopRig").hidden, false);

    shell.updateState({
      rig: { connected: true, busy: false, sweep_active: false },
      hardwareLease: { holder: "prescan", session_id: "s1", label: "Pre-Scan Agent", acquired_at: 1, preempted: false },
    });
    assert.equal(byId.get("btnTopStopRig").hidden, false);
  });

  it("syncs PIP offline disable, focus busy mirroring, no false 1x active, and auto_scan AI zoom badge", () => {
    const { byId, shell } = makeShellFixture();

    // Offline phone: all PIP controls disabled and no 1x highlighted
    shell.updateState({ devices: [], remoteZoomFactor: null });
    assert.equal(byId.get("btnPipTorch").disabled, true);
    assert.equal(byId.get("btnPipFocusPlatter").disabled, true);
    assert.equal(byId.get("btnPipFocusAuto").disabled, true);
    assert.equal(byId.get("btnPipCapture").disabled, true);
    const zoomBtns = byId.get("pipZoomGroup").querySelectorAll("button[data-zoom]");
    assert.ok(zoomBtns.length >= 2);
    assert.ok(zoomBtns.every((b) => b.disabled === true));
    assert.ok(zoomBtns.every((b) => b.getAttribute("aria-pressed") === "false"));

    // Connected phone + focusing busy + remote hidden mirroring + auto_scan AI badge
    byId.get("btnRemoteTorch").hidden = true;
    byId.get("btnRemoteFocusPlatter").disabled = true;
    byId.get("btnRemoteFocusPlatter").textContent = "🎯 Focusing…";
    byId.get("btnRemoteFocusAuto").hidden = true;

    shell.updateState({
      devices: [{ role: "single", transport: "usb", zoom_factor: 1.5, zoom_stops: [0.5, 1, 1.5, 2] }],
      remoteZoomFactor: 1.5,
      remoteZoomSource: "auto_scan",
      session: { id: "s1", auto_pipeline: { prescan_optics_plan: { zoom: 1.5 } } },
    });
    assert.equal(byId.get("btnPipTorch").hidden, true);
    assert.equal(byId.get("btnPipFocusPlatter").disabled, true);
    assert.equal(byId.get("btnPipFocusPlatter").textContent, "🎯 Focusing…");
    assert.equal(byId.get("btnPipFocusAuto").hidden, true);
    assert.equal(byId.get("btnPipCapture").disabled, false);
    assert.equal(byId.get("studioPhonePipZoomBadge").textContent, "AI 1.5×");
    assert.equal(byId.get("studioPhonePipZoomBadge").dataset.source, "ai");
  });

  it("traps focus inside drawers, exposes isAnyDrawerOpen, restores opener focus, closes chat on mobile Escape, and syncs #btnStageMeshEdit", () => {
    const { doc, byId, shell, agentChat, setMeshPresent, getMeshEditToggled } = makeShellFixture({ innerWidth: 960 });

    // #btnStageMeshEdit disabled without mesh, enabled + toggles with mesh
    const meshBtn = byId.get("btnStageMeshEdit");
    assert.equal(meshBtn.disabled, true);
    setMeshPresent(true);
    shell.updateState({ meshEditOpen: true });
    assert.equal(meshBtn.disabled, false);
    assert.equal(meshBtn.getAttribute("aria-pressed"), "true");
    assert.equal(meshBtn.classList.contains("active"), true);
    meshBtn.click();
    assert.equal(getMeshEditToggled(), 1);

    // Drawer focus trap + opener restore
    assert.equal(shell.isAnyDrawerOpen(), false);
    byId.get("btnStudioProjects").focus();
    shell.setProjectsDrawerOpen(true);
    assert.equal(shell.isAnyDrawerOpen(), true);
    assert.equal(byId.get("studioProjectsDrawer").getAttribute("aria-modal"), "true");
    assert.equal(doc.activeElement, byId.get("studioProjSearch"));

    // Tab at last focusable wraps to first
    byId.get("btnCloseStudioProjects").focus();
    const tabEv = doc.dispatchKey({ key: "Tab", shiftKey: false });
    assert.equal(tabEv.defaultPrevented, true);
    assert.equal(doc.activeElement, byId.get("studioProjSearch"));

    // Escape closes drawer and restores opener focus
    doc.dispatchKey({ key: "Escape" });
    assert.equal(shell.isAnyDrawerOpen(), false);
    assert.equal(doc.activeElement, byId.get("btnStudioProjects"));

    // Next Escape on <=1120px closes open Agent Chat
    assert.equal(agentChat.isOpen(), true);
    doc.dispatchKey({ key: "Escape" });
    assert.equal(agentChat.isOpen(), false);
  });
});

describe("Printer Connect all-11 gates sorting & Setup Panel poly budget jump", () => {
  it("renders all 11 printer gates with failing gates sorted first (never sliced to 7)", async () => {
    const doc = new FakeEl("document", null);
    doc.createElement = (tag) => new FakeEl(tag, doc);
    doc.createTextNode = (txt) => Object.assign(new FakeEl("#text", doc), { text: String(txt) });
    const prevDoc = globalThis.document;
    globalThis.document = doc;
    try {
      const stage3HostEl = doc.createElement("div");
      const allGates = {
        cad_completed: true,
        qa_preflight_passed: true,
        independent_review_passed: true,
        bundle_verified: true,
        fits_build_plate: true,
        scale_confirmed: true,
        model_file_ready: true,
        bed_clear_armed: false,
        overhang_safe: false,
        sliced_ready: true,
        printer_idle_verified: false,
      };
      const ctrl = createPrinterConnectController({
        stage3HostEl,
        getCurrentSessionId: () => "s1",
        apiFetch: async () => ({
          ok: true,
          json: async () => ({
            connection: { id: "p1", name: "H2D", protocol: "bambu_lan", synced_filaments: [] },
            auto_print_arm: { armed: false },
            gates: allGates,
          }),
        }),
      });
      await ctrl.refreshDispatchStatus();

      const gateList = stage3HostEl.findTestId("s4-gate-list");
      assert.ok(gateList);
      assert.equal(gateList.children.length, 11, "All 11 gates must be rendered");
      const keys = gateList.children.map((c) => c.getAttribute("data-testid").replace("s4-gate-", ""));
      assert.deepEqual(keys.slice(0, 3), ["bed_clear_armed", "overhang_safe", "printer_idle_verified"]);
      assert.ok(keys.includes("sliced_ready"));
    } finally {
      globalThis.document = prevDoc;
    }
  });

  it("expands #buildCard and focuses #reconPolyBudget when #btnS1JumpPolyBudget is clicked", () => {
    const byId = new Map();
    const doc = {
      activeElement: null,
      getElementById: (id) => byId.get(id) || null,
      querySelectorAll: () => [],
      querySelector: () => null,
    };
    const jumpBtn = new FakeEl("button", doc, "btnS1JumpPolyBudget");
    const buildCard = new FakeEl("div", doc, "buildCard");
    buildCard.classList.add("is-collapsed");
    const body = new FakeEl("div", doc, "cardBody-s1-build");
    body.hidden = true;
    const polyRow = new FakeEl("div", doc, "reconPolyBudgetRow");
    const polySelect = new FakeEl("select", doc, "reconPolyBudget");
    for (const el of [jumpBtn, buildCard, body, polyRow, polySelect]) byId.set(el.id, el);

    const expandedKeys = [];
    const panel = createSetupPanel({
      doc,
      callbacks: { expandCard: (k) => { expandedKeys.push(k); buildCard.classList.remove("is-collapsed"); body.hidden = false; } },
    });
    panel.bind();
    jumpBtn.click();

    assert.deepEqual(expandedKeys, ["s1-build"]);
    assert.equal(buildCard.classList.contains("is-collapsed"), false);
    assert.equal(body.hidden, false);
    assert.equal(polyRow.scrolledIntoView, true);
    assert.equal(polySelect.focused, true);
  });

  it("unwraps wrapped ProjectChatEvent gates in setActivityState, supports setTarget(), clears preempted leases, and prevents passive mesh_edit from hijacking stage routing", () => {
    const { doc, panel, btn, dot, unread } = makeFakeChatDoc();
    let ctx = { activeStage: 4, hasScanMesh: true, meshEditOpen: false };
    const chat = createAgentChatPanel({
      doc,
      panelEl: panel,
      toggleBtnEl: btn,
      liveDotEl: dot,
      unreadBadgeEl: unread,
      getContext: () => ctx,
    });
    chat.setOpen(true);

    // 1. Wrapped ProjectChatEvent gate in pending_gates unwraps cleanly into pinned Action Needed strip
    chat.setActivityState({
      pending_gates: [
        {
          seq: 7,
          id: "ev_wrapped_1",
          type: "gate",
          gate: {
            gate_id: "wrapped_g1",
            status: "pending",
            blocking: true,
            title: "Confirm Wrapped Gate",
            actions: [{ id: "approve", label: "Approve", cls: "emerald" }],
          },
        },
      ],
      active_targets: [
        { kind: "mesh_edit", id: null, label: "Edit Scan Mesh", tone: "neutral" },
      ],
      active_busy_sources: [
        { source: "auto_scan", label: "Auto-Scan", detail: "Ring 1" },
      ],
      hardware_lease: { holder: "auto_scan", label: "Auto-Scan", preempted: false },
    });
    const pinned = panel.findTestId("agent-chat-pinned-gates");
    assert.equal(pinned.hidden, false);
    assert.match(pinned.textContent, /Action Needed \(1\)/);
    assert.match(pinned.textContent, /Confirm Wrapped Gate/);

    // 2. Passive mesh_edit in active_targets must NOT hijack Stage 4 extensions_note
    assert.equal(chat.getActiveTarget().kind, "extensions_note");
    // Target popover must include and select extensions_note even when activeTargets only contains mesh_edit
    panel.findTestId("agent-chat-route").click();
    const extOpt = panel.findTestId("agent-chat-target-option-extensions_note");
    assert.ok(extOpt, "extensions_note must appear in Stage 4 target popover");
    assert.equal(extOpt.getAttribute("aria-selected"), "true");
    panel.findTestId("agent-chat-route").click();

    // 3. Stage 1 must also keep cad_brief instead of passive mesh_edit
    ctx = { activeStage: 1, hasScanMesh: true, meshEditOpen: false };
    chat.syncRouteUi();
    assert.equal(chat.getActiveTarget().kind, "cad_brief");

    // 4. setTarget locks composer to mesh_edit and setTarget(null) clears back to stage route
    chat.setTarget({ kind: "mesh_edit", id: null });
    assert.equal(chat.getActiveTarget().kind, "mesh_edit");
    assert.equal(chat.getActiveTarget().manual, true);
    chat.setTarget(null);
    assert.equal(chat.getActiveTarget().kind, "cad_brief");

    // 5. Preempted hardware_lease clears lease badge from composite busy footer
    assert.match(panel.findTestId("agent-chat-live-footer").textContent, /Auto-Scan/);
    assert.match(panel.findTestId("agent-chat-live-footer").textContent, /🔒/);
    chat.setActivityState({
      hardware_lease: { holder: "auto_scan", label: "Auto-Scan", preempted: true },
    });
    assert.doesNotMatch(panel.findTestId("agent-chat-live-footer").textContent, /🔒/);
  });

  it("preserves SPDX headers and contains zero innerHTML across all 4 owned modules", () => {
    for (const rel of [
      "frontend/assets/js/agent_chat_panel.js",
      "frontend/assets/js/studio_shell.js",
      "frontend/assets/js/setup_panel.js",
      "frontend/assets/js/printer_connect.js",
    ]) {
      const src = fs.readFileSync(path.resolve(rel), "utf8");
      assert.match(src, /SPDX-License-Identifier:\s*AGPL-3\.0-or-later/, `Missing SPDX in ${rel}`);
      assert.equal(/\.innerHTML\s*=/.test(src), false, `innerHTML assignment forbidden in ${rel}`);
      assert.equal(/\binnerHTML\b/i.test(src), false, `innerHTML reference forbidden in ${rel}`);
    }
  });
});
