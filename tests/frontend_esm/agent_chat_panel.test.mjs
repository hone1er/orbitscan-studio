// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Unit tests for the upgraded Agent Chat panel:
 * - 5-state composer routing (`cad_brief`, `cad_live_steer`, `cad_queue_steer`, `cad_reply`, `cad_revision`, `pipeline_gate`)
 * - MCP/tool server classification badges
 * - Smart burst folding (only 3+ consecutive read-only metadata calls; never capture/flip/sc_run/error/thumbnail)
 * - Feed filters (`all`, `chat_mcp`, `chat_only`)
 * - Legacy log conversion
 * - In-place event-ID streaming updates preserving multiple assistant bubbles inside one stage
 */
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  classifyChatEventServer,
  createAgentChatPanel,
  deriveChatEventsFromLegacyLog,
  filterChatEvents,
  groupReadOnlyBursts,
  resolveChatRoute,
} from "../../frontend/assets/js/agent_chat_panel.js";

class FakeElement {
  constructor(tag, doc) {
    this.tagName = String(tag).toUpperCase();
    this.ownerDocument = doc;
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this.listeners = new Map();
    this.className = "";
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.text = "";
    this.scrollTop = 0;
    this.scrollHeight = 400;
    this.clientHeight = 400;
  }
  set innerHTML(_v) {
    throw new Error("innerHTML is forbidden in agent_chat_panel.js");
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
  setAttribute(k, v) { this.attributes[k] = String(v); if (k === "class") this.className = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  hasAttribute(k) { return k in this.attributes; }
  appendChild(k) {
    const node = typeof k === "string" ? Object.assign(new FakeElement("#text", this.ownerDocument), { text: k }) : k;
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
  replaceChildren(...kids) {
    for (const c of this.children) c.parentElement = null;
    this.children = [];
    this.append(...kids);
  }
  addEventListener(type, fn) { this.listeners.set(type, [...(this.listeners.get(type) || []), fn]); }
  removeEventListener() {}
  focus() {}
  scrollTo({ top } = {}) { if (Number.isFinite(top)) this.scrollTop = top; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  findTestId(tid) { return this.all().find((e) => e.getAttribute("data-testid") === tid) || null; }
  findAllTestId(tid) { return this.all().filter((e) => e.getAttribute("data-testid") === tid); }
}

function fakeDoc() {
  const doc = new FakeElement("document", null);
  doc.body = new FakeElement("body", doc);
  doc.appendChild(doc.body);
  doc.createElement = (tag) => new FakeElement(tag, doc);
  doc.createTextNode = (txt) => Object.assign(new FakeElement("#text", doc), { text: String(txt) });
  doc.createDocumentFragment = () => new FakeElement("#FRAGMENT", doc);
  doc.getElementById = (id) => doc.all().find((e) => e.id === id) || null;
  const panel = Object.assign(doc.createElement("aside"), { id: "agentChatPanel" });
  const btn = Object.assign(doc.createElement("button"), { id: "btnAgentChatToggle" });
  const dot = Object.assign(doc.createElement("span"), { id: "agentChatLiveDot" });
  const unread = Object.assign(doc.createElement("span"), { id: "agentChatUnreadBadge" });
  doc.body.append(panel, btn, dot, unread);
  return { doc, panel, btn, dot, unread };
}

describe("resolveChatRoute", () => {
  it("routes all 5+ states cleanly including live steer vs queued steer while running", () => {
    assert.equal(resolveChatRoute({ activeStage: 1 }).kind, "cad_brief");
    assert.equal(
      resolveChatRoute({ cadJob: { id: "j1", status: "waiting_input" } }).kind,
      "cad_reply",
    );
    assert.equal(
      resolveChatRoute({ activeStage: 4, pipelineRun: { id: "r1", status: "waiting_input" } }).kind,
      "pipeline_gate",
    );
    const realPipeRoute = resolveChatRoute({
      activeStage: 4,
      pipelineRun: { run_id: "prun_99", status: "waiting_input" },
    });
    assert.equal(realPipeRoute.kind, "pipeline_gate");
    assert.equal(realPipeRoute.runId, "prun_99");
    assert.equal(realPipeRoute.label, "Extension Gate");
    const live = resolveChatRoute({ cadJob: { id: "j2", status: "running", ai_provider: "t3_code", thread_id: "thr_1" } });
    assert.equal(live.kind, "cad_live_steer");
    assert.equal(live.tone, "live");
    assert.match(live.label, /Live Steer/i);

    const queued = resolveChatRoute({ cadJob: { id: "j3", status: "running", ai_provider: "claude_code" } });
    assert.equal(queued.kind, "cad_queue_steer");
    assert.equal(queued.tone, "live");
    assert.match(queued.label, /Queue Steer/i);

    const rev = resolveChatRoute({ cadJob: { id: "j4", status: "completed", rebuilt_stl_url: "/a.stl" }, activeStage: 3, pinCount: 2 });
    assert.equal(rev.kind, "cad_revision");
    assert.match(rev.label, /2 pins/);

    assert.equal(resolveChatRoute({ activeStage: 1, hasScanMesh: true, meshEditOpen: true }).kind, "mesh_edit");
    assert.equal(resolveChatRoute({ activeStage: 4 }).kind, "extensions_note");

    const psT3 = resolveChatRoute({
      prescanSetup: { status: "probing", ai_provider: "t3_code", agent_thread_id: "thr_ps_1" },
    });
    assert.equal(psT3.kind, "prescan_live_steer");
    assert.equal(psT3.tone, "live");
    assert.match(psT3.label, /Pre-Scan/i);

    const psVlm = resolveChatRoute({
      prescanSetup: { status: "probing", ai_provider: "google_gemini" },
    });
    assert.equal(psVlm.kind, "prescan_queue_steer");
    assert.equal(psVlm.tone, "live");

    const psWait = resolveChatRoute({
      prescanSetup: { status: "awaiting_part_removal", ai_provider: "t3_code" },
    });
    assert.equal(psWait.kind, "prescan_steer");
    assert.equal(psWait.tone, "waiting");
  });
});

describe("classifyChatEventServer", () => {
  it("maps tool names and explicit server hints to color-coded badges", () => {
    assert.deepEqual(classifyChatEventServer("fetch_scan_photo", "OrbitScan MCP"), {
      server: "OrbitScan MCP",
      badgeCls: "b-mcp-orbit",
    });
    assert.deepEqual(classifyChatEventServer("mcp__orbitscan-mesh__capture_active_closeup", ""), {
      server: "OrbitScan MCP",
      badgeCls: "b-mcp-orbit",
    });
    assert.deepEqual(classifyChatEventServer("sc_run", ""), {
      server: "SolidCraft",
      badgeCls: "b-mcp-solidcraft",
    });
    assert.deepEqual(classifyChatEventServer("qa_audit", "MeshKit"), {
      server: "MeshKit",
      badgeCls: "b-mcp-meshkit",
    });
    assert.deepEqual(classifyChatEventServer("Bash", ""), {
      server: "Tool",
      badgeCls: "b-mcp-tool",
    });
    assert.deepEqual(classifyChatEventServer("probe_prescan_view", ""), {
      server: "OrbitScan MCP",
      badgeCls: "b-mcp-orbit",
    });
    assert.deepEqual(classifyChatEventServer("apply_prescan_optics", ""), {
      server: "OrbitScan MCP",
      badgeCls: "b-mcp-orbit",
    });
    assert.deepEqual(classifyChatEventServer("request_part_removal_calibration", ""), {
      server: "OrbitScan MCP",
      badgeCls: "b-mcp-orbit",
    });
  });
});

describe("groupReadOnlyBursts & filterChatEvents", () => {
  it("folds only 3+ consecutive successful read-only metadata calls without thumbnails", () => {
    const events = [
      { id: "r1", type: "mcp_call", tool: "list_scan_photos", ok: true, status: "ok", duration_ms: 40 },
      { id: "r2", type: "mcp_call", tool: "get_rig_status", ok: true, status: "ok", duration_ms: 25 },
      { id: "r3", type: "tool_call", tool: "Read", ok: true, status: "ok", duration_ms: 15 },
      // Must NOT fold: capture, flip, sc_run, thumbnail, error
      { id: "c1", type: "mcp_call", tool: "capture_active_closeup", ok: true, status: "ok", duration_ms: 400 },
      { id: "f1", type: "mcp_call", tool: "request_part_flip", ok: true, status: "ok", duration_ms: 20 },
      { id: "s1", type: "mcp_call", tool: "sc_run", ok: true, status: "ok", duration_ms: 1200 },
      { id: "t1", type: "mcp_call", tool: "list_scan_photos", ok: true, status: "ok", thumbnail_url: "/thumb.jpg" },
      { id: "e1", type: "mcp_call", tool: "get_scan_info", ok: false, status: "error" },
      // Only 2 consecutive read-only calls should stay expanded
      { id: "a1", type: "tool_call", tool: "Glob", ok: true, status: "ok" },
      { id: "a2", type: "tool_call", tool: "Grep", ok: true, status: "ok" },
    ];
    const grouped = groupReadOnlyBursts(events);
    assert.equal(grouped[0].type, "tool_burst");
    assert.equal(grouped[0].items.length, 3);
    assert.equal(grouped[0].totalDurationMs, 80);
    assert.deepEqual(
      grouped.slice(1).map((e) => e.id),
      ["c1", "f1", "s1", "t1", "e1", "a1", "a2"],
    );
  });

  it("filters All vs Chat & MCP vs Chat only (keeping MCP cards that carry thumbnails)", () => {
    const events = [
      { id: "b1", type: "run_brief", text: "Match 4 mm bore" },
      { id: "a1", type: "assistant", text: "Inspecting scan" },
      { id: "t1", type: "tool_call", tool: "Bash", ok: true },
      { id: "m1", type: "mcp_call", tool: "get_rig_status", ok: true },
      { id: "m2", type: "mcp_call", tool: "fetch_scan_photo", ok: true, thumbnail_url: "/p.jpg" },
      { id: "u1", type: "user", text: "Watch the bottom lip" },
    ];
    assert.deepEqual(filterChatEvents(events, "all").map((e) => e.id), ["b1", "a1", "t1", "m1", "m2", "u1"]);
    assert.deepEqual(filterChatEvents(events, "chat_mcp").map((e) => e.id), ["b1", "a1", "m1", "m2", "u1"]);
    assert.deepEqual(filterChatEvents(events, "chat_only").map((e) => e.id), ["b1", "a1", "m2", "u1"]);
  });
});

describe("deriveChatEventsFromLegacyLog", () => {
  it("converts legacy log lines into structured user, assistant, MCP, and tool events", () => {
    const events = deriveChatEventsFromLegacyLog({
      id: "job_leg",
      log: [
        "[Agent] Checking top bore diameter.",
        "[Agent] [Tool] mcp__orbitscan-mesh__fetch_scan_photo (photo #4)",
        "[Tool] Bash ls",
        "[User Reply] It is 11.0 mm.",
        "[Workspace] Staged 12 photos",
      ],
    });
    assert.equal(events.length, 5);
    assert.equal(events[0].type, "assistant");
    assert.equal(events[1].type, "mcp_call");
    assert.equal(events[1].server, "OrbitScan MCP");
    assert.equal(events[1].tool, "fetch_scan_photo");
    assert.equal(events[2].type, "tool_call");
    assert.equal(events[3].type, "user");
    assert.equal(events[3].text, "It is 11.0 mm.");
    assert.equal(events[4].tool, "Workspace");
  });
});

describe("createAgentChatPanel streaming updates", () => {
  it("preserves multiple assistant bubbles in the same stage and updates tool cards in place by event ID", () => {
    const { doc, panel, btn, dot, unread } = fakeDoc();
    const chat = createAgentChatPanel({
      doc,
      panelEl: panel,
      toggleBtnEl: btn,
      liveDotEl: dot,
      unreadBadgeEl: unread,
    });
    chat.setOpen(true);

    chat.syncFromCadJob({
      id: "job_stream_1",
      status: "running",
      stage: "rebuild",
      ai_provider: "claude_code",
      chat_events: [
        { id: "m_1", type: "assistant", sender: "CAD Agent", text: "Measuring flange thickness first." },
        { id: "t_1", type: "mcp_call", server: "SolidCraft", tool: "sc_run", status: "running", ok: true, args_summary: "base.sc" },
      ],
    });
    assert.equal(panel.findAllTestId("chat-msg-assistant").length, 1);
    assert.equal(panel.findAllTestId("chat-mcp-card").length, 1);
    assert.match(panel.findTestId("chat-mcp-card").textContent, /Running/);

    // Same stage, second assistant bubble + in-place completion of t_1
    chat.syncFromCadJob({
      id: "job_stream_1",
      status: "running",
      stage: "rebuild",
      ai_provider: "claude_code",
      chat_events: [
        { id: "m_1", type: "assistant", sender: "CAD Agent", text: "Measuring flange thickness first." },
        { id: "t_1", type: "mcp_call", server: "SolidCraft", tool: "sc_run", status: "ok", ok: true, duration_ms: 820, args_summary: "base.sc", result_summary: "PASS · 12 faces" },
        { id: "m_2", type: "assistant", sender: "CAD Agent", text: "Base plate built; cutting M4 holes next." },
      ],
    });
    const assistants = panel.findAllTestId("chat-msg-assistant");
    assert.equal(assistants.length, 2);
    assert.match(assistants[0].textContent, /flange thickness/);
    assert.match(assistants[1].textContent, /cutting M4 holes/);

    const mcpCards = panel.findAllTestId("chat-mcp-card");
    assert.equal(mcpCards.length, 1);
    assert.match(mcpCards[0].textContent, /PASS · 12 faces/);
    assert.match(mcpCards[0].textContent, /820ms/);
  });

  it("syncs paused and completed pipeline runs using backend run_id and step_results.open_questions", () => {
    const { doc, panel, btn, dot, unread } = fakeDoc();
    let activeRun = {
      run_id: "prun_live_1",
      pipeline_name: "DFM → Quote → Slicer",
      status: "waiting_input",
      paused_step_index: 0,
      step_results: [
        {
          step_index: 0,
          extension_id: "dfm-inspector",
          status: "waiting_input",
          open_questions: ["Overhang is 58 deg — approve override?"],
        },
      ],
    };
    const chat = createAgentChatPanel({
      doc,
      panelEl: panel,
      toggleBtnEl: btn,
      liveDotEl: dot,
      unreadBadgeEl: unread,
      getContext: () => ({ activeStage: 4, pipelineRun: activeRun }),
    });
    chat.setOpen(true);
    chat.syncFromPipelineRun(activeRun);

    const msgs = chat.getMessages();
    const waitMsg = msgs.find((m) => String(m.text || "").includes("Overhang is 58 deg"));
    assert.ok(waitMsg, "Expected paused step open_questions to post to Agent Chat");
    assert.equal(waitMsg.actions.length, 2);
    assert.equal(waitMsg.actions[0].runId, "prun_live_1");
    assert.equal(panel.findTestId("agent-chat-route").textContent, "Extension Gate");

    // Completed pipeline posts step_results summary
    activeRun = {
      ...activeRun,
      status: "completed",
      step_results: [
        { step_index: 0, extension_id: "dfm-inspector", status: "completed" },
        { step_index: 1, extension_id: "cost-estimator", status: "completed" },
      ],
    };
    chat.syncFromPipelineRun(activeRun);
    const doneMsg = chat.getMessages().find((m) => String(m.text || "").includes("completed"));
    assert.ok(doneMsg);
    assert.deepEqual(doneMsg.toolSteps, ["dfm-inspector: completed", "cost-estimator: completed"]);
  });

  it("syncs Pre-Scan Setup chat_events (milestone, running->ok probe thumbnail, assistant, actions) and coordinates live busy with CAD job", () => {
    const { doc, panel, btn, dot, unread } = fakeDoc();
    let activePs = {
      run_id: "ps_1",
      status: "probing",
      ai_provider: "t3_code",
      agent_thread_id: "thr_ps_1",
      latest_activity: "Probing 0.65×…",
      chat_events: [
        { id: "ps:ps_1:start", type: "milestone", label: "Pre-Scan Setup · t3_code" },
        { id: "ps_probe:p1", type: "mcp_call", server: "OrbitScan MCP", tool: "probe_prescan_view", status: "running", ok: null, args_summary: "0.65×" },
      ],
    };
    let activeCad = null;
    const chat = createAgentChatPanel({
      doc,
      panelEl: panel,
      toggleBtnEl: btn,
      liveDotEl: dot,
      unreadBadgeEl: unread,
      getContext: () => ({ prescanSetup: activePs, cadJob: activeCad }),
    });
    chat.setOpen(true);
    chat.syncFromPrescanSetup(activePs);

    assert.equal(panel.findTestId("agent-chat-live-footer").hidden, false);
    assert.equal(panel.findTestId("agent-chat-route").textContent, "Pre-Scan · Live Steer");
    assert.equal(panel.findAllTestId("chat-stage-divider").length, 1);
    assert.match(panel.findTestId("chat-mcp-card").textContent, /Running/);

    // Finishing CAD job does NOT clear live busy while pre-scan is active
    activeCad = { id: "cad_done", status: "completed", chat_events: [] };
    chat.syncFromCadJob(activeCad);
    assert.equal(panel.findTestId("agent-chat-live-footer").hidden, false);

    // Probe completes in-place with thumbnail + assistant bubble + inline calibration actions
    activePs = {
      ...activePs,
      status: "awaiting_part_removal",
      chat_events: [
        ...activePs.chat_events.slice(0, 1),
        {
          id: "ps_probe:p1",
          type: "mcp_call",
          server: "OrbitScan MCP",
          tool: "probe_prescan_view",
          status: "ok",
          ok: true,
          duration_ms: 920,
          args_summary: "0.65×",
          result_summary: "0.65× ultra_wide · 12 ArUco",
          thumbnail_url: "/api/sessions/s1/files/prescan_probes/p1.jpg",
        },
        {
          id: "ps_cal_msg:c1",
          type: "assistant",
          sender: "Pre-Scan Agent",
          tone: "warn",
          text: "Remove part for calibration.",
          actions: [{ id: "prescan_part_removed", label: "Part Removed — Calibrate", cls: "emerald" }],
        },
      ],
    };
    chat.syncFromPrescanSetup(activePs);
    assert.equal(panel.findAllTestId("chat-mcp-card").length, 1);
    assert.match(panel.findTestId("chat-mcp-card").textContent, /0\.65× ultra_wide/);
    assert.equal(panel.findTestId("agent-chat-route").textContent, "Pre-Scan · Waiting");
    assert.ok(chat.getMessages().find((m) => m.id === "ps_cal_msg:c1")?.actions?.length === 1);

    // Non-fold check: 3 consecutive pre-scan probe calls must NOT fold
    const threeProbes = [1, 2, 3].map((i) => ({
      id: `pp_${i}`,
      type: "mcp_call",
      tool: "probe_prescan_view",
      ok: true,
      status: "ok",
    }));
    assert.equal(groupReadOnlyBursts(threeProbes).length, 3);
  });
});
