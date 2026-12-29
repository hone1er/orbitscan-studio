// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Dedicated Agent Chat Side Panel for OrbitScan Studio.
 *
 * Strictly separated from Studio Workspace controls (never styles workspace forms as
 * chat bubbles). Engineered specifically for long multi-turn conversations:
 * - Bounded scroll feed (`overflow-y: auto; flex: 1; min-height: 0;`)
 * - Clear User vs Agent visual distinction
 * - Collapsible compact "Tool steps (N)" pills (zero raw CLI log walls)
 * - Inline clickable render / artifact thumbnails
 * - Floating "↓ Jump to latest" pill when scrolled up (never yanks scroll while reading)
 * - Attached 3D pin chips synced live with pin_manager.js
 * - Sticky bottom composer routing cleanly to active CAD questions, CAD revisions,
 *   Mesh Edit AI, or Extension pipeline gates.
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

import { markAsPlainNote } from "./pin_manager.js";

const SCROLL_BOTTOM_THRESHOLD_PX = 56;
const MAX_CHAT_MESSAGES = 250;

/**
 * Decide where an outgoing composer message routes based on current workspace state.
 */
export function resolveChatRoute({
  cadJob = null,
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
      label: "Reply to Agent Question",
      placeholder: "Answer the CAD agent's question…",
      jobId: cadJob.id,
    };
  }
  const pipeStatus = String(pipelineRun?.status || "").toLowerCase();
  if (activeStage === 4 && pipelineRun?.id && pipeStatus === "waiting_input") {
    return {
      kind: "pipeline_gate",
      label: "Extension Pipeline Gate",
      placeholder: "Reply to paused pipeline extension (or approve/reject)…",
      runId: pipelineRun.id,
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
      label: pinCount > 0 ? `CAD Revision (${pinCount} pin${pinCount === 1 ? "" : "s"})` : "CAD Revision Request",
      placeholder: pinCount > 0
        ? "Add notes for your 3D pins and send to the CAD agent…"
        : "Describe a CAD refinement (e.g. widen mounting bore to 5.2 mm)…",
      jobId: cadJob.id,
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
    label: "CAD Brief & Agent Notes",
    placeholder: "Describe design intent, tolerances, or questions for the CAD agent…",
  };
}

/**
 * Group raw job log lines into concise human-readable tool steps.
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
 * Check whether a scrollable container is scrolled near its bottom.
 */
export function isNearScrollBottom(el, thresholdPx = SCROLL_BOTTOM_THRESHOLD_PX) {
  if (!el) return true;
  const dist = Number(el.scrollHeight || 0) - Number(el.scrollTop || 0) - Number(el.clientHeight || 0);
  return dist <= thresholdPx;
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
  let scrolledUp = false;
  let jumpingToLatest = false;
  let jumpClearTimer = null;
  let unseenWhileScrolled = 0;
  let messages = [];
  let msgSeq = 1;
  const ingestedKeys = new Set();
  let currentSessionId = null;

  let headerSubEl = null;
  let feedEl = null;
  let jumpBtnEl = null;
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
    headerSubEl.textContent = "CAD & Pipeline conversation";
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
      messages = [];
      ingestedKeys.clear();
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

    // Sticky bottom composer
    const composer = doc.createElement("div"); // not a form, so password managers leave it alone
    composer.id = "agentChatComposer";
    composer.className = "agent-chat-composer";
    composer.setAttribute("role", "group");
    composer.setAttribute("aria-label", "Message composer");

    pinTrayEl = doc.createElement("div");
    pinTrayEl.id = "agentChatPinTray";
    pinTrayEl.className = "studio-pin-tray agent-chat-pin-tray";
    pinTrayEl.hidden = true;

    const routeRow = doc.createElement("div");
    routeRow.className = "agent-chat-route-row";
    routeChipEl = doc.createElement("span");
    routeChipEl.className = "agent-chat-route-chip";
    routeChipEl.setAttribute("data-testid", "agent-chat-route");
    routeChipEl.textContent = "CAD Brief & Agent Notes";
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
    inputEl.placeholder = "Ask the CAD agent, send 3D pin fixes, or reply to a gate…";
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

    composer.appendChild(pinTrayEl);
    composer.appendChild(routeRow);
    composer.appendChild(box);
    sendBtnEl.addEventListener("click", () => submitComposer());

    panelEl.appendChild(head);
    panelEl.appendChild(feedWrap);
    panelEl.appendChild(composer);

    syncToggleUi();
    syncRouteUi();
    renderFeed();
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
        ? `↓ ${unseenWhileScrolled} new message${unseenWhileScrolled === 1 ? "" : "s"}`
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

  function setLiveBusy(busy) {
    liveBusy = Boolean(busy);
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
      pipelineRun: ctx.pipelineRun,
      activeStage: ctx.activeStage,
      pinCount: pinManager ? pinManager.getPins().length : 0,
      hasScanMesh: Boolean(ctx.hasScanMesh),
      meshEditOpen: Boolean(ctx.meshEditOpen),
    });
    if (routeChipEl) {
      routeChipEl.textContent = `Routing → ${route.label}`;
      routeChipEl.dataset.routeKind = route.kind;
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

  function renderMessageNode(msg) {
    const row = doc.createElement("article");
    row.className = `agent-chat-msg ${msg.role === "user" ? "is-user" : "is-agent"}${msg.tone ? ` tone-${msg.tone}` : ""}`;
    row.dataset.msgId = msg.id;
    row.setAttribute("data-testid", msg.kind === "run_brief" ? "chat-run-brief" : `chat-msg-${msg.role}`);
    if (msg.kind === "run_brief") row.classList.add("is-brief");

    const meta = doc.createElement("div");
    meta.className = "agent-chat-msg-meta";
    const sender = doc.createElement("span");
    sender.className = "agent-chat-sender";
    sender.textContent = msg.sender || (msg.role === "user" ? "You" : "CAD Agent");
    const ts = doc.createElement("time");
    ts.className = "agent-chat-time";
    ts.textContent = msg.timeLabel || "";
    meta.appendChild(sender);
    meta.appendChild(ts);
    row.appendChild(meta);

    if (Array.isArray(msg.pins) && msg.pins.length) {
      const pinsRow = doc.createElement("div");
      pinsRow.className = "agent-chat-msg-pins";
      for (const p of msg.pins) {
        const pill = doc.createElement("span");
        pill.className = "badge b-warn";
        pill.textContent = `#${p.seq} ${p.face_label || p.faceLabel || ""}${p.note ? `: ${p.note.slice(0, 40)}` : ""}`;
        pinsRow.appendChild(pill);
      }
      row.appendChild(pinsRow);
    }

    if (msg.text) {
      const body = doc.createElement("div");
      body.className = "agent-chat-msg-body";
      for (const para of String(msg.text).split(/\n{2,}/)) {
        const p = doc.createElement("p");
        p.textContent = para;
        body.appendChild(p);
      }
      row.appendChild(body);
    }

    // Collapsible compact "Tool steps" pill (no raw log walls)
    if (Array.isArray(msg.toolSteps) && msg.toolSteps.length) {
      const det = doc.createElement("details");
      det.className = "agent-chat-tool-steps";
      det.setAttribute("data-testid", "chat-tool-steps");
      const sum = doc.createElement("summary");
      sum.textContent = `Tool steps (${msg.toolSteps.length})`;
      const list = doc.createElement("ul");
      for (const step of msg.toolSteps) {
        const li = doc.createElement("li");
        li.textContent = step;
        list.appendChild(li);
      }
      det.appendChild(sum);
      det.appendChild(list);
      row.appendChild(det);
    }

    // Inline clickable render / artifact thumbnails
    if (Array.isArray(msg.artifacts) && msg.artifacts.length) {
      const artRow = doc.createElement("div");
      artRow.className = "agent-chat-artifacts";
      for (const art of msg.artifacts) {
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
        btn.addEventListener("click", () => {
          onOpenArtifact?.(art);
        });
        artRow.appendChild(btn);
      }
      row.appendChild(artRow);
    }

    // Inline quick decision actions (only when an agent explicitly asks a gate question)
    if (Array.isArray(msg.actions) && msg.actions.length) {
      const actRow = doc.createElement("div");
      actRow.className = "agent-chat-actions";
      for (const act of msg.actions) {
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
    if (!messages.length) {
      const empty = doc.createElement("div");
      empty.className = "agent-chat-empty";
      const h = doc.createElement("strong");
      h.textContent = "Dedicated Agent Conversation";
      const p = doc.createElement("p");
      p.textContent = "Drop 3D pins on the part or type a message below to guide CAD rebuilds, answer agent questions, run direct mesh edits, or respond to extension gates.";
      empty.appendChild(h);
      empty.appendChild(p);
      feedEl.replaceChildren(empty);
      return;
    }
    const frag = doc.createDocumentFragment();
    for (const m of messages) {
      frag.appendChild(renderMessageNode(m));
    }
    feedEl.replaceChildren(frag);
    if (wasNearBottom) {
      scrollToLatest(false);
    } else {
      syncJumpPill();
    }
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
    timeLabel = null,
    markUnread = true,
    kind = "",
  } = {}) {
    if (dedupeKey && ingestedKeys.has(dedupeKey)) {
      return null;
    }
    if (dedupeKey) ingestedKeys.add(dedupeKey);

    const now = new Date();
    const stamp = timeLabel ?? now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    const msg = {
      id: id || `cmsg_${Date.now()}_${msgSeq++}`,
      role: role === "user" ? "user" : "assistant",
      sender: sender || (role === "user" ? "You" : "CAD Agent"),
      text: String(text || ""),
      tone,
      kind,
      toolSteps: Array.isArray(toolSteps) ? toolSteps : [],
      artifacts: Array.isArray(artifacts) ? artifacts : [],
      pins: Array.isArray(pins) ? pins : [],
      actions: Array.isArray(actions) ? actions : [],
      timeLabel: stamp,
    };

    const wasNearBottom = !feedEl || isNearScrollBottom(feedEl);
    messages.push(msg);
    if (messages.length > MAX_CHAT_MESSAGES) {
      messages = messages.slice(-MAX_CHAT_MESSAGES);
    }

    if (markUnread && (msg.role !== "user" || msg.kind === "run_brief") && !isOpen) {
      unreadCount += 1;
    }
    if (!wasNearBottom && isOpen && msg.role !== "user") {
      scrolledUp = true;
      unseenWhileScrolled += 1;
    }

    if (feedEl && doc) {
      // Fast append when feed already has messages
      if (messages.length > 1 && !feedEl.querySelector(".agent-chat-empty")) {
        feedEl.appendChild(renderMessageNode(msg));
        if (wasNearBottom || msg.role === "user") {
          scrollToLatest(false);
        } else {
          syncJumpPill();
        }
      } else {
        renderFeed();
      }
    }
    syncToggleUi();
    return msg;
  }

  /** Follow the open project. `force` also empties the chat when the same project was started over. */
  function setSession(sessionId, { force = false } = {}) {
    if (!force && sessionId === currentSessionId) return;
    currentSessionId = sessionId || null;
    messages = [];
    ingestedKeys.clear();
    unreadCount = 0;
    unseenWhileScrolled = 0;
    scrolledUp = false;
    renderFeed();
    syncPins();
    syncToggleUi();
  }

  /**
   * Show what a scan, mesh, autopilot or CAD run was started with: the settings line and the notes the agent received.
   * Starting the same work with the same brief again does not repeat the message.
   */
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
      setLiveBusy(false);
      syncRouteUi();
      return;
    }
    const st = String(job.status || "").toLowerCase();
    const active = ["queued", "running", "waiting_input"].includes(st);
    setLiveBusy(active);

    const steps = compactToolSteps(job.log || []);
    const pngArts = (Array.isArray(job.artifacts) ? job.artifacts : [])
      .filter((a) => a?.url && /\.(png|jpe?g|webp)$/i.test(a.name || ""))
      .slice(0, 3)
      .map((a) => ({ name: a.name, label: a.name.replace(/\.png$/i, "").replace(/_/g, " "), url: a.url }));

    if (st === "waiting_input" && job.pending_question) {
      addMessage({
        dedupeKey: `cad:${job.id}:q:${job.pending_question}`,
        role: "assistant",
        sender: "CAD Agent",
        tone: "warn",
        text: job.pending_question,
        toolSteps: steps.slice(-8),
      });
    } else if (st === "completed" || st === "failed") {
      const dev = job.deviation;
      const devLine = dev?.p95_mm != null
        ? `Surface deviation P95: ${Number(dev.p95_mm).toFixed(2)} mm (${dev.grade || "checked"}).`
        : "";
      const summary = st === "completed"
        ? (job.promoted === false
          ? `Draft CAD completed (Rev #${job.revision_count || 0}) and held by QA gate. ${devLine}`.trim()
          : `Parametric CAD ready (Rev #${job.revision_count || 0}). ${devLine}`.trim())
        : `CAD run stopped: ${job.error || job.failure_guidance?.headline || "Review findings and refine."}`;
      addMessage({
        dedupeKey: `cad:${job.id}:done:${st}:${job.revision_count || 0}:${job.promoted}`,
        role: "assistant",
        sender: job.review_verdict ? "CAD Agent + Reviewer" : "CAD Agent",
        tone: st === "completed" && job.promoted !== false ? "ok" : "warn",
        text: summary,
        toolSteps: steps,
        artifacts: pngArts,
      });
    } else if (st === "running") {
      const stageTxt = job.latest_activity || `Running stage: ${job.stage || "rebuild"}`;
      addMessage({
        dedupeKey: `cad:${job.id}:stage:${job.stage}:${job.revision_count || 0}`,
        role: "assistant",
        sender: "CAD Agent",
        text: stageTxt,
        toolSteps: steps.slice(-10),
      });
    }
    syncRouteUi();
  }

  function syncFromPipelineRun(run) {
    if (!run?.id) return;
    const st = String(run.status || "").toLowerCase();
    if (st === "waiting_input") {
      const q = run.pending_question || run.waiting_prompt || "An extension step needs your approval to continue.";
      addMessage({
        dedupeKey: `pipe:${run.id}:wait:${q}`,
        role: "assistant",
        sender: "Extensions Pipeline",
        tone: "warn",
        text: q,
        actions: [
          { id: "pipe_approve", label: "✓ Approve & Continue", cls: "emerald", runId: run.id },
          { id: "pipe_reject", label: "✕ Reject & Halt", cls: "danger", runId: run.id },
        ],
      });
    } else if (st === "completed" || st === "failed") {
      const stepSummaries = (Array.isArray(run.steps) ? run.steps : [])
        .map((s) => `${s.label || s.extension_id}: ${s.status || "done"}`);
      addMessage({
        dedupeKey: `pipe:${run.id}:done:${st}`,
        role: "assistant",
        sender: "Extensions Pipeline",
        tone: st === "completed" ? "ok" : "warn",
        text: `Pipeline "${run.pipeline_name || run.id}" ${st}.`,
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

    addMessage({
      role: "user",
      sender: "You",
      text: rawText || `Revise using ${attachedPins.length} pinned 3D location${attachedPins.length === 1 ? "" : "s"}.`,
      pins: pinPayload.pins,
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
    announceRunBrief,
    syncPins,
    syncRouteUi,
    syncFromCadJob,
    syncFromPipelineRun,
    scrollToLatest,
    focusComposer: (prefill = null) => {
      setOpen(true, { focusInput: true });
      if (prefill != null && inputEl) {
        inputEl.value = String(prefill);
      }
    },
    getMessages: () => messages.slice(),
    getUnreadCount: () => unreadCount,
  };
}
