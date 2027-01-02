// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Dedicated Agent Chat Side Panel for OrbitScan Studio.
 *
 * Full chronological live conversation + structured MCP / tool activity stream,
 * cleanly separated from Stage 2's glanceable `Agent Work` engineering dashboard:
 * - Event-ID-keyed streaming updates (updates running tool/MCP cards in place; NEVER dedupes by stage)
 * - Top Filter Bar (`All` · `Chat & MCP` · `Chat only`)
 * - Distinct inline MCP & Tool call cards with server pills, 1-line args/outcome,
 *   duration/status, clickable photo/render thumbnails, and expandable `Args & Result`
 * - Smart Burst Grouping (folds ONLY 3+ consecutive read-only metadata calls with no thumbnail/error)
 * - Safe inline Markdown (`**bold**`, `` `code` ``, bullet lists) via createElement/textContent only
 * - 5-state always-interactive composer (brief, live/queued steer while running, waiting reply,
 *   follow-up/revision with 3D pins, and Stage 4 extension pipeline gates)
 * - Live footer pulse + sticky auto-scroll + floating "↓ Jump to latest" pill
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

import { markAsPlainNote } from "./pin_manager.js";

const SCROLL_BOTTOM_THRESHOLD_PX = 56;
const MAX_CHAT_EVENTS = 320;
const READ_ONLY_BURST_RE = /^(?:list_|get_|read_|Read$|Glob$|Grep$)/;
const NEVER_FOLD_TOOL_RE = /(?:capture_|probe_prescan_view|apply_prescan_optics|request_part_removal_calibration|run_prescan_optics_analysis|execute_|request_part_flip|sc_run|sc_eval|sc_stl|render_|photo_reproject|photo_sheet|qa_|compare_|verify_|review_|submit_|claim_|slice_|detect_|raycast_|Bash$|bash$|shell$)/i;
const PRESCAN_ACTIVE_STATUSES = new Set(["probing", "calibrating", "awaiting_agent", "awaiting_part_removal"]);
const PRESCAN_WAITING_STATUSES = new Set(["awaiting_part_removal", "awaiting_part_replace"]);
const NON_REVISABLE_CAD_STATUSES = new Set([
  "queued",
  "running",
  "cancelled",
  "paused",
  "handoff_ready",
  "waiting_for_agent",
]);

export const SOURCE_FILTER_GROUPS = Object.freeze({
  vision_rig: new Set(["prescan", "active_vision", "recon"]),
  cad_mesh: new Set(["mesh_edit", "cad", "review"]),
  extensions: new Set(["extension", "pipeline", "checkpoint"]),
});

function inferEventSourceGroup(ev) {
  const src = String(ev?.source || "").toLowerCase();
  for (const [group, set] of Object.entries(SOURCE_FILTER_GROUPS)) {
    if (set.has(src)) return group;
  }
  const hint = String(ev?.target_source || ev?.stage || ev?.gate?.gate_kind || "").toLowerCase();
  for (const [group, set] of Object.entries(SOURCE_FILTER_GROUPS)) {
    if (set.has(hint)) return group;
  }
  if (hint.startsWith("prescan") || hint.startsWith("active_vision") || hint.startsWith("recon")) return "vision_rig";
  if (hint.startsWith("cad") || hint.startsWith("mesh_edit") || hint.startsWith("review")) return "cad_mesh";
  if (hint.startsWith("ext") || hint.startsWith("pipe") || hint.startsWith("checkpoint")) return "extensions";
  return null;
}

function isLowSignalToolCall(ev) {
  if (!ev || ev.type !== "tool_call") return false;
  if (ev.ok === false || ev.status === "error" || ev.status === "running") return false;
  if (ev.thumbnail_url || (Array.isArray(ev.artifacts) && ev.artifacts.length > 0)) return false;
  return true;
}

function formatTimeHHMM(rawTs) {
  let d = null;
  if (rawTs instanceof Date && !Number.isNaN(rawTs.getTime())) {
    d = rawTs;
  } else if (typeof rawTs === "number" && Number.isFinite(rawTs)) {
    d = new Date(rawTs > 1e12 ? rawTs : rawTs * 1000);
  } else if (typeof rawTs === "string" && rawTs.trim()) {
    const asNum = Number(rawTs);
    if (Number.isFinite(asNum)) {
      d = new Date(asNum > 1e12 ? asNum : asNum * 1000);
    } else {
      const parsed = new Date(rawTs);
      if (!Number.isNaN(parsed.getTime())) d = parsed;
    }
  }
  if (!d || Number.isNaN(d.getTime())) d = new Date();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

function isCadJobActive(job) {
  return Boolean(job?.id && ["queued", "running", "waiting_input"].includes(String(job.status || "").toLowerCase()));
}

function isPrescanSetupActive(ps) {
  return Boolean(ps && PRESCAN_ACTIVE_STATUSES.has(String(ps.status || "").toLowerCase()));
}

/**
 * Decide where an outgoing composer message routes based on current workspace state.
 */
export function resolveChatRoute({
  cadJob = null,
  prescanSetup = null,
  pipelineRun = null,
  activeStage = 1,
  pinCount = 0,
  hasScanMesh = false,
  meshEditOpen = false,
} = {}) {
  const cadStatus = String(cadJob?.status || "").toLowerCase();
  if (cadJob?.id && cadStatus === "waiting_input") {
    return {
      kind: "cad_reply",
      label: "Reply Needed · Waiting",
      placeholder: "Answer the agent's question to resume…",
      jobId: cadJob.id,
      tone: "waiting",
    };
  }
  const pipeRunId = pipelineRun?.run_id || pipelineRun?.id || "";
  const pipeStatus = String(pipelineRun?.status || "").toLowerCase();
  if (activeStage === 4 && pipeRunId && pipeStatus === "waiting_input") {
    return {
      kind: "pipeline_gate",
      label: "Extension Gate",
      placeholder: "Add optional guidance for this paused step, or Approve / Reject…",
      runId: pipeRunId,
      tone: "waiting",
    };
  }
  const psStatus = String(prescanSetup?.status || "").toLowerCase();
  if (PRESCAN_WAITING_STATUSES.has(psStatus)) {
    return {
      kind: "prescan_steer",
      label: "Pre-Scan · Waiting",
      placeholder: "Message the Pre-Scan Agent, or click a calibration action above…",
      tone: "waiting",
    };
  }
  if (["probing", "calibrating", "awaiting_agent"].includes(psStatus)) {
    const isT3 = Boolean(
      prescanSetup?.agent_thread_id
      || String(prescanSetup?.ai_provider || "").toLowerCase() === "t3_code"
    );
    return {
      kind: isT3 ? "prescan_live_steer" : "prescan_queue_steer",
      label: isT3 ? "Pre-Scan · Live Steer" : "Pre-Scan · Queue Steer",
      placeholder: isT3
        ? "Message the Pre-Scan Agent (delivered next turn — won't interrupt)…"
        : "Send guidance to the Pre-Scan Agent (picked up next round)…",
      tone: "live",
    };
  }
  if (cadJob?.id && (cadStatus === "running" || cadStatus === "queued")) {
    const isT3 = Boolean(cadJob.thread_id || String(cadJob.ai_provider || "").toLowerCase() === "t3_code");
    if (isT3) {
      return {
        kind: "cad_live_steer",
        label: "Live Steer · Running",
        placeholder: "Message the running agent (delivered next turn — won't interrupt)…",
        jobId: cadJob.id,
        tone: "live",
      };
    }
    return {
      kind: "cad_queue_steer",
      label: "Queue Steer · Running",
      placeholder: "Queue steering note for the running agent…",
      jobId: cadJob.id,
      tone: "live",
    };
  }
  const cadBlockedFromRevision = NON_REVISABLE_CAD_STATUSES.has(cadStatus) || Boolean(cadJob?.waiting_for_agent);
  const cadRevisable = Boolean(
    cadJob?.id
    && !cadBlockedFromRevision
    && (cadJob.rebuilt_stl_url || cadJob.failure_guidance?.has_draft_cad || cadStatus === "completed" || cadStatus === "failed")
  );
  if ((cadRevisable && (activeStage === 2 || activeStage === 3 || pinCount > 0)) || (cadJob?.id && !cadBlockedFromRevision && pinCount > 0)) {
    return {
      kind: "cad_revision",
      label: pinCount > 0 ? `CAD Revision (${pinCount} pin${pinCount === 1 ? "" : "s"})` : "Follow-Up / Revise",
      placeholder: pinCount > 0
        ? `Describe changes for your ${pinCount} pinned spot${pinCount === 1 ? "" : "s"}…`
        : "Ask a follow-up or request a CAD revision…",
      jobId: cadJob.id,
      tone: "revise",
    };
  }
  if (activeStage === 1 && hasScanMesh && meshEditOpen) {
    return {
      kind: "mesh_edit",
      label: "Mesh Edit AI",
      placeholder: "Describe a direct mesh edit (e.g. flatten bottom 1 mm, add 4 mm center hole)…",
    };
  }
  if (activeStage === 4) {
    return {
      kind: "extensions_note",
      label: "Extensions & Pipelines",
      placeholder: "Ask about DFM, quoting, nesting, or reply to a pipeline step…",
    };
  }
  return {
    kind: "cad_brief",
    label: "Brief & Notes",
    placeholder: "Add instructions for the agent, or notes for your next CAD build…",
  };
}

/**
 * Group raw job log lines into concise human-readable tool steps (kept for legacy callers).
 */
export function compactToolSteps(logLines = []) {
  if (!Array.isArray(logLines)) return [];
  const cleaned = [];
  for (const raw of logLines) {
    const line = String(raw || "").trim();
    if (!line) continue;
    if (cleaned.length && cleaned[cleaned.length - 1] === line) continue;
    cleaned.push(line.length > 260 ? `${line.slice(0, 257)}…` : line);
  }
  return cleaned.slice(-40);
}

/**
 * Map a tool name / explicit server label to a display server name and CSS pill class.
 */
export function classifyChatEventServer(toolName = "", explicitServer = "") {
  const exp = String(explicitServer || "").trim();
  const tn = String(toolName || "").trim();
  const lowExp = exp.toLowerCase();
  const lowTn = tn.toLowerCase();
  if (
    lowExp.includes("orbitscan")
    || lowTn.startsWith("mcp__orbitscan-mesh__")
    || lowTn.startsWith("prescan_")
    || lowTn.startsWith("probe_prescan_")
    || lowTn.startsWith("apply_prescan_")
    || lowTn.startsWith("run_prescan_")
    || lowTn === "request_part_removal_calibration"
  ) {
    return { server: "OrbitScan MCP", badgeCls: "b-mcp-orbit" };
  }
  if (lowExp.includes("solidcraft") || lowTn.startsWith("sc_") || lowTn.includes("solidcraft")) {
    return { server: "SolidCraft", badgeCls: "b-mcp-solidcraft" };
  }
  if (lowExp.includes("meshkit") || lowTn.startsWith("mcp__orbitscan-meshkit__")) {
    return { server: "MeshKit", badgeCls: "b-mcp-meshkit" };
  }
  if (lowExp === "mcp" || lowTn.startsWith("mcp__")) {
    return { server: "MCP", badgeCls: "b-mcp-meshkit" };
  }
  return { server: exp || "Tool", badgeCls: "b-mcp-tool" };
}

function isFoldableReadOnlyEvent(ev) {
  if (!ev || (ev.type !== "mcp_call" && ev.type !== "tool_call")) return false;
  if (ev.ok === false || ev.status === "error" || ev.status === "running") return false;
  if (ev.thumbnail_url || (Array.isArray(ev.artifacts) && ev.artifacts.length > 0)) return false;
  const tool = String(ev.tool || "").trim();
  if (!tool || NEVER_FOLD_TOOL_RE.test(tool)) return false;
  return READ_ONLY_BURST_RE.test(tool);
}

/**
 * Fold ONLY 3+ consecutive successful read-only metadata tool calls (with no thumbnails)
 * into a single expandable burst pill. Never folds capture, flip, CAD build, QA, render, or failed calls.
 */
export function groupReadOnlyBursts(events = []) {
  if (!Array.isArray(events)) return [];
  const out = [];
  let buf = [];
  const flush = () => {
    if (!buf.length) return;
    if (buf.length >= 3) {
      const totalDurationMs = buf.reduce((acc, e) => acc + (Number.isFinite(Number(e.duration_ms)) ? Number(e.duration_ms) : 0), 0);
      out.push({
        id: `burst:${buf[0].id}:${buf[buf.length - 1].id}`,
        type: "tool_burst",
        items: buf.slice(),
        totalDurationMs,
        label: `Inspected ${buf.length} read-only calls`,
      });
    } else {
      for (const e of buf) out.push(e);
    }
    buf = [];
  };
  for (const ev of events) {
    if (isFoldableReadOnlyEvent(ev)) {
      buf.push(ev);
    } else {
      flush();
      out.push(ev);
    }
  }
  flush();
  return out;
}

/**
 * Filter chat events for the top bar:
 * - Legacy modes: `all`, `chat_mcp`, `chat_only`
 * - Source modes: `vision_rig`, `cad_mesh`, `extensions`
 */
export function filterChatEvents(events = [], filterMode = "all") {
  if (!Array.isArray(events)) return [];
  if (filterMode === "chat_mcp") {
    return events.filter((ev) => ev && ev.type !== "tool_call");
  }
  if (filterMode === "chat_only") {
    return events.filter((ev) => {
      if (!ev) return false;
      if (ev.type === "run_brief" || ev.type === "user" || ev.type === "assistant" || ev.type === "gate") return true;
      if (ev.type === "mcp_call" && (ev.thumbnail_url || (Array.isArray(ev.artifacts) && ev.artifacts.length > 0))) return true;
      return false;
    });
  }
  if (Object.prototype.hasOwnProperty.call(SOURCE_FILTER_GROUPS, filterMode)) {
    const allowed = SOURCE_FILTER_GROUPS[filterMode];
    return events.filter((ev) => {
      if (!ev) return false;
      const src = String(ev.source || "").toLowerCase();
      if (allowed.has(src)) return true;
      if (src === "user" || src === "system" || !src) {
        const inferred = inferEventSourceGroup(ev);
        return inferred === null || inferred === filterMode;
      }
      return false;
    });
  }
  return events.slice();
}

/**
 * Convert legacy `job.log` strings into structured chronological events when `job.chat_events` is absent.
 */
export function deriveChatEventsFromLegacyLog(job) {
  const logs = Array.isArray(job?.log) ? job.log : [];
  const jobId = String(job?.id || "legacy");
  const events = [];
  logs.forEach((raw, idx) => {
    const line = String(raw || "").trim();
    if (!line) return;
    if (line.startsWith("[User Reply] ")) {
      events.push({
        id: `legacy:${jobId}:u:${idx}`,
        type: "user",
        sender: "You",
        text: line.slice("[User Reply] ".length),
        delivery_tag: "Sent",
      });
      return;
    }
    const agentMatch = line.match(/^\[(Agent|Claude Code|OpenCode|T3 Code)\]\s*(.+)$/s);
    if (agentMatch) {
      const sender = agentMatch[1] === "Agent" ? "CAD Agent" : `CAD Agent (${agentMatch[1]})`;
      const body = agentMatch[2].trim();
      const toolMatch = body.match(/^\[Tool\]\s*(\S+)(?:\s*\((.+)\))?/);
      if (toolMatch) {
        const cls = classifyChatEventServer(toolMatch[1], "");
        const isMcp = cls.server !== "Tool";
        events.push({
          id: `legacy:${jobId}:t:${idx}`,
          type: isMcp ? "mcp_call" : "tool_call",
          server: cls.server,
          tool: toolMatch[1].replace(/^mcp__[^_]+(?:-[^_]+)*__/, ""),
          status: "ok",
          ok: true,
          args_summary: toolMatch[2] || "",
          result_summary: "",
        });
      } else {
        events.push({
          id: `legacy:${jobId}:a:${idx}`,
          type: "assistant",
          sender,
          text: body,
        });
      }
      return;
    }
    if (line.startsWith("[Tool] ")) {
      const toolName = line.slice("[Tool] ".length).trim().split(/\s+/)[0];
      const cls = classifyChatEventServer(toolName, "");
      events.push({
        id: `legacy:${jobId}:tool:${idx}`,
        type: cls.server !== "Tool" ? "mcp_call" : "tool_call",
        server: cls.server,
        tool: toolName,
        status: "ok",
        ok: true,
        args_summary: "",
        result_summary: "",
      });
      return;
    }
    if (line.startsWith("[Workspace] ")) {
      events.push({
        id: `legacy:${jobId}:ws:${idx}`,
        type: "tool_call",
        server: "Tool",
        tool: "Workspace",
        status: "ok",
        ok: true,
        args_summary: "",
        result_summary: line.slice("[Workspace] ".length),
      });
    }
  });
  return events;
}

/**
 * Check whether a scrollable container is scrolled near its bottom.
 */
export function isNearScrollBottom(el, thresholdPx = SCROLL_BOTTOM_THRESHOLD_PX) {
  if (!el) return true;
  const dist = Number(el.scrollHeight || 0) - Number(el.scrollTop || 0) - Number(el.clientHeight || 0);
  return dist <= thresholdPx;
}

function formatDurationMs(ms) {
  if (!Number.isFinite(Number(ms)) || Number(ms) < 0) return "";
  const val = Number(ms);
  return val < 1000 ? `${Math.round(val)}ms` : `${(val / 1000).toFixed(1)}s`;
}

function appendInlineFormatted(doc, parent, rawText) {
  const txt = String(rawText || "");
  const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
  let last = 0;
  let m;
  while ((m = tokenRe.exec(txt)) !== null) {
    if (m.index > last) {
      parent.appendChild(doc.createTextNode(txt.slice(last, m.index)));
    }
    const tok = m[0];
    if (tok.startsWith("**") && tok.endsWith("**")) {
      const strong = doc.createElement("strong");
      strong.textContent = tok.slice(2, -2);
      parent.appendChild(strong);
    } else if (tok.startsWith("`") && tok.endsWith("`")) {
      const code = doc.createElement("code");
      code.textContent = tok.slice(1, -1);
      parent.appendChild(code);
    }
    last = m.index + tok.length;
  }
  if (last < txt.length) {
    parent.appendChild(doc.createTextNode(txt.slice(last)));
  }
}

function renderSafeMarkdownBlocks(doc, container, text) {
  const blocks = String(text || "").split(/\n{2,}/);
  for (const rawBlock of blocks) {
    const lines = rawBlock.split("\n");
    const isList = lines.length > 0 && lines.every((l) => /^\s*[-*]\s+/.test(l) || !l.trim());
    if (isList && lines.some((l) => /^\s*[-*]\s+/.test(l))) {
      const ul = doc.createElement("ul");
      ul.className = "agent-chat-md-list";
      for (const l of lines) {
        if (!l.trim()) continue;
        const li = doc.createElement("li");
        appendInlineFormatted(doc, li, l.replace(/^\s*[-*]\s+/, ""));
        ul.appendChild(li);
      }
      container.appendChild(ul);
    } else {
      const p = doc.createElement("p");
      lines.forEach((l, i) => {
        if (i > 0) p.appendChild(doc.createElement("br"));
        appendInlineFormatted(doc, p, l);
      });
      container.appendChild(p);
    }
  }
}

function formatDetailBlock(val) {
  if (val == null || val === "") return "";
  if (typeof val === "string") return val;
  try {
    return JSON.stringify(val, null, 2);
  } catch {
    return String(val);
  }
}

/**
 * Create the dedicated Agent Chat Side Panel controller.
 */
export function createAgentChatPanel({
  panelEl,
  toggleBtnEl,
  liveDotEl = null,
  unreadBadgeEl = null,
  getContext = () => ({}),
  pinManager = null,
  onSendMessage = null,
  onOpenArtifact = null,
  onQuickAction = null,
  onActGate = null,
  onTargetChange = null,
  doc = typeof document !== "undefined" ? document : null,
} = {}) {
  let isOpen = false;
  let unreadCount = 0;
  let liveBusy = false;
  let liveFooterText = "";
  let filterMode = "all";
  let compactMode = true;
  let scrolledUp = false;
  let jumpingToLatest = false;
  let jumpClearTimer = null;
  let unseenWhileScrolled = 0;
  let events = [];
  const eventIndexById = new Map();
  let msgSeq = 1;
  let currentSessionId = null;

  // Project Blackboard state
  let latestSeq = 0;
  let hiddenBeforeSeq = 0;
  let hiddenEventIds = new Set();
  const clearWatermarkBySession = new Map();
  let pendingGates = [];
  const resolvingGates = new Map();
  const gateErrors = new Map();
  let activeTargets = [];
  let manualTargetOverride = null;
  let targetPopoverOpen = false;
  let activeBusySources = [];
  let hardwareLease = null;
  const retryPayloadsByMsgId = new Map();

  let headerSubEl = null;
  let filterBtns = [];
  let verbosityToggleEl = null;
  let pinnedGatesEl = null;
  let feedEl = null;
  let jumpBtnEl = null;
  let liveFooterEl = null;
  let liveFooterTextEl = null;
  let composerEl = null;
  let pinTrayEl = null;
  let routeChipEl = null;
  let targetPopoverEl = null;
  let inputEl = null;
  let sendBtnEl = null;

  function sessionKey(sid = currentSessionId) {
    return sid ? String(sid) : "__default__";
  }

  function saveClearWatermark() {
    clearWatermarkBySession.set(sessionKey(), {
      hiddenBeforeSeq,
      hiddenEventIds: new Set(hiddenEventIds),
    });
  }

  function loadClearWatermark() {
    const saved = clearWatermarkBySession.get(sessionKey());
    if (saved) {
      hiddenBeforeSeq = Number(saved.hiddenBeforeSeq || 0);
      hiddenEventIds = new Set(saved.hiddenEventIds || []);
    } else {
      hiddenBeforeSeq = 0;
      hiddenEventIds = new Set();
    }
  }

  function isEventHiddenByClear(ev) {
    if (!ev) return false;
    const seqNum = Number(ev.seq);
    if (ev.seq != null && Number.isFinite(seqNum) && seqNum > 0) {
      return hiddenBeforeSeq > 0 && seqNum <= hiddenBeforeSeq;
    }
    return hiddenEventIds.has(ev.id);
  }

  function clearView() {
    hiddenBeforeSeq = latestSeq;
    hiddenEventIds = new Set();
    for (const ev of events) {
      if (ev.seq == null || !Number.isFinite(Number(ev.seq)) || Number(ev.seq) <= 0) {
        hiddenEventIds.add(ev.id);
      }
    }
    saveClearWatermark();
    unseenWhileScrolled = 0;
    renderFeed();
  }

  function showEarlier() {
    hiddenBeforeSeq = 0;
    hiddenEventIds = new Set();
    saveClearWatermark();
    renderFeed();
  }

  function buildShell() {
    if (!panelEl || !doc) return;
    panelEl.replaceChildren();
    panelEl.setAttribute("data-testid", "agent-chat-panel");

    // Header
    const head = doc.createElement("header");
    head.className = "agent-chat-head";

    const titleWrap = doc.createElement("div");
    titleWrap.className = "agent-chat-head-title";
    const h2 = doc.createElement("h2");
    h2.textContent = "Agent Chat";
    headerSubEl = doc.createElement("div");
    headerSubEl.className = "agent-chat-head-sub";
    headerSubEl.textContent = "Live conversation & MCP stream";
    titleWrap.appendChild(h2);
    titleWrap.appendChild(headerSubEl);

    const headActions = doc.createElement("div");
    headActions.className = "agent-chat-head-actions";

    const clearBtn = doc.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "sm ghost";
    clearBtn.setAttribute("data-testid", "agent-chat-clear-btn");
    clearBtn.textContent = "Clear";
    clearBtn.title = "Hide earlier messages in this view (can be restored with Show earlier)";
    clearBtn.addEventListener("click", () => clearView());

    const closeBtn = doc.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "studio-icon-x";
    closeBtn.setAttribute("aria-label", "Close Agent Chat");
    closeBtn.setAttribute("data-testid", "close-agent-chat-btn");
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", () => setOpen(false));

    headActions.appendChild(clearBtn);
    headActions.appendChild(closeBtn);
    head.appendChild(titleWrap);
    head.appendChild(headActions);

    // Source Filter Bar (All · Vision & Rig · CAD & Mesh · Extensions) + Compact/Verbose toggle
    const filterBar = doc.createElement("div");
    filterBar.className = "agent-chat-filters";
    filterBar.setAttribute("role", "tablist");
    filterBar.setAttribute("aria-label", "Filter Agent Chat feed");
    filterBtns = [];
    for (const [mode, label] of [
      ["all", "All"],
      ["vision_rig", "Vision & Rig"],
      ["cad_mesh", "CAD & Mesh"],
      ["extensions", "Extensions"],
    ]) {
      const fb = doc.createElement("button");
      fb.type = "button";
      fb.className = `agent-chat-filter-btn${filterMode === mode ? " active" : ""}`;
      fb.setAttribute("role", "tab");
      fb.setAttribute("aria-selected", String(filterMode === mode));
      fb.setAttribute("data-testid", `agent-chat-filter-${mode}`);
      fb.dataset.filter = mode;
      fb.textContent = label;
      fb.addEventListener("click", () => {
        filterMode = mode;
        syncFilterUi();
        renderFeed();
      });
      filterBtns.push(fb);
      filterBar.appendChild(fb);
    }

    verbosityToggleEl = doc.createElement("button");
    verbosityToggleEl.type = "button";
    verbosityToggleEl.className = "agent-chat-verbosity-btn sm ghost";
    verbosityToggleEl.setAttribute("data-testid", "agent-chat-verbosity-toggle");
    verbosityToggleEl.addEventListener("click", () => {
      compactMode = !compactMode;
      syncVerbosityUi();
      renderFeed();
    });
    filterBar.appendChild(verbosityToggleEl);

    // Pinned "Action Needed (N)" strip (visible across all stages/filters whenever pending_gates > 0)
    pinnedGatesEl = doc.createElement("section");
    pinnedGatesEl.className = "agent-chat-pinned-gates";
    pinnedGatesEl.setAttribute("data-testid", "agent-chat-pinned-gates");
    pinnedGatesEl.setAttribute("aria-label", "Pending actions needed");
    pinnedGatesEl.hidden = true;

    // Bounded scroll feed wrapper (holds floating "Jump to latest" pill)
    const feedWrap = doc.createElement("div");
    feedWrap.className = "agent-chat-feed-wrap";

    feedEl = doc.createElement("div");
    feedEl.id = "agentChatFeed";
    feedEl.className = "agent-chat-feed";
    feedEl.setAttribute("data-testid", "agent-chat-feed");
    feedEl.setAttribute("role", "log");
    feedEl.setAttribute("aria-live", "polite");
    feedEl.addEventListener("scroll", () => {
      const near = isNearScrollBottom(feedEl);
      if (near) {
        jumpingToLatest = false;
        if (jumpClearTimer) {
          clearTimeout(jumpClearTimer);
          jumpClearTimer = null;
        }
        scrolledUp = false;
        unseenWhileScrolled = 0;
        syncJumpPill();
        return;
      }
      if (jumpingToLatest) return;
      scrolledUp = true;
      syncJumpPill();
    });

    jumpBtnEl = doc.createElement("button");
    jumpBtnEl.type = "button";
    jumpBtnEl.id = "btnAgentChatJumpLatest";
    jumpBtnEl.className = "agent-chat-jump-btn";
    jumpBtnEl.setAttribute("data-testid", "agent-chat-jump-latest");
    jumpBtnEl.hidden = true;
    jumpBtnEl.textContent = "↓ Jump to latest";
    jumpBtnEl.addEventListener("click", () => scrollToLatest(true));

    feedWrap.appendChild(feedEl);
    feedWrap.appendChild(jumpBtnEl);

    // Live working footer pulse
    liveFooterEl = doc.createElement("div");
    liveFooterEl.className = "agent-chat-live-footer";
    liveFooterEl.setAttribute("data-testid", "agent-chat-live-footer");
    liveFooterEl.hidden = true;
    const dot = doc.createElement("span");
    dot.className = "studio-dot busy";
    dot.setAttribute("aria-hidden", "true");
    liveFooterTextEl = doc.createElement("span");
    liveFooterTextEl.textContent = "Agent working…";
    liveFooterEl.appendChild(dot);
    liveFooterEl.appendChild(liveFooterTextEl);

    // Sticky bottom composer
    composerEl = doc.createElement("div"); // not a form, so password managers leave it alone
    composerEl.id = "agentChatComposer";
    composerEl.className = "agent-chat-composer";
    composerEl.setAttribute("role", "group");
    composerEl.setAttribute("aria-label", "Message composer");

    pinTrayEl = doc.createElement("div");
    pinTrayEl.id = "agentChatPinTray";
    pinTrayEl.className = "studio-pin-tray agent-chat-pin-tray";
    pinTrayEl.hidden = true;

    const routeRow = doc.createElement("div");
    routeRow.className = "agent-chat-route-row";

    routeChipEl = doc.createElement("button");
    routeChipEl.type = "button";
    routeChipEl.className = "agent-chat-route-chip";
    routeChipEl.setAttribute("data-testid", "agent-chat-route");
    routeChipEl.setAttribute("aria-haspopup", "listbox");
    routeChipEl.setAttribute("aria-expanded", "false");
    routeChipEl.textContent = "Brief & Notes";
    routeChipEl.addEventListener("click", () => {
      targetPopoverOpen = !targetPopoverOpen;
      renderTargetPopover();
    });

    targetPopoverEl = doc.createElement("div");
    targetPopoverEl.className = "agent-chat-target-popover";
    targetPopoverEl.setAttribute("data-testid", "agent-chat-target-popover");
    targetPopoverEl.setAttribute("role", "listbox");
    targetPopoverEl.hidden = true;

    routeRow.appendChild(routeChipEl);
    routeRow.appendChild(targetPopoverEl);

    const box = doc.createElement("div");
    box.className = "agent-chat-input-box";

    inputEl = doc.createElement("textarea");
    inputEl.id = "agentChatInput";
    inputEl.className = "agent-chat-input";
    inputEl.rows = 2;
    inputEl.setAttribute("data-testid", "agent-chat-input");
    inputEl.setAttribute("aria-label", "Message the AI agent");
    markAsPlainNote(inputEl);
    inputEl.placeholder = "Add instructions for the agent, or notes for your next CAD build…";
    inputEl.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        submitComposer();
      }
    });

    sendBtnEl = doc.createElement("button");
    sendBtnEl.type = "button";
    sendBtnEl.id = "btnAgentChatSend";
    sendBtnEl.className = "sm primary agent-chat-send-btn";
    sendBtnEl.setAttribute("data-testid", "agent-chat-send");
    sendBtnEl.textContent = "Send ↑";

    box.appendChild(inputEl);
    box.appendChild(sendBtnEl);

    composerEl.appendChild(pinTrayEl);
    composerEl.appendChild(routeRow);
    composerEl.appendChild(box);
    sendBtnEl.addEventListener("click", () => submitComposer());

    panelEl.appendChild(head);
    panelEl.appendChild(filterBar);
    panelEl.appendChild(pinnedGatesEl);
    panelEl.appendChild(feedWrap);
    panelEl.appendChild(liveFooterEl);
    panelEl.appendChild(composerEl);

    syncVerbosityUi();
    syncToggleUi();
    syncRouteUi();
    renderPinnedGates();
    renderFeed();
  }

  function syncVerbosityUi() {
    if (!verbosityToggleEl) return;
    verbosityToggleEl.textContent = compactMode ? "Compact" : "Verbose";
    verbosityToggleEl.dataset.verbosity = compactMode ? "compact" : "verbose";
    verbosityToggleEl.setAttribute("aria-pressed", String(!compactMode));
    verbosityToggleEl.title = compactMode
      ? "Compact view (hiding low-signal tool call details). Click for Verbose."
      : "Verbose view (showing all tool calls and raw args/results). Click for Compact.";
  }

  function syncFilterUi() {
    for (const fb of filterBtns) {
      const active = fb.dataset.filter === filterMode;
      fb.classList.toggle("active", active);
      fb.setAttribute("aria-selected", String(active));
    }
  }

  function computeCompositeBusy() {
    if (activeBusySources.length > 0) {
      const parts = activeBusySources
        .map((s) => {
          const lbl = String(s?.label || s?.source || "Agent").trim();
          const det = String(s?.detail || "").trim();
          return det ? `${lbl}: ${det}` : lbl;
        })
        .filter(Boolean);
      const leaseSuffix = hardwareLease && !hardwareLease.preempted && hardwareLease.label
        ? ` · 🔒 ${hardwareLease.label}`
        : "";
      return {
        busy: true,
        text: `${parts.join(" · ") || "Agent working…"}${leaseSuffix}`,
      };
    }
    if (liveBusy) {
      const leaseSuffix = hardwareLease && !hardwareLease.preempted && hardwareLease.label
        ? ` · 🔒 ${hardwareLease.label}`
        : "";
      return {
        busy: true,
        text: `${liveFooterText || "Agent working…"}${leaseSuffix}`,
      };
    }
    return { busy: false, text: "" };
  }

  function syncToggleUi() {
    const composite = computeCompositeBusy();
    if (panelEl) {
      panelEl.classList.toggle("open", isOpen);
      panelEl.hidden = !isOpen;
    }
    if (doc?.body) {
      doc.body.classList.toggle("agent-chat-open", isOpen);
    }
    if (toggleBtnEl) {
      toggleBtnEl.setAttribute("aria-expanded", String(isOpen));
      toggleBtnEl.classList.toggle("active", isOpen);
    }
    if (liveDotEl) {
      liveDotEl.classList.toggle("busy", composite.busy);
      liveDotEl.hidden = !composite.busy;
    }
    if (liveFooterEl) {
      liveFooterEl.hidden = !composite.busy;
      if (liveFooterTextEl) {
        liveFooterTextEl.textContent = composite.text || "Agent working…";
      }
    }
    if (unreadBadgeEl) {
      unreadBadgeEl.hidden = unreadCount <= 0 || isOpen;
      unreadBadgeEl.textContent = unreadCount > 99 ? "99+" : String(unreadCount);
    }
  }

  function syncJumpPill() {
    if (!jumpBtnEl) return;
    jumpBtnEl.hidden = !scrolledUp;
    if (scrolledUp) {
      jumpBtnEl.textContent = unseenWhileScrolled > 0
        ? `↓ Jump to latest (${unseenWhileScrolled} new)`
        : "↓ Jump to latest";
    }
  }

  function scrollToLatest(smooth = false) {
    if (!feedEl) return;
    scrolledUp = false;
    unseenWhileScrolled = 0;
    if (smooth && typeof feedEl.scrollTo === "function") {
      jumpingToLatest = true;
      if (jumpClearTimer) clearTimeout(jumpClearTimer);
      jumpClearTimer = setTimeout(() => {
        jumpingToLatest = false;
        jumpClearTimer = null;
        if (feedEl && !isNearScrollBottom(feedEl)) {
          feedEl.scrollTop = feedEl.scrollHeight;
        }
        syncJumpPill();
      }, 450);
      feedEl.scrollTo({ top: feedEl.scrollHeight, behavior: "smooth" });
    } else {
      jumpingToLatest = false;
      feedEl.scrollTop = feedEl.scrollHeight;
    }
    syncJumpPill();
  }

  function setOpen(open, { focusInput = false } = {}) {
    isOpen = Boolean(open);
    if (isOpen) {
      unreadCount = 0;
    }
    syncToggleUi();
    syncPins();
    syncRouteUi();
    if (isOpen) {
      if (!scrolledUp) scrollToLatest(false);
      if (focusInput && inputEl) {
        setTimeout(() => inputEl.focus?.(), 20);
      }
    }
  }

  function toggle() {
    setOpen(!isOpen, { focusInput: !isOpen });
  }

  function setLiveBusy(busy, statusText = "") {
    liveBusy = Boolean(busy);
    if (statusText) liveFooterText = String(statusText);
    else if (!liveBusy) liveFooterText = "";
    syncToggleUi();
  }

  function syncPins() {
    if (pinManager && pinTrayEl) {
      pinManager.renderPinChips(pinTrayEl, { emptyText: "", showClearAll: true });
    }
    syncRouteUi();
  }

  const URGENT_TARGET_KINDS = new Set([
    "cad_reply",
    "pipeline_gate",
    "extension_reply",
    "prescan_live_steer",
    "prescan_queue_steer",
    "prescan_steer",
    "cad_live_steer",
    "cad_queue_steer",
  ]);

  function targetMatches(a, b) {
    if (!a || !b) return false;
    return String(a.kind || "") === String(b.kind || "") && String(a.id || "") === String(b.id || "");
  }

  function keepManualMeshEditOverride(ctx) {
    return Boolean(
      manualTargetOverride
      && manualTargetOverride.kind === "mesh_edit"
      && ctx?.hasScanMesh
      && !activeTargets.some((t) => t.kind === "mesh_edit")
    );
  }

  function mergeTargetWithFallback(fallbackRoute, target, manual) {
    return {
      ...fallbackRoute,
      ...target,
      id: target.id ?? "",
      jobId: target.id ?? fallbackRoute.jobId,
      runId: target.id ?? fallbackRoute.runId,
      placeholder: target.placeholder || fallbackRoute.placeholder,
      manual: Boolean(manual),
    };
  }

  function getEffectiveTarget() {
    const ctx = getContext() || {};
    const fallbackRoute = resolveChatRoute({
      cadJob: ctx.cadJob,
      prescanSetup: ctx.prescanSetup,
      pipelineRun: ctx.pipelineRun,
      activeStage: ctx.activeStage,
      pinCount: pinManager ? pinManager.getPins().length : 0,
      hasScanMesh: Boolean(ctx.hasScanMesh),
      meshEditOpen: Boolean(ctx.meshEditOpen),
    });

    if (manualTargetOverride) {
      if (activeTargets.length > 0) {
        const liveMatch = activeTargets.find((t) => targetMatches(t, manualTargetOverride));
        if (liveMatch) {
          return mergeTargetWithFallback(fallbackRoute, liveMatch, true);
        }
        if (keepManualMeshEditOverride(ctx)) {
          return mergeTargetWithFallback(fallbackRoute, manualTargetOverride, true);
        }
        // Targeted run ended: clear stale manual override
        manualTargetOverride = null;
      } else if (keepManualMeshEditOverride(ctx)) {
        return mergeTargetWithFallback(fallbackRoute, manualTargetOverride, true);
      } else {
        manualTargetOverride = null;
      }
    }

    if (ctx.meshEditOpen && ctx.hasScanMesh) {
      const meTarget = activeTargets.find((t) => t.kind === "mesh_edit");
      if (meTarget) {
        return mergeTargetWithFallback(fallbackRoute, meTarget, false);
      }
      if (fallbackRoute.kind === "mesh_edit") {
        return {
          ...fallbackRoute,
          id: fallbackRoute.jobId || fallbackRoute.runId || "",
          accepts_text: true,
          manual: false,
        };
      }
    }

    if (activeTargets.length > 0) {
      const urgent = activeTargets.find(
        (t) => URGENT_TARGET_KINDS.has(t.kind) || (t.kind === "mesh_edit" && t.tone === "warn")
      );
      if (urgent) {
        return mergeTargetWithFallback(fallbackRoute, urgent, false);
      }
      const fbId = String(fallbackRoute.jobId || fallbackRoute.runId || "");
      const stageMatch = activeTargets.find(
        (t) => t.kind === fallbackRoute.kind && (!fbId || !t.id || String(t.id) === fbId)
      );
      if (stageMatch) {
        return mergeTargetWithFallback(fallbackRoute, stageMatch, false);
      }
    }

    return {
      ...fallbackRoute,
      id: fallbackRoute.jobId || fallbackRoute.runId || "",
      accepts_text: true,
      manual: false,
    };
  }

  function setTarget(targetOrNull) {
    if (!targetOrNull || typeof targetOrNull !== "object" || !targetOrNull.kind) {
      manualTargetOverride = null;
    } else {
      const matched = activeTargets.find((t) => targetMatches(t, targetOrNull));
      if (matched) {
        manualTargetOverride = { ...matched };
      } else {
        const kind = String(targetOrNull.kind);
        manualTargetOverride = {
          kind,
          id: targetOrNull.id ?? "",
          label: String(targetOrNull.label || (kind === "mesh_edit" ? "Edit Scan Mesh" : kind)),
          tone: String(targetOrNull.tone || (kind === "mesh_edit" ? "live" : "neutral")),
          placeholder: String(
            targetOrNull.placeholder
              || (kind === "mesh_edit" ? "Describe a direct mesh edit (cut, hole, smooth, remove)…" : "")
          ),
          accepts_text: targetOrNull.accepts_text !== false,
        };
      }
    }
    targetPopoverOpen = false;
    renderTargetPopover();
    const resolved = syncRouteUi();
    onTargetChange?.(resolved ? { kind: resolved.kind, id: resolved.id || "", label: resolved.label } : null);
    return resolved;
  }

  function renderTargetPopover() {
    if (!targetPopoverEl || !doc) return;
    if (routeChipEl) {
      routeChipEl.setAttribute("aria-expanded", String(targetPopoverOpen));
    }
    if (!targetPopoverOpen) {
      targetPopoverEl.hidden = true;
      targetPopoverEl.replaceChildren();
      return;
    }
    const current = getEffectiveTarget();
    const list = activeTargets.length > 0 ? activeTargets.slice() : [];
    if (!list.some((t) => targetMatches(t, current))) {
      list.unshift({
        kind: current.kind,
        id: current.id || "",
        label: current.label,
        tone: current.tone || "",
        placeholder: current.placeholder || "",
        accepts_text: current.accepts_text !== false,
      });
    }
    const frag = doc.createDocumentFragment();
    for (const t of list) {
      const btn = doc.createElement("button");
      btn.type = "button";
      const isSelected = targetMatches(t, current);
      btn.className = `agent-chat-target-opt${isSelected ? " active" : ""}`;
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(isSelected));
      btn.setAttribute("data-testid", `agent-chat-target-option-${t.kind}`);
      btn.dataset.targetKind = String(t.kind || "");
      btn.dataset.targetId = String(t.id || "");
      btn.textContent = String(t.label || t.kind);
      btn.addEventListener("click", () => {
        manualTargetOverride = { ...t };
        targetPopoverOpen = false;
        renderTargetPopover();
        syncRouteUi();
        onTargetChange?.({ kind: t.kind, id: t.id || "", label: t.label });
      });
      frag.appendChild(btn);
    }
    targetPopoverEl.replaceChildren(frag);
    targetPopoverEl.hidden = false;
  }

  function syncRouteUi() {
    const ctx = getContext() || {};
    const route = getEffectiveTarget();
    if (routeChipEl) {
      routeChipEl.textContent = route.label;
      routeChipEl.dataset.routeKind = route.kind;
      routeChipEl.dataset.targetId = String(route.id || "");
      routeChipEl.classList.toggle("is-manual-target", Boolean(route.manual));
      routeChipEl.title = activeTargets.length > 1
        ? "Click to choose which active agent or run receives your message"
        : `Sending to: ${route.label}`;
    }
    if (composerEl) {
      composerEl.classList.toggle("is-waiting", route.tone === "waiting");
      composerEl.classList.toggle("is-live-steer", route.tone === "live");
    }
    const acceptsText = route.accepts_text !== false;
    if (inputEl) {
      inputEl.placeholder = route.placeholder || "Message the active agent…";
      inputEl.disabled = !acceptsText;
    }
    if (sendBtnEl && !sendBtnEl.dataset.sending) {
      sendBtnEl.disabled = !acceptsText;
    }
    if (headerSubEl) {
      const modelTxt = ctx.modelLabel ? ` · ${ctx.modelLabel}` : "";
      const projTxt = ctx.projectName ? `${ctx.projectName}` : "Active project";
      headerSubEl.textContent = `${projTxt}${modelTxt}`;
    }
    if (targetPopoverOpen) renderTargetPopover();
    return route;
  }

  function renderMcpOrToolCard(ev) {
    const card = doc.createElement("article");
    const isMcp = ev.type === "mcp_call";
    const status = ev.status || (ev.ok === false ? "error" : "ok");
    card.className = `agent-chat-mcp-card${isMcp ? " is-mcp" : " is-tool"} status-${status}`;
    card.dataset.msgId = ev.id;
    card.setAttribute("data-testid", isMcp ? "chat-mcp-card" : "chat-tool-card");

    const cls = classifyChatEventServer(ev.tool, ev.server);
    const head = doc.createElement("div");
    head.className = "agent-chat-mcp-head";

    const left = doc.createElement("div");
    left.className = "agent-chat-mcp-title";
    const srvPill = doc.createElement("span");
    srvPill.className = `badge ${cls.badgeCls}`;
    srvPill.textContent = cls.server;
    const toolEl = doc.createElement("strong");
    toolEl.className = "agent-chat-mcp-tool";
    toolEl.textContent = String(ev.tool || "tool");
    left.appendChild(srvPill);
    left.appendChild(toolEl);

    const statusBadge = doc.createElement("span");
    const durStr = formatDurationMs(ev.duration_ms);
    if (status === "running") {
      statusBadge.className = "agent-chat-mcp-status is-running";
      statusBadge.textContent = durStr ? `Running ${durStr}` : "Running…";
    } else if (status === "error" || ev.ok === false) {
      statusBadge.className = "agent-chat-mcp-status is-error";
      statusBadge.textContent = durStr ? `✕ Failed ${durStr}` : "✕ Failed";
    } else {
      statusBadge.className = "agent-chat-mcp-status is-ok";
      statusBadge.textContent = durStr ? `✓ ${durStr}` : "✓ Done";
    }
    head.appendChild(left);
    head.appendChild(statusBadge);
    card.appendChild(head);

    if (ev.args_summary) {
      const argsEl = doc.createElement("div");
      argsEl.className = "agent-chat-mcp-args";
      argsEl.textContent = String(ev.args_summary);
      card.appendChild(argsEl);
    }

    if (ev.result_summary) {
      const outEl = doc.createElement("div");
      outEl.className = "agent-chat-mcp-outcome";
      outEl.textContent = String(ev.result_summary);
      card.appendChild(outEl);
    }

    if (ev.thumbnail_url) {
      const thumbBtn = doc.createElement("button");
      thumbBtn.type = "button";
      thumbBtn.className = "agent-chat-mcp-thumb";
      thumbBtn.title = `Open ${ev.tool || "preview"}`;
      const img = doc.createElement("img");
      img.src = ev.thumbnail_url;
      img.alt = String(ev.tool || "MCP preview");
      img.loading = "lazy";
      thumbBtn.appendChild(img);
      thumbBtn.addEventListener("click", () => {
        onOpenArtifact?.({ url: ev.thumbnail_url, name: String(ev.tool || "preview.png"), label: `${cls.server} · ${ev.tool}` });
      });
      card.appendChild(thumbBtn);
    }

    const argsTxt = formatDetailBlock(ev.args_detail);
    const resTxt = formatDetailBlock(ev.result_detail);
    if (!compactMode && (argsTxt || resTxt)) {
      const det = doc.createElement("details");
      det.className = "agent-chat-mcp-details";
      det.setAttribute("data-testid", "chat-mcp-details");
      const sum = doc.createElement("summary");
      sum.textContent = "Args & Result";
      const pre = doc.createElement("pre");
      const sections = [];
      if (argsTxt) sections.push(`Args:\n${argsTxt}`);
      if (resTxt) sections.push(`Result:\n${resTxt}`);
      pre.textContent = sections.join("\n\n");
      det.appendChild(sum);
      det.appendChild(pre);
      card.appendChild(det);
    }
    return card;
  }

  function updateGateInCollections(gateId, patch) {
    if (!gateId) return;
    for (let i = 0; i < events.length; i += 1) {
      const ev = events[i];
      if (ev?.type === "gate" && ev.gate?.gate_id === gateId) {
        events[i] = { ...ev, gate: { ...ev.gate, ...patch } };
      }
    }
    for (let i = 0; i < pendingGates.length; i += 1) {
      const g = pendingGates[i];
      if (g?.gate_id === gateId) {
        pendingGates[i] = { ...g, ...patch };
      }
    }
  }

  function normalizePendingGate(raw) {
    if (!raw || typeof raw !== "object") return null;
    const g = raw.gate && typeof raw.gate === "object"
      ? { ...raw.gate, _event_id: raw.id || raw.gate._event_id || "" }
      : { ...raw };
    if (!g.gate_id) return null;
    return g;
  }

  function syncGateIntoPending(ev) {
    if (!ev || ev.type !== "gate" || !ev.gate?.gate_id) return;
    const gate = ev.gate;
    const gid = gate.gate_id;
    const st = String(gate.status || "pending").toLowerCase();
    const idx = pendingGates.findIndex((g) => g?.gate_id === gid);
    if (st === "resolved" || st === "expired") {
      if (idx >= 0) pendingGates.splice(idx, 1);
      resolvingGates.delete(gid);
      gateErrors.delete(gid);
    } else if (idx >= 0) {
      pendingGates[idx] = { ...pendingGates[idx], ...gate };
    } else {
      pendingGates.push({ ...gate });
    }
  }

  async function actOnGate(gate, action, note = "") {
    const gateId = String(gate?.gate_id || "");
    if (!gateId || !action?.id) return null;
    if (resolvingGates.has(gateId)) return null;
    const curStatus = String(gate.status || "pending").toLowerCase();
    if (curStatus === "resolved" || curStatus === "expired") return null;

    resolvingGates.set(gateId, action.id);
    gateErrors.delete(gateId);
    updateGateInCollections(gateId, { status: "resolving" });
    renderPinnedGates();
    renderFeed();

    try {
      const res = typeof onActGate === "function"
        ? await onActGate({ gateId, actionId: action.id, note: String(note || ""), gate })
        : { ok: false, error: "Gate handler unavailable" };

      if (res && (res.ok || res.already_resolved)) {
        resolvingGates.delete(gateId);
        gateErrors.delete(gateId);
        const resolvedGatePatch = {
          ...(res.event?.gate || {}),
          status: "resolved",
          resolved_action: res.event?.gate?.resolved_action || action.id,
          resolved_label: res.event?.gate?.resolved_label || action.label || action.id,
          resolved_at: res.event?.gate?.resolved_at || Math.floor(Date.now() / 1000),
        };
        if (res.event && typeof res.event === "object") {
          upsertEvent({
            ...res.event,
            gate: res.event.gate ? { ...res.event.gate, ...resolvedGatePatch } : resolvedGatePatch,
          }, { markUnread: false, render: false });
        }
        updateGateInCollections(gateId, resolvedGatePatch);
        pendingGates = pendingGates.filter((g) => g?.gate_id !== gateId);
        renderPinnedGates();
        renderFeed();
        syncRouteUi();
        return res;
      }

      const errMsg = String(res?.error || "Action failed — please retry.");
      resolvingGates.delete(gateId);
      gateErrors.set(gateId, errMsg);
      updateGateInCollections(gateId, { status: "pending" });
      renderPinnedGates();
      renderFeed();
      return res || { ok: false, error: errMsg };
    } catch (err) {
      const errMsg = String(err?.message || err || "Action failed — please retry.");
      resolvingGates.delete(gateId);
      gateErrors.set(gateId, errMsg);
      updateGateInCollections(gateId, { status: "pending" });
      renderPinnedGates();
      renderFeed();
      return { ok: false, error: errMsg };
    }
  }

  function renderPinnedGates() {
    if (!pinnedGatesEl || !doc) return;
    const active = pendingGates.filter((g) => {
      if (!g?.gate_id) return false;
      const st = String(g.status || "pending").toLowerCase();
      return st !== "resolved" && st !== "expired";
    });
    if (!active.length) {
      pinnedGatesEl.hidden = true;
      pinnedGatesEl.replaceChildren();
      return;
    }
    pinnedGatesEl.hidden = false;
    const frag = doc.createDocumentFragment();
    const head = doc.createElement("div");
    head.className = "agent-chat-pinned-gates-head";
    head.textContent = `Action Needed (${active.length})`;
    frag.appendChild(head);

    for (const gate of active) {
      const gid = gate.gate_id;
      const isResolving = resolvingGates.has(gid) || String(gate.status || "").toLowerCase() === "resolving";
      const activeActionId = resolvingGates.get(gid) || "";

      const item = doc.createElement("div");
      item.className = `agent-chat-pinned-gate-item${gate.blocking ? " is-blocking" : ""}`;
      item.setAttribute("data-testid", `pinned-gate-${gid}`);
      item.dataset.gateId = gid;

      const title = doc.createElement("div");
      title.className = "agent-chat-pinned-gate-title";
      title.textContent = String(gate.title || "Action required");
      item.appendChild(title);

      if (gate.detail) {
        const det = doc.createElement("div");
        det.className = "agent-chat-pinned-gate-detail";
        det.textContent = String(gate.detail);
        item.appendChild(det);
      }

      const row = doc.createElement("div");
      row.className = "agent-chat-pinned-gate-actions";
      if (gate.inspect_target) {
        const insp = doc.createElement("button");
        insp.type = "button";
        insp.className = "sm ghost";
        insp.setAttribute("data-testid", "pinned-gate-inspect");
        insp.dataset.gateId = gid;
        insp.textContent = "Inspect";
        insp.addEventListener("click", () => {
          onQuickAction?.({ id: "inspect_gate", inspect_target: gate.inspect_target, gate_id: gid, gate });
        });
        row.appendChild(insp);
      }
      const actions = Array.isArray(gate.actions) ? gate.actions : [];
      for (const act of actions) {
        const b = doc.createElement("button");
        b.type = "button";
        b.className = `sm ${act.cls || "primary"}`;
        b.setAttribute("data-testid", `pinned-gate-action-${act.id}`);
        b.dataset.gateId = gid;
        b.dataset.gateActionId = String(act.id || "");
        b.disabled = isResolving;
        b.textContent = isResolving && (!activeActionId || activeActionId === act.id)
          ? "Resolving…"
          : String(act.label || act.id);
        b.addEventListener("click", () => actOnGate(gate, act));
        row.appendChild(b);
      }
      item.appendChild(row);

      const err = gateErrors.get(gid);
      if (err) {
        const errEl = doc.createElement("div");
        errEl.className = "agent-chat-gate-error";
        errEl.setAttribute("data-testid", "chat-gate-error");
        errEl.textContent = err;
        item.appendChild(errEl);
      }

      frag.appendChild(item);
    }
    pinnedGatesEl.replaceChildren(frag);
  }

  function renderGateCard(ev) {
    const gate = ev.gate || {};
    const gid = String(gate.gate_id || ev.id || "");
    const rawStatus = String(gate.status || "pending").toLowerCase();
    const isResolving = resolvingGates.has(gid) || rawStatus === "resolving";
    const status = isResolving ? "resolving" : rawStatus;
    const activeActionId = resolvingGates.get(gid) || "";

    const card = doc.createElement("article");
    card.className = `agent-chat-gate-card status-${status}${gate.blocking ? " is-blocking" : ""}`;
    card.dataset.msgId = ev.id;
    card.dataset.gateId = gid;
    card.setAttribute("data-testid", "chat-gate-card");

    const head = doc.createElement("div");
    head.className = "agent-chat-gate-head";
    const badge = doc.createElement("span");
    badge.className = `badge ${status === "resolved" ? "b-pass" : (status === "expired" ? "b-muted" : "b-warn")}`;
    badge.textContent = status === "resolved"
      ? "Resolved"
      : (status === "expired" ? "Expired" : (status === "resolving" ? "Resolving…" : "Action Needed"));
    const title = doc.createElement("strong");
    title.className = "agent-chat-gate-title";
    title.textContent = String(gate.title || ev.text || "Action required");
    head.appendChild(badge);
    head.appendChild(title);
    card.appendChild(head);

    const detailTxt = String(gate.detail || (ev.text && ev.text !== gate.title ? ev.text : "") || "").trim();
    if (detailTxt) {
      const body = doc.createElement("div");
      body.className = "agent-chat-gate-detail";
      renderSafeMarkdownBlocks(doc, body, detailTxt);
      card.appendChild(body);
    }

    if (status === "resolved") {
      const chip = doc.createElement("div");
      chip.className = "agent-chat-gate-resolved-chip";
      chip.setAttribute("data-testid", "chat-gate-resolved-chip");
      const label = String(gate.resolved_label || gate.resolved_action || "Resolved");
      chip.textContent = `✓ ${label} · ${formatTimeHHMM(gate.resolved_at)}`;
      card.appendChild(chip);
    } else if (status === "expired") {
      const chip = doc.createElement("div");
      chip.className = "agent-chat-gate-expired-chip";
      chip.setAttribute("data-testid", "chat-gate-expired-chip");
      chip.textContent = "Expired";
      card.appendChild(chip);
    } else {
      const actRow = doc.createElement("div");
      actRow.className = "agent-chat-actions agent-chat-gate-actions";
      if (gate.inspect_target) {
        const insp = doc.createElement("button");
        insp.type = "button";
        insp.className = "sm ghost";
        insp.setAttribute("data-testid", "chat-gate-inspect-btn");
        insp.textContent = "Inspect";
        insp.addEventListener("click", () => {
          onQuickAction?.({ id: "inspect_gate", inspect_target: gate.inspect_target, gate_id: gid, gate });
        });
        actRow.appendChild(insp);
      }
      const actions = Array.isArray(gate.actions) ? gate.actions : [];
      for (const act of actions) {
        const b = doc.createElement("button");
        b.type = "button";
        b.className = `sm ${act.cls || "primary"}`;
        b.setAttribute("data-testid", `chat-gate-action-${act.id}`);
        b.dataset.gateId = gid;
        b.dataset.gateActionId = String(act.id || "");
        b.disabled = isResolving;
        b.textContent = isResolving && (!activeActionId || activeActionId === act.id)
          ? "Resolving…"
          : String(act.label || act.id);
        b.addEventListener("click", () => actOnGate(gate, act));
        actRow.appendChild(b);
      }
      card.appendChild(actRow);
    }

    const err = gateErrors.get(gid);
    if (err && status !== "resolved") {
      const errEl = doc.createElement("div");
      errEl.className = "agent-chat-gate-error";
      errEl.setAttribute("data-testid", "chat-gate-error");
      errEl.textContent = err;
      card.appendChild(errEl);
    }

    return card;
  }

  function renderBurstPill(burst) {
    const det = doc.createElement("details");
    det.className = "agent-chat-tool-steps";
    det.setAttribute("data-testid", "chat-tool-burst");
    const sum = doc.createElement("summary");
    const dur = formatDurationMs(burst.totalDurationMs);
    sum.textContent = dur ? `${burst.label} · ${dur}` : burst.label;
    const list = doc.createElement("ul");
    for (const item of burst.items) {
      const li = doc.createElement("li");
      const bits = [item.tool, item.args_summary, item.result_summary].filter(Boolean);
      li.textContent = bits.join(" · ");
      list.appendChild(li);
    }
    det.appendChild(sum);
    det.appendChild(list);
    return det;
  }

  function renderStageDivider(ev) {
    const div = doc.createElement("div");
    div.className = "agent-chat-stage-divider";
    div.setAttribute("data-testid", "chat-stage-divider");
    const span = doc.createElement("span");
    span.textContent = String(ev.label || ev.stage || "Stage");
    div.appendChild(span);
    return div;
  }

  function renderEventNode(ev) {
    if (ev.type === "milestone") return renderStageDivider(ev);
    if (ev.type === "gate") return renderGateCard(ev);
    if (ev.type === "tool_burst") return renderBurstPill(ev);
    if (ev.type === "mcp_call" || ev.type === "tool_call") return renderMcpOrToolCard(ev);

    const isUser = ev.type === "user" || ev.type === "run_brief";
    const row = doc.createElement("article");
    row.className = `agent-chat-msg ${isUser ? "is-user" : "is-agent"}${ev.tone ? ` tone-${ev.tone}` : ""}`;
    row.dataset.msgId = ev.id;
    row.setAttribute("data-testid", ev.type === "run_brief" ? "chat-run-brief" : `chat-msg-${isUser ? "user" : "assistant"}`);
    if (ev.type === "run_brief") row.classList.add("is-brief");

    const meta = doc.createElement("div");
    meta.className = "agent-chat-msg-meta";
    const sender = doc.createElement("span");
    sender.className = "agent-chat-sender";
    sender.textContent = ev.sender || (isUser ? "You" : "CAD Agent");
    const ts = doc.createElement("time");
    ts.className = "agent-chat-time";
    ts.textContent = ev.timeLabel || (ev.ts ? new Date(Number(ev.ts) * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "");
    meta.appendChild(sender);
    meta.appendChild(ts);
    row.appendChild(meta);

    if (Array.isArray(ev.pins) && ev.pins.length) {
      const pinsRow = doc.createElement("div");
      pinsRow.className = "agent-chat-msg-pins";
      for (const p of ev.pins) {
        const pill = doc.createElement("span");
        pill.className = "badge b-warn";
        pill.textContent = `#${p.seq} ${p.face_label || p.faceLabel || ""}${p.note ? `: ${p.note.slice(0, 40)}` : ""}`;
        pinsRow.appendChild(pill);
      }
      row.appendChild(pinsRow);
    }

    if (ev.text) {
      const body = doc.createElement("div");
      body.className = "agent-chat-msg-body";
      renderSafeMarkdownBlocks(doc, body, ev.text);
      row.appendChild(body);
    }

    if (Array.isArray(ev.toolSteps) && ev.toolSteps.length) {
      const det = doc.createElement("details");
      det.className = "agent-chat-tool-steps";
      det.setAttribute("data-testid", "chat-tool-steps");
      const sum = doc.createElement("summary");
      sum.textContent = `Tool steps (${ev.toolSteps.length})`;
      const list = doc.createElement("ul");
      for (const step of ev.toolSteps) {
        const li = doc.createElement("li");
        li.textContent = step;
        list.appendChild(li);
      }
      det.appendChild(sum);
      det.appendChild(list);
      row.appendChild(det);
    }

    if (Array.isArray(ev.artifacts) && ev.artifacts.length) {
      const artRow = doc.createElement("div");
      artRow.className = "agent-chat-artifacts";
      for (const art of ev.artifacts) {
        if (!art?.url) continue;
        const isImg = /\.(png|jpe?g|webp|svg)(\?|$)/i.test(art.name || art.url);
        const btn = doc.createElement("button");
        btn.type = "button";
        btn.className = isImg ? "agent-chat-thumb-btn" : "sm ghost";
        btn.title = art.label || art.name || "Open artifact";
        if (isImg) {
          const img = doc.createElement("img");
          img.src = art.url;
          img.alt = art.label || art.name || "Render preview";
          img.loading = "lazy";
          const cap = doc.createElement("span");
          cap.textContent = art.label || art.name || "Preview";
          btn.appendChild(img);
          btn.appendChild(cap);
        } else {
          btn.textContent = `📄 ${art.label || art.name}`;
        }
        btn.addEventListener("click", () => onOpenArtifact?.(art));
        artRow.appendChild(btn);
      }
      row.appendChild(artRow);
    }

    if (ev.delivery_state === "failed") {
      const retryRow = doc.createElement("div");
      retryRow.className = "agent-chat-delivery-tag is-failed";
      retryRow.setAttribute("data-testid", "chat-delivery-tag");
      const retryBtn = doc.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "sm ghost agent-chat-retry-btn";
      retryBtn.setAttribute("data-testid", "chat-retry-send-btn");
      retryBtn.textContent = "✕ Failed — Retry";
      if (ev.delivery_tag) retryBtn.title = String(ev.delivery_tag);
      retryBtn.addEventListener("click", () => retryFailedMessage(ev));
      retryRow.appendChild(retryBtn);
      row.appendChild(retryRow);
    } else if (ev.delivery_tag) {
      const tag = doc.createElement("div");
      tag.className = "agent-chat-delivery-tag";
      tag.setAttribute("data-testid", "chat-delivery-tag");
      tag.textContent = String(ev.delivery_tag);
      row.appendChild(tag);
    }

    if (Array.isArray(ev.actions) && ev.actions.length) {
      const actRow = doc.createElement("div");
      actRow.className = "agent-chat-actions";
      for (const act of ev.actions) {
        const b = doc.createElement("button");
        b.type = "button";
        b.className = `sm ${act.cls || "ghost"}`;
        b.textContent = act.label;
        b.addEventListener("click", () => onQuickAction?.(act));
        actRow.appendChild(b);
      }
      row.appendChild(actRow);
    }
    return row;
  }

  function renderFeed() {
    if (!feedEl || !doc) return;
    const wasNearBottom = !scrolledUp && isNearScrollBottom(feedEl);
    const hiddenEarlier = [];
    const visibleAfterClear = [];
    for (const ev of events) {
      if (isEventHiddenByClear(ev)) hiddenEarlier.push(ev);
      else visibleAfterClear.push(ev);
    }
    const sourceFiltered = filterChatEvents(visibleAfterClear, filterMode);
    const verbosityFiltered = compactMode
      ? sourceFiltered.filter((ev) => !isLowSignalToolCall(ev))
      : sourceFiltered;
    const grouped = groupReadOnlyBursts(verbosityFiltered);

    const frag = doc.createDocumentFragment();
    if (hiddenEarlier.length > 0) {
      const showBtn = doc.createElement("button");
      showBtn.type = "button";
      showBtn.className = "sm ghost agent-chat-show-earlier-btn";
      showBtn.setAttribute("data-testid", "agent-chat-show-earlier");
      showBtn.textContent = `+ Show earlier (${hiddenEarlier.length})`;
      showBtn.addEventListener("click", () => showEarlier());
      frag.appendChild(showBtn);
    }

    if (!grouped.length) {
      const empty = doc.createElement("div");
      empty.className = "agent-chat-empty";
      const h = doc.createElement("strong");
      h.textContent = visibleAfterClear.length
        ? "No items match this filter"
        : (hiddenEarlier.length ? "View cleared" : "Live Agent Conversation & MCP Stream");
      const p = doc.createElement("p");
      p.textContent = visibleAfterClear.length
        ? "Switch back to All or Verbose to inspect every tool call, MCP result, and message."
        : (hiddenEarlier.length
          ? "Click Show earlier above to restore hidden history, or wait for new live events."
          : "Every agent update, OrbitScan MCP / MeshKit / SolidCraft call, photo thumbnail, and steering message appears here live. Message the agent at any time below.");
      empty.appendChild(h);
      empty.appendChild(p);
      frag.appendChild(empty);
      feedEl.replaceChildren(frag);
      return;
    }

    for (const item of grouped) {
      frag.appendChild(renderEventNode(item));
    }
    feedEl.replaceChildren(frag);
    if (wasNearBottom) {
      scrollToLatest(false);
    } else {
      syncJumpPill();
    }
  }

  function rebuildEventIndex() {
    eventIndexById.clear();
    events.forEach((it, i) => eventIndexById.set(it.id, i));
  }

  function upsertEvent(rawEv, { markUnread = true, render = true } = {}) {
    if (!rawEv || typeof rawEv !== "object") return null;
    const id = String(rawEv.id || "").trim() || `cmsg_${Date.now()}_${msgSeq++}`;
    if (rawEv.seq != null && Number.isFinite(Number(rawEv.seq))) {
      latestSeq = Math.max(latestSeq, Number(rawEv.seq));
    }
    const existingIdx = eventIndexById.get(id);
    if (existingIdx !== undefined && events[existingIdx]) {
      const prev = events[existingIdx];
      const next = { ...prev, ...rawEv, id };
      events[existingIdx] = next;
      if (next.type === "gate") syncGateIntoPending(next);
      if (render) {
        renderPinnedGates();
        renderFeed();
      }
      return next;
    }
    const ev = { ...rawEv, id };
    if (!ev.timeLabel && !ev.ts) {
      ev.timeLabel = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    }
    events.push(ev);
    if (ev.type === "gate") syncGateIntoPending(ev);
    if (events.length > MAX_CHAT_EVENTS) {
      const drop = events.length - MAX_CHAT_EVENTS;
      events.splice(0, drop);
      rebuildEventIndex();
    } else {
      eventIndexById.set(id, events.length - 1);
    }
    const isUser = ev.type === "user";
    const hiddenByClear = isEventHiddenByClear(ev);
    if (!hiddenByClear && markUnread && (!isUser || ev.type === "run_brief") && !isOpen) {
      unreadCount += 1;
    }
    if (!hiddenByClear && isOpen && scrolledUp && !isUser) {
      unseenWhileScrolled += 1;
    }
    if (render) {
      renderPinnedGates();
      renderFeed();
      syncToggleUi();
    }
    return ev;
  }

  function addMessage({
    id = null,
    dedupeKey = null,
    role = "assistant",
    sender = "",
    text = "",
    tone = "",
    toolSteps = [],
    artifacts = [],
    pins = [],
    actions = [],
    delivery_tag = "",
    timeLabel = null,
    markUnread = true,
    kind = "",
  } = {}) {
    const evId = dedupeKey || id || `cmsg_${Date.now()}_${msgSeq++}`;
    if (dedupeKey && eventIndexById.has(dedupeKey)) {
      return null;
    }
    const type = kind === "run_brief" ? "run_brief" : (role === "user" ? "user" : "assistant");
    return upsertEvent({
      id: evId,
      type,
      sender: sender || (role === "user" ? "You" : "CAD Agent"),
      text: String(text || ""),
      tone,
      toolSteps: Array.isArray(toolSteps) ? toolSteps : [],
      artifacts: Array.isArray(artifacts) ? artifacts : [],
      pins: Array.isArray(pins) ? pins : [],
      actions: Array.isArray(actions) ? actions : [],
      delivery_tag,
      timeLabel: timeLabel ?? new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
    }, { markUnread, render: true });
  }

  function updateMessage(id, patch = {}) {
    if (!id || !eventIndexById.has(id)) return null;
    return upsertEvent({ id, ...patch }, { markUnread: false, render: true });
  }

  /** Follow the open project. `force` also empties the chat when the same project was started over. */
  function setSession(sessionId, { force = false } = {}) {
    if (!force && sessionId === currentSessionId) return;
    currentSessionId = sessionId || null;
    events = [];
    eventIndexById.clear();
    latestSeq = 0;
    pendingGates = [];
    resolvingGates.clear();
    gateErrors.clear();
    activeTargets = [];
    manualTargetOverride = null;
    targetPopoverOpen = false;
    activeBusySources = [];
    hardwareLease = null;
    retryPayloadsByMsgId.clear();
    unreadCount = 0;
    unseenWhileScrolled = 0;
    scrolledUp = false;
    if (force) {
      hiddenBeforeSeq = 0;
      hiddenEventIds = new Set();
      saveClearWatermark();
    } else {
      loadClearWatermark();
    }
    renderPinnedGates();
    renderTargetPopover();
    renderFeed();
    syncPins();
    syncToggleUi();
  }

  function setActivityState({
    active_targets,
    active_busy_sources,
    pending_gates,
    hardware_lease,
  } = {}) {
    let targetCleared = false;
    if (active_targets !== undefined) {
      activeTargets = Array.isArray(active_targets) ? active_targets.filter(Boolean).map((t) => ({ ...t })) : [];
      if (
        manualTargetOverride
        && activeTargets.length > 0
        && !activeTargets.some((t) => targetMatches(t, manualTargetOverride))
        && !keepManualMeshEditOverride(getContext())
      ) {
        manualTargetOverride = null;
        targetCleared = true;
      }
    }
    if (active_busy_sources !== undefined) {
      activeBusySources = Array.isArray(active_busy_sources) ? active_busy_sources.filter(Boolean).map((s) => ({ ...s })) : [];
      if (activeBusySources.length === 0) {
        const ctx = getContext() || {};
        if (!isCadJobActive(ctx.cadJob) && !isPrescanSetupActive(ctx.prescanSetup)) {
          liveBusy = false;
          liveFooterText = "";
        }
      }
    }
    if (pending_gates !== undefined) {
      const nextGates = Array.isArray(pending_gates)
        ? pending_gates.map(normalizePendingGate).filter(Boolean)
        : [];
      pendingGates = nextGates.map((g) => {
        if (resolvingGates.has(g.gate_id)) return { ...g, status: "resolving" };
        return { ...g };
      });
    }
    if (hardware_lease !== undefined) {
      hardwareLease = hardware_lease && typeof hardware_lease === "object" && !hardware_lease.preempted
        ? { ...hardware_lease }
        : null;
    }
    renderPinnedGates();
    syncToggleUi();
    const resolved = syncRouteUi();
    if (targetCleared) {
      onTargetChange?.(resolved ? { kind: resolved.kind, id: resolved.id || "", label: resolved.label } : null);
    }
  }

  function upsertProjectEvent(event) {
    if (!event || typeof event !== "object") return null;
    const saved = upsertEvent(event, { markUnread: event.type !== "user", render: false });
    // Keep backend-sequenced events ordered chronologically when out-of-order WS events arrive
    if (event.seq != null && Number.isFinite(Number(event.seq)) && events.length > 1) {
      const hasSeqs = events.every((e) => e.seq != null && Number.isFinite(Number(e.seq)));
      if (hasSeqs) {
        events.sort((a, b) => Number(a.seq) - Number(b.seq));
        rebuildEventIndex();
      }
    }
    renderPinnedGates();
    renderFeed();
    syncToggleUi();
    return saved;
  }

  function syncFromProjectChat({
    events: incomingEvents,
    latest_seq,
    pending_gates,
    active_targets,
    active_busy_sources,
    hardware_lease,
  } = {}) {
    if (latest_seq != null && Number.isFinite(Number(latest_seq))) {
      latestSeq = Math.max(latestSeq, Number(latest_seq));
    }
    if (Array.isArray(incomingEvents)) {
      for (const rawEv of incomingEvents) {
        if (!rawEv || typeof rawEv !== "object") continue;
        upsertEvent(rawEv, { markUnread: false, render: false });
      }
      if (events.length > 1 && events.every((e) => e.seq != null && Number.isFinite(Number(e.seq)))) {
        events.sort((a, b) => Number(a.seq) - Number(b.seq));
        rebuildEventIndex();
      }
    }
    setActivityState({
      active_targets,
      active_busy_sources,
      pending_gates,
      hardware_lease,
    });
    renderFeed();
  }

  /** Show what a run was started with (settings + notes). */
  function announceRunBrief({ label = "Run", settings = [], notes = "", runKey = "" } = {}) {
    const text = String(notes || "").trim();
    if (!text) return null;
    const line = settings.filter(Boolean).join(" · ");
    return addMessage({
      dedupeKey: `brief:${label}:${runKey}:${line}:${text}`,
      role: "user",
      sender: `Run brief · ${label}`,
      kind: "run_brief",
      text: [line, text].filter(Boolean).join("\n\n"),
      markUnread: true,
    });
  }

  function syncFromCadJob(job) {
    if (!job?.id) {
      if (!isPrescanSetupActive(getContext()?.prescanSetup)) {
        setLiveBusy(false);
      }
      syncRouteUi();
      return;
    }
    const st = String(job.status || "").toLowerCase();
    const active = isCadJobActive(job);
    const liveHint = job.latest_activity || (job.latest_tool ? `Running ${job.latest_tool}` : `Stage: ${job.stage || "rebuild"}`);
    if (active) {
      setLiveBusy(true, `Agent working… · ${liveHint}`);
    } else if (!isPrescanSetupActive(getContext()?.prescanSetup)) {
      setLiveBusy(false);
    }

    const sourceEvents = Array.isArray(job.chat_events) && job.chat_events.length
      ? job.chat_events
      : deriveChatEventsFromLegacyLog(job);

    let changed = false;
    for (const rawEv of sourceEvents) {
      if (!rawEv || typeof rawEv !== "object") continue;
      const evId = String(rawEv.id || "");
      if (!evId) continue;
      const had = eventIndexById.has(evId);
      const prevSig = had ? JSON.stringify(events[eventIndexById.get(evId)]) : "";
      const next = upsertEvent(rawEv, { markUnread: !had && rawEv.type !== "user", render: false });
      if (!had || JSON.stringify(next) !== prevSig) {
        changed = true;
      }
    }

    if (st === "waiting_input" && job.pending_question) {
      const qId = `cad:${job.id}:q:${String(job.pending_question).slice(0, 120)}`;
      if (!eventIndexById.has(qId)) {
        upsertEvent({
          id: qId,
          type: "assistant",
          sender: "CAD Agent",
          tone: "warn",
          text: job.pending_question,
          timeLabel: new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
        }, { markUnread: true, render: false });
        changed = true;
      }
    } else if (st === "failed" && !sourceEvents.some((e) => e.id === `cad_fail_${job.id}`)) {
      const fId = `cad_fail_${job.id}`;
      if (!eventIndexById.has(fId)) {
        upsertEvent({
          id: fId,
          type: "assistant",
          sender: "CAD Agent",
          tone: "warn",
          text: `CAD run stopped: ${job.error || job.failure_guidance?.headline || "Review findings and refine."}`,
          timeLabel: new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
        }, { markUnread: true, render: false });
        changed = true;
      }
    }

    if (changed) {
      renderFeed();
    }
    syncToggleUi();
    syncRouteUi();
  }

  function syncFromPrescanSetup(ps) {
    const st = String(ps?.status || "idle").toLowerCase();
    if (!ps || st === "idle") {
      if (!isCadJobActive(getContext()?.cadJob)) {
        setLiveBusy(false);
      }
      syncRouteUi();
      return;
    }
    const active = isPrescanSetupActive(ps);
    if (active) {
      setLiveBusy(true, ps.latest_activity || ps.message || "AI Pre-Scan Setup running…");
    } else if (!isCadJobActive(getContext()?.cadJob)) {
      setLiveBusy(false);
    }

    const sourceEvents = Array.isArray(ps.chat_events) ? ps.chat_events : [];
    let changed = false;
    if (sourceEvents.length) {
      for (const rawEv of sourceEvents) {
        if (!rawEv || typeof rawEv !== "object") continue;
        const evId = String(rawEv.id || "");
        if (!evId) continue;
        const had = eventIndexById.has(evId);
        const prevSig = had ? JSON.stringify(events[eventIndexById.get(evId)]) : "";
        const next = upsertEvent(rawEv, { markUnread: !had && rawEv.type !== "user", render: false });
        if (!had || JSON.stringify(next) !== prevSig) {
          changed = true;
        }
      }
    } else {
      const fbText = String(ps.agent_summary || ps.error || ps.message || "").trim();
      if (fbText) {
        const fbId = `ps_fallback_${ps.run_id || "run"}_${st}`;
        const prevSig = eventIndexById.has(fbId) ? JSON.stringify(events[eventIndexById.get(fbId)]) : "";
        const tone = st === "failed" || st === "cancelled" || st === "awaiting_part_removal"
          ? "warn"
          : (st === "ready" || st === "completed" ? "ok" : "");
        const next = upsertEvent({
          id: fbId,
          type: "assistant",
          sender: "Pre-Scan Agent",
          tone,
          text: fbText,
          timeLabel: new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }),
        }, { markUnread: !prevSig, render: false });
        if (JSON.stringify(next) !== prevSig) {
          changed = true;
        }
      }
    }

    if (changed) {
      renderFeed();
    }
    syncToggleUi();
    syncRouteUi();
  }

  function syncFromPipelineRun(run) {
    const runId = run?.run_id || run?.id || "";
    if (!runId) {
      syncRouteUi();
      return;
    }
    const st = String(run.status || "").toLowerCase();
    const stepResults = Array.isArray(run.step_results) ? run.step_results : [];
    if (st === "waiting_input") {
      const pausedIdx = Number.isInteger(run.paused_step_index)
        ? run.paused_step_index
        : stepResults.findIndex((s) => String(s?.status || "").toLowerCase() === "waiting_input");
      const pausedStep = pausedIdx >= 0 ? stepResults[pausedIdx] : null;
      const parts = [];
      if (Array.isArray(pausedStep?.open_questions) && pausedStep.open_questions.length) {
        const qs = pausedStep.open_questions.map((x) => String(x || "").trim()).filter(Boolean);
        if (qs.length) parts.push(qs.join(" "));
      }
      if (Array.isArray(pausedStep?.failures) && pausedStep.failures.length) {
        parts.push(`Failures: ${pausedStep.failures.join("; ")}`);
      }
      if (!parts.length && Array.isArray(pausedStep?.warnings) && pausedStep.warnings.length) {
        parts.push(`Warnings: ${pausedStep.warnings.join("; ")}`);
      }
      const fallbackPrompt = run.pending_question || run.waiting_prompt || pausedStep?.message || "";
      if (fallbackPrompt && !parts.some((p) => p.includes(String(fallbackPrompt)))) {
        parts.push(String(fallbackPrompt));
      }
      const stepLabel = pausedStep
        ? `Step ${pausedIdx + 1} (${pausedStep.label || pausedStep.extension_id || pausedStep.step_id || "extension"}): `
        : "";
      const q = parts.length
        ? `${stepLabel}${parts.join(" — ")}`
        : `${stepLabel}An extension step needs your approval to continue.`;
      addMessage({
        dedupeKey: `pipe:${runId}:wait:${pausedIdx}:${q}`,
        role: "assistant",
        sender: "Extensions Pipeline",
        tone: "warn",
        text: q,
        actions: [
          { id: "pipe_approve", label: "✓ Approve & Continue", cls: "emerald", runId },
          { id: "pipe_reject", label: "✕ Reject & Halt", cls: "danger", runId },
        ],
      });
    } else if (st === "completed" || st === "failed") {
      const stepsSource = stepResults.length ? stepResults : (Array.isArray(run.steps) ? run.steps : []);
      const stepSummaries = stepsSource
        .map((s) => `${s.label || s.extension_id || s.step_id || "Step"}: ${s.status || "done"}`);
      addMessage({
        dedupeKey: `pipe:${runId}:done:${st}`,
        role: "assistant",
        sender: "Extensions Pipeline",
        tone: st === "completed" ? "ok" : "warn",
        text: `Pipeline "${run.pipeline_name || runId}" ${st}.`,
        toolSteps: stepSummaries,
      });
    }
    syncRouteUi();
  }

  async function dispatchSendMessage(msgId, payload) {
    if (typeof onSendMessage !== "function") return;
    if (sendBtnEl) {
      sendBtnEl.dataset.sending = "1";
      sendBtnEl.disabled = true;
    }
    let callerUpdatedDeliveryState = false;
    const wrappedUpdate = (patch = {}) => {
      if (patch && ("delivery_state" in patch || "delivery_tag" in patch)) {
        callerUpdatedDeliveryState = true;
      }
      return msgId ? updateMessage(msgId, patch) : null;
    };
    try {
      const res = await onSendMessage({
        text: payload.text,
        instructions: payload.instructions,
        pins: payload.pins,
        target: payload.target,
        route: payload.route,
        messageId: msgId || null,
        updateMessage: wrappedUpdate,
      });
      if (res && res.ok === false && !callerUpdatedDeliveryState && msgId) {
        updateMessage(msgId, {
          delivery_state: "failed",
          delivery_tag: String(res.error || "Failed to send"),
        });
      }
    } catch (err) {
      if (msgId && !callerUpdatedDeliveryState) {
        updateMessage(msgId, {
          delivery_state: "failed",
          delivery_tag: String(err?.message || err || "Failed to send"),
        });
      }
    } finally {
      if (sendBtnEl) {
        delete sendBtnEl.dataset.sending;
        sendBtnEl.disabled = false;
      }
      syncRouteUi();
    }
  }

  async function retryFailedMessage(ev) {
    if (!ev?.id) return;
    const saved = retryPayloadsByMsgId.get(ev.id);
    const route = syncRouteUi();
    const payload = saved || {
      text: String(ev.text || ""),
      instructions: String(ev.text || ""),
      pins: Array.isArray(ev.pins) ? ev.pins : [],
      target: { kind: route.kind, id: route.id || "", label: route.label },
      route,
    };
    updateMessage(ev.id, {
      delivery_state: "sending",
      delivery_tag: "Retrying…",
    });
    await dispatchSendMessage(ev.id, payload);
  }

  async function submitComposer() {
    if (!inputEl) return;
    const rawText = inputEl.value.trim();
    const attachedPins = pinManager ? pinManager.getPins() : [];
    if (!rawText && !attachedPins.length) return;

    const route = syncRouteUi();
    if (route.accepts_text === false) return;
    const target = {
      kind: route.kind,
      id: String(route.id ?? route.jobId ?? route.runId ?? ""),
      label: String(route.label || route.kind),
    };
    const pinPayload = pinManager ? pinManager.buildRevisionPayload(rawText) : { instructions: rawText, pins: [] };

    // Honest in-flight delivery tag: never stamp Delivered/Queued before HTTP 2xx
    const inflightTag = (route.kind === "cad_live_steer" || route.kind === "prescan_live_steer")
      ? "Sending to live thread…"
      : (route.kind === "cad_queue_steer"
        ? "Sending steering note…"
        : (route.kind === "prescan_queue_steer" || route.kind === "prescan_steer"
          ? "Sending to Pre-Scan Agent…"
          : "Sending…"));

    const msgObj = addMessage({
      role: "user",
      sender: "You",
      text: rawText || `Revise using ${attachedPins.length} pinned 3D location${attachedPins.length === 1 ? "" : "s"}.`,
      pins: pinPayload.pins,
      delivery_tag: inflightTag,
      markUnread: false,
    });
    if (msgObj?.id) {
      updateMessage(msgObj.id, { source: "user", delivery_state: "sending" });
      retryPayloadsByMsgId.set(msgObj.id, {
        text: rawText,
        instructions: pinPayload.instructions,
        pins: pinPayload.pins,
        target,
        route,
      });
    }

    inputEl.value = "";
    targetPopoverOpen = false;
    renderTargetPopover();
    await dispatchSendMessage(msgObj?.id || null, {
      text: rawText,
      instructions: pinPayload.instructions,
      pins: pinPayload.pins,
      target,
      route,
    });
  }

  buildShell();
  toggleBtnEl?.addEventListener("click", () => toggle());

  return {
    setOpen,
    toggle,
    isOpen: () => isOpen,
    setSession,
    setLiveBusy,
    addMessage,
    updateMessage,
    announceRunBrief,
    syncPins,
    syncRouteUi,
    syncFromCadJob,
    syncFromPrescanSetup,
    syncFromPipelineRun,
    syncFromProjectChat,
    upsertProjectEvent,
    setActivityState,
    clearView,
    showEarlier,
    isCompactMode: () => compactMode,
    setCompactMode: (next) => {
      compactMode = Boolean(next);
      syncVerbosityUi();
      renderFeed();
    },
    getActiveTarget: () => getEffectiveTarget(),
    setTarget,
    scrollToLatest,
    focusComposer: (prefill = null) => {
      setOpen(true, { focusInput: true });
      if (prefill != null && inputEl) {
        inputEl.value = String(prefill);
      }
    },
    getMessages: () => events.slice(),
    getUnreadCount: () => unreadCount,
  };
}
