// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * AI-Assisted Mesh Pre-Scan Setup Banner & Optics Summary UI.
 *
 * Security invariant: strictly uses document.createElement, textContent,
 * and replaceChildren — zero raw HTML string injection anywhere.
 */

export const PRESCAN_STATUS_LABELS = Object.freeze({
  idle: "Idle",
  probing: "AI Pre-Scan Setup — Probing Optics",
  awaiting_agent: "AI Pre-Scan Setup — Waiting for MCP Agent",
  awaiting_part_removal: "Scale Calibration Needed",
  calibrating: "Calibrating Empty Platter (1.0×)",
  awaiting_part_replace: "Scale Calibrated — Place Part Back",
  ready: "AI Scan Optics Locked",
  completed: "AI Scan Optics Locked",
  cancelled: "AI Pre-Scan Setup Cancelled",
  failed: "AI Pre-Scan Setup Failed",
});

/**
 * Format a continuous zoom factor cleanly preserving fine decimals:
 * e.g. 1.75 -> "1.75×", 2.42 -> "2.42×", 1.73 -> "1.73×", 2.0 -> "2.0×", 1.0 -> "1.0×".
 */
export function formatZoomFactor(rawZoom) {
  const n = Number(rawZoom);
  if (!Number.isFinite(n) || n <= 0) return "1.0×";
  const rounded = Math.round(n * 100) / 100;
  const hundredths = Math.round(rounded * 100) % 10;
  return `${hundredths !== 0 ? rounded.toFixed(2) : rounded.toFixed(1)}×`;
}

/**
 * Build structured summary chips for a locked or recommended optics plan.
 */
export function formatOpticsPlanChips(plan) {
  if (!plan || typeof plan !== "object") return [];
  const chips = [];

  if (plan.zoom_factor !== undefined && plan.zoom_factor !== null) {
    chips.push({
      key: "zoom",
      label: `Zoom ${formatZoomFactor(plan.zoom_factor)}`,
      tone: "info",
    });
  }

  const focusMode = String(plan.focus_mode || "auto").toLowerCase();
  const focusPos = plan.focus_position;
  if (focusMode === "manual" && typeof focusPos === "number" && Number.isFinite(focusPos)) {
    chips.push({
      key: "focus",
      label: `Focus ${focusPos.toFixed(2)}`,
      tone: "info",
    });
  } else {
    chips.push({
      key: "focus",
      label: "Focus Auto",
      tone: "muted",
    });
  }

  const fbCount = Number(plan.focus_bracket_count || 1);
  if (Number.isFinite(fbCount) && fbCount > 1) {
    chips.push({
      key: "focus_bracket",
      label: `${Math.round(fbCount)}-plane stack`,
      tone: "info",
    });
  }

  if (plan.torch === true) {
    chips.push({ key: "torch", label: "Torch ON", tone: "warn" });
  } else if (plan.auto_torch === true) {
    chips.push({ key: "torch", label: "Auto Torch", tone: "muted" });
  } else {
    chips.push({ key: "torch", label: "Torch OFF", tone: "muted" });
  }

  const ev = Number(plan.ev_bias);
  if (Number.isFinite(ev) && Math.abs(ev) >= 0.05) {
    chips.push({
      key: "ev_bias",
      label: `EV ${ev > 0 ? "+" : ""}${ev.toFixed(1)}`,
      tone: "info",
    });
  }

  if (plan.calibration_overridden === true) {
    chips.push({
      key: "calibration_overridden",
      label: "Scale override",
      tone: "warn",
    });
  }

  return chips;
}

function makeEl(doc, tag, className = "", text = "") {
  const el = doc.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;
  return el;
}

/**
 * Render `#prescanSetupBanner` cleanly for every state in `session.prescan_setup`.
 *
 * @param {Document} doc
 * @param {HTMLElement} bannerEl
 * @param {object} options
 * @param {object|null} options.prescanSetup
 * @param {object|null} [options.opticsPlan]
 * @param {boolean} [options.busy]
 * @param {() => void} [options.onPartRemoved]
 * @param {() => void} [options.onOverrideSkip]
 * @param {() => void} [options.onPartReplaced]
 * @param {() => void} [options.onCancel]
 * @param {() => void} [options.onOpenChat]
 */
export function renderPrescanSetupBanner(
  doc,
  bannerEl,
  {
    prescanSetup = null,
    opticsPlan = null,
    busy = false,
    onPartRemoved = null,
    onOverrideSkip = null,
    onPartReplaced = null,
    onCancel = null,
    onOpenChat = null,
  } = {}
) {
  if (!doc || !bannerEl) return;

  const ps = prescanSetup && typeof prescanSetup === "object" ? prescanSetup : null;
  const status = String(ps?.status || "idle").toLowerCase();
  const lastProbeOptics = Array.isArray(ps?.probes) && ps.probes.length
    ? (ps.probes[ps.probes.length - 1]?.optics || null)
    : null;
  const liveFallback = ["probing", "calibrating", "awaiting_agent"].includes(status)
    ? (ps?.live_optics || lastProbeOptics)
    : null;
  const plan = ps?.applied_plan || opticsPlan || ps?.recommended_plan || liveFallback || null;

  // Hide cleanly when idle or cancelled (unless an optics plan is locked and status is ready/completed)
  if (!ps || status === "idle" || status === "cancelled") {
    bannerEl.hidden = true;
    bannerEl.replaceChildren();
    return;
  }

  const toneByStatus = {
    probing: "tone-live",
    awaiting_agent: "tone-plan",
    calibrating: "tone-live",
    awaiting_part_removal: "tone-warn",
    awaiting_part_replace: "tone-plan",
    ready: "tone-ok",
    completed: "tone-ok",
    failed: "tone-bad",
  };
  const toneCls = toneByStatus[status] || "tone-plan";
  bannerEl.className = `ai-rig-banner prescan-setup-banner ${toneCls}`;
  bannerEl.dataset.prescanStatus = status;
  bannerEl.hidden = false;

  const leftCol = makeEl(doc, "div", "prescan-banner-main");
  const titleRow = makeEl(doc, "div", "prescan-banner-title-row");
  const dot = makeEl(doc, "span", "ai-rig-dot");
  dot.setAttribute("aria-hidden", "true");
  titleRow.appendChild(dot);

  const heading = makeEl(
    doc,
    "strong",
    "prescan-banner-title",
    PRESCAN_STATUS_LABELS[status] || "AI Pre-Scan Setup"
  );
  heading.setAttribute("data-testid", "prescan-banner-title");
  titleRow.appendChild(heading);

  const aiProv = typeof ps.ai_provider === "string" ? ps.ai_provider.trim() : "";
  const aiModel = typeof ps.ai_model === "string" ? ps.ai_model.trim() : "";
  if (aiProv || aiModel) {
    const badgeLabel = [aiProv, aiModel].filter(Boolean).join(" · ");
    const badgeEl = makeEl(doc, "span", "ai-rig-chip", badgeLabel);
    badgeEl.setAttribute("data-testid", "prescan-agent-badge");
    titleRow.appendChild(badgeEl);
  }
  leftCol.appendChild(titleRow);

  const msgText =
    status === "awaiting_part_removal"
      ? String(ps.calibration_request?.reason || ps.message || "Remove the part briefly to capture a 1.0× scale reference, or override to keep the part in place.")
      : status === "awaiting_part_replace"
        ? String(ps.message || "Empty-platter scale calibration complete. Place the part back on the turntable and start scanning.")
        : status === "failed"
          ? String(ps.error || ps.message || "AI Pre-Scan Setup failed.")
          : String(ps.message || "");

  if (msgText) {
    const msgEl = makeEl(doc, "div", "prescan-banner-message", msgText);
    msgEl.setAttribute("data-testid", "prescan-banner-message");
    leftCol.appendChild(msgEl);
  }

  const agentSummary = typeof ps.agent_summary === "string" ? ps.agent_summary.trim() : "";
  if (agentSummary && agentSummary !== msgText) {
    const sumEl = makeEl(doc, "div", "prescan-banner-message muted", agentSummary);
    sumEl.setAttribute("data-testid", "prescan-agent-summary");
    leftCol.appendChild(sumEl);
  }

  // Render locked/recommended optics chip row whenever a plan is available
  const chips = formatOpticsPlanChips(plan);
  if (chips.length > 0 && status !== "failed") {
    const chipRow = makeEl(doc, "div", "prescan-optics-chips");
    chipRow.setAttribute("data-testid", "prescan-optics-chips");
    for (const c of chips) {
      const chipEl = makeEl(doc, "span", "ai-rig-chip", c.label);
      chipEl.dataset.opticsChip = c.key;
      chipRow.appendChild(chipEl);
    }
    leftCol.appendChild(chipRow);
  }

  const actionsCol = makeEl(doc, "div", "prescan-banner-actions row-auto");
  const addBtn = (label, cls, testId, handler) => {
    const btn = makeEl(doc, "button", `sm ${cls}`, label);
    btn.type = "button";
    btn.disabled = Boolean(busy);
    if (testId) btn.setAttribute("data-testid", testId);
    if (typeof handler === "function") {
      btn.addEventListener("click", () => handler(btn));
    }
    actionsCol.appendChild(btn);
    return btn;
  };

  if (status === "probing" || status === "calibrating" || status === "awaiting_agent") {
    addBtn("Cancel", "ghost", "prescan-cancel-btn", onCancel);
  } else if (status === "awaiting_part_removal") {
    addBtn("Part Removed — Calibrate", "emerald", "prescan-part-removed-btn", onPartRemoved);
    if (ps.calibration_request?.allow_override !== false) {
      addBtn("Skip & Keep Part (Override)", "amber", "prescan-override-skip-btn", onOverrideSkip);
    }
    addBtn("Cancel", "ghost", "prescan-cancel-btn", onCancel);
  } else if (status === "awaiting_part_replace") {
    addBtn("Part Placed Back — Start Scan", "primary", "prescan-part-replaced-btn", onPartReplaced);
    addBtn("Cancel", "ghost", "prescan-cancel-btn", onCancel);
  } else if (status === "failed") {
    addBtn("Dismiss", "ghost", "prescan-cancel-btn", onCancel);
  }
  if (typeof onOpenChat === "function") {
    addBtn("💬 Agent Chat", "ghost", "prescan-open-chat-btn", onOpenChat);
  }

  const nodes = actionsCol.children.length > 0 ? [leftCol, actionsCol] : [leftCol];
  bannerEl.replaceChildren(...nodes);
}
