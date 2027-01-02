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
  const cadRevisable = Boolean(
    cadJob?.id
    && !["queued", "running", "cancelled"].includes(cadStatus)
    && (cadJob.rebuilt_stl_url || cadJob.failure_guidance?.has_draft_cad || cadStatus === "completed" || cadStatus === "failed")
  );
  if ((cadRevisable && (activeStage === 2 || activeStage === 3 || pinCount > 0)) || (cadJob?.id && pinCount > 0)) {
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
 * Filter chat events for the top bar: `all`, `chat_mcp`, or `chat_only`.
 */
export function filterChatEvents(events = [], filterMode = "all") {
  if (!Array.isArray(events)) return [];
  if (filterMode === "chat_mcp") {
    return events.filter((ev) => ev && ev.type !== "tool_call");
  }
  if (filterMode === "chat_only") {
    return events.filter((ev) => {
      if (!ev) return false;
      if (ev.type === "run_brief" || ev.type === "user" || ev.type === "assistant") return true;
      if (ev.type === "mcp_call" && (ev.thumbnail_url || (Array.isArray(ev.artifacts) && ev.artifacts.length > 0))) return true;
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
  doc = typeof document !== "undefined" ? document : null,
} = {}) {
  let isOpen = false;
  let unreadCount = 0;
  let liveBusy = false;
  let liveFooterText = "";
  let filterMode = "all";
  let scrolledUp = false;
  let jumpingToLatest = false;
  let jumpClearTimer = null;
  let unseenWhileScrolled = 0;
  let events = [];
  const eventIndexById = new Map();
  let msgSeq = 1;
  let currentSessionId = null;

  let headerSubEl = null;
  let filterBtns = [];
  let feedEl = null;
  let jumpBtnEl = null;
  let liveFooterEl = null;
  let liveFooterTextEl = null;
  let composerEl = null;
  let pinTrayEl = null;
  let routeChipEl = null;
  let inputEl = null;
  let sendBtnEl = null;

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
    clearBtn.textContent = "Clear";
    clearBtn.title = "Clear visible chat history for this view";
    clearBtn.addEventListener("click", () => {
      events = [];
      eventIndexById.clear();
      unseenWhileScrolled = 0;
      renderFeed();
    });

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

    // Filter Bar (All · Chat & MCP · Chat only)
    const filterBar = doc.createElement("div");
    filterBar.className = "agent-chat-filters";
    filterBar.setAttribute("role", "tablist");
    filterBar.setAttribute("aria-label", "Filter Agent Chat feed");
    filterBtns = [];
    for (const [mode, label] of [
      ["all", "All"],
      ["chat_mcp", "Chat & MCP"],
      ["chat_only", "Chat only"],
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
    routeChipEl = doc.createElement("span");
    routeChipEl.className = "agent-chat-route-chip";
    routeChipEl.setAttribute("data-testid", "agent-chat-route");
    routeChipEl.textContent = "Brief & Notes";
    routeRow.appendChild(routeChipEl);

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
    panelEl.appendChild(feedWrap);
    panelEl.appendChild(liveFooterEl);
    panelEl.appendChild(composerEl);

    syncToggleUi();
    syncRouteUi();
    renderFeed();
  }

  function syncFilterUi() {
    for (const fb of filterBtns) {
      const active = fb.dataset.filter === filterMode;
      fb.classList.toggle("active", active);
      fb.setAttribute("aria-selected", String(active));
    }
  }

  function syncToggleUi() {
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
      liveDotEl.classList.toggle("busy", liveBusy);
      liveDotEl.hidden = !liveBusy;
    }
    if (liveFooterEl) {
      liveFooterEl.hidden = !liveBusy;
      if (liveFooterTextEl) {
        liveFooterTextEl.textContent = liveFooterText || "Agent working…";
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

  function syncRouteUi() {
    const ctx = getContext() || {};
    const route = resolveChatRoute({
      cadJob: ctx.cadJob,
      prescanSetup: ctx.prescanSetup,
      pipelineRun: ctx.pipelineRun,
      activeStage: ctx.activeStage,
      pinCount: pinManager ? pinManager.getPins().length : 0,
      hasScanMesh: Boolean(ctx.hasScanMesh),
      meshEditOpen: Boolean(ctx.meshEditOpen),
    });
    if (routeChipEl) {
      routeChipEl.textContent = route.label;
      routeChipEl.dataset.routeKind = route.kind;
    }
    if (composerEl) {
      composerEl.classList.toggle("is-waiting", route.tone === "waiting");
      composerEl.classList.toggle("is-live-steer", route.tone === "live");
    }
    if (inputEl) {
      inputEl.placeholder = route.placeholder;
    }
    if (headerSubEl) {
      const modelTxt = ctx.modelLabel ? ` · ${ctx.modelLabel}` : "";
      const projTxt = ctx.projectName ? `${ctx.projectName}` : "Active project";
      headerSubEl.textContent = `${projTxt}${modelTxt}`;
    }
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
    if (argsTxt || resTxt) {
      const det = doc.createElement("details");
      det.className = "agent-chat-mcp-details";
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

    if (ev.delivery_tag) {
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
    const filtered = filterChatEvents(events, filterMode);
    const grouped = groupReadOnlyBursts(filtered);
    if (!grouped.length) {
      const empty = doc.createElement("div");
      empty.className = "agent-chat-empty";
      const h = doc.createElement("strong");
      h.textContent = events.length ? "No items match this filter" : "Live Agent Conversation & MCP Stream";
      const p = doc.createElement("p");
      p.textContent = events.length
        ? "Switch back to All to inspect every tool call, MCP result, and message."
        : "Every agent update, OrbitScan MCP / MeshKit / SolidCraft call, photo thumbnail, and steering message appears here live. Message the agent at any time below.";
      empty.appendChild(h);
      empty.appendChild(p);
      feedEl.replaceChildren(empty);
      return;
    }
    const frag = doc.createDocumentFragment();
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

  function upsertEvent(rawEv, { markUnread = true, render = true } = {}) {
    if (!rawEv || typeof rawEv !== "object") return null;
    const id = String(rawEv.id || "").trim() || `cmsg_${Date.now()}_${msgSeq++}`;
    const existingIdx = eventIndexById.get(id);
    if (existingIdx !== undefined && events[existingIdx]) {
      const prev = events[existingIdx];
      const next = { ...prev, ...rawEv, id };
      events[existingIdx] = next;
      if (render) renderFeed();
      return next;
    }
    const ev = { ...rawEv, id };
    if (!ev.timeLabel && !ev.ts) {
      ev.timeLabel = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    }
    events.push(ev);
    if (events.length > MAX_CHAT_EVENTS) {
      const drop = events.length - MAX_CHAT_EVENTS;
      events.splice(0, drop);
      eventIndexById.clear();
      events.forEach((it, i) => eventIndexById.set(it.id, i));
    } else {
      eventIndexById.set(id, events.length - 1);
    }
    const isUser = ev.type === "user";
    if (markUnread && (!isUser || ev.type === "run_brief") && !isOpen) {
      unreadCount += 1;
    }
    if (isOpen && scrolledUp && !isUser) {
      unseenWhileScrolled += 1;
    }
    if (render) {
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
    unreadCount = 0;
    unseenWhileScrolled = 0;
    scrolledUp = false;
    renderFeed();
    syncPins();
    syncToggleUi();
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

  async function submitComposer() {
    if (!inputEl) return;
    const rawText = inputEl.value.trim();
    const attachedPins = pinManager ? pinManager.getPins() : [];
    if (!rawText && !attachedPins.length) return;

    const route = syncRouteUi();
    const pinPayload = pinManager ? pinManager.buildRevisionPayload(rawText) : { instructions: rawText, pins: [] };

    const msgObj = addMessage({
      role: "user",
      sender: "You",
      text: rawText || `Revise using ${attachedPins.length} pinned 3D location${attachedPins.length === 1 ? "" : "s"}.`,
      pins: pinPayload.pins,
      delivery_tag: (route.kind === "cad_live_steer" || route.kind === "prescan_live_steer")
        ? "Sending to live thread…"
        : (route.kind === "cad_queue_steer"
          ? "Queueing…"
          : (route.kind === "prescan_queue_steer" || route.kind === "prescan_steer"
            ? "Sending to Pre-Scan Agent…"
            : "")),
      markUnread: false,
    });

    inputEl.value = "";
    if (sendBtnEl) sendBtnEl.disabled = true;
    try {
      if (typeof onSendMessage === "function") {
        await onSendMessage({
          text: rawText,
          instructions: pinPayload.instructions,
          pins: pinPayload.pins,
          route,
          messageId: msgObj?.id || null,
          updateMessage: (patch) => (msgObj?.id ? updateMessage(msgObj.id, patch) : null),
        });
      }
    } finally {
      if (sendBtnEl) sendBtnEl.disabled = false;
      syncRouteUi();
    }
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
