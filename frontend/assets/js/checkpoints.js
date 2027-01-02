// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pre-Flight Workflow Checkpoints (approval gates) for OrbitScan Studio.
 *
 * Renders the Checkpoints subsection (checkboxes + accessible info icons/tooltips)
 * and the cross-stage Checkpoint Approval Banner / Gate Status Strip.
 *
 * Security invariant: strictly uses createElement / textContent / replaceChildren.
 */

export const WORKFLOW_CHECKPOINTS = Object.freeze([
  Object.freeze({
    id: "scan_approval",
    label: "Human approval for Scan required",
    short_label: "Scan",
    step_label: "Scan → 3D Mesh",
    tooltip:
      "Checking this box will request human approval of the captured scan photos before 3D mesh reconstruction runs.",
    inspect_stage: 1,
    inspect_layer: "raw",
  }),
  Object.freeze({
    id: "mesh_approval",
    label: "Human approval for 3D Mesh required",
    short_label: "3D Mesh",
    step_label: "3D Mesh → AI CAD",
    tooltip:
      "Checking this box will request human approval of the reconstructed 3D mesh before AI Mesh → CAD or scan extensions run.",
    inspect_stage: 1,
    inspect_layer: "raw",
  }),
  Object.freeze({
    id: "cad_approval",
    label: "Human approval for CAD required",
    short_label: "CAD",
    step_label: "CAD → Extensions",
    tooltip:
      "Checking this box will request human approval of the finalized CAD output before any extensions run.",
    inspect_stage: 3,
    inspect_layer: "cad",
  }),
  Object.freeze({
    id: "print_approval",
    label: "Human approval for Print Dispatch required",
    short_label: "Print",
    step_label: "Print Dispatch",
    tooltip:
      "Checking this box will request human approval before sending or starting a print on your 3D printer.",
    inspect_stage: 3,
    inspect_layer: "cad",
  }),
]);

export const CHECKPOINT_IDS = Object.freeze(WORKFLOW_CHECKPOINTS.map((c) => c.id));

export const CHECKPOINT_SPEC_BY_ID = Object.freeze(
  Object.fromEntries(WORKFLOW_CHECKPOINTS.map((c) => [c.id, c]))
);

export const DEFAULT_CHECKPOINTS = Object.freeze({
  scan_approval: false,
  mesh_approval: false,
  cad_approval: false,
  print_approval: false,
});

export const SKIP_AUTO_PIPELINES_SPEC = Object.freeze({
  id: "skip_auto_pipelines",
  label: "Don't auto-run extensions or pipelines",
  step_label: "Override automatic triggers for this project",
  tooltip:
    "Checking this box skips all automatic and event-triggered extensions, pipelines, and auto-print dispatch for this project. You can still run them manually.",
});

export function normalizeCheckpoints(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  return {
    scan_approval: src.scan_approval === true,
    mesh_approval: src.mesh_approval === true,
    cad_approval: src.cad_approval === true,
    print_approval: src.print_approval === true,
  };
}

export function checkpointsEqual(a, b) {
  const na = normalizeCheckpoints(a);
  const nb = normalizeCheckpoints(b);
  return CHECKPOINT_IDS.every((id) => na[id] === nb[id]);
}

export function countEnabledCheckpoints(raw) {
  const n = normalizeCheckpoints(raw);
  return CHECKPOINT_IDS.reduce((sum, id) => sum + (n[id] ? 1 : 0), 0);
}

export function summarizeEnabledCheckpoints(raw) {
  const n = normalizeCheckpoints(raw);
  const enabled = WORKFLOW_CHECKPOINTS.filter((c) => n[c.id]);
  if (enabled.length === 0) return "";
  if (enabled.length === 1) return `Checkpoint: ${enabled[0].short_label}`;
  return `${enabled.length} Checkpoints`;
}

export function resolveCheckpointSummary(session) {
  const s = session && typeof session === "object" ? session : {};
  if (s.checkpoint_summary && typeof s.checkpoint_summary === "object") {
    const out = {};
    for (const spec of WORKFLOW_CHECKPOINTS) {
      const entry = s.checkpoint_summary[spec.id];
      if (entry && typeof entry === "object") {
        out[spec.id] = {
          ...spec,
          enabled: Boolean(entry.enabled),
          status: String(entry.status || (entry.enabled ? "pending" : "disabled")),
          green: entry.green !== undefined ? Boolean(entry.green) : !entry.enabled,
          stale: Boolean(entry.stale),
          has_output: Boolean(entry.has_output),
          reason: String(entry.reason || ""),
          pending_action_count: Number(entry.pending_action_count || 0),
          pending_actions: Array.isArray(entry.pending_actions) ? entry.pending_actions : [],
        };
      } else {
        out[spec.id] = {
          ...spec,
          enabled: false,
          status: "disabled",
          green: true,
          stale: false,
          has_output: false,
          reason: "",
          pending_action_count: 0,
          pending_actions: [],
        };
      }
    }
    return out;
  }

  const cfg = normalizeCheckpoints(s.auto_pipeline?.checkpoints);
  const storedMap = s.workflow_checkpoints && typeof s.workflow_checkpoints === "object"
    ? s.workflow_checkpoints
    : {};
  const out = {};
  for (const spec of WORKFLOW_CHECKPOINTS) {
    const enabled = cfg[spec.id];
    const stored = storedMap[spec.id] && typeof storedMap[spec.id] === "object" ? storedMap[spec.id] : {};
    const storedStatus = String(stored.status || "pending").toLowerCase();
    const status = !enabled
      ? "disabled"
      : (storedStatus === "approved" || storedStatus === "waiting_approval" ? storedStatus : "pending");
    out[spec.id] = {
      ...spec,
      enabled,
      status,
      green: !enabled || status === "approved",
      stale: false,
      has_output: false,
      reason: enabled && status === "waiting_approval" ? String(stored.reason || "") : "",
      pending_action_count: Array.isArray(stored.pending_actions) ? stored.pending_actions.length : 0,
      pending_actions: Array.isArray(stored.pending_actions) ? stored.pending_actions : [],
    };
  }
  return out;
}

function makeEl(d, tag, className = "", text = "") {
  const el = d.createElement(tag);
  if (className) el.className = className;
  if (text !== "" && text !== null && text !== undefined) el.textContent = String(text);
  return el;
}

function closeOpenTooltips(d, exceptNode = null) {
  if (!d || typeof d.querySelectorAll !== "function") return;
  for (const tip of d.querySelectorAll(".os-info-tip.is-open")) {
    if (tip === exceptNode) continue;
    tip.classList.remove("is-open");
    const btn = tip.querySelector?.(".os-info-btn");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
}

/**
 * Create an accessible info icon ("i") with hover, focus, click-to-toggle,
 * and Escape-dismiss tooltip bubble. Clicking never toggles a parent checkbox label.
 */
export function createInfoTooltipNode(doc, { id = "", text = "", ariaLabel = "More information" } = {}) {
  const d = doc;
  const wrap = makeEl(d, "span", "os-info-tip");

  const btn = makeEl(d, "button", "os-info-btn", "i");
  btn.type = "button";
  btn.title = String(text || "");
  btn.setAttribute("aria-label", String(ariaLabel || "More information"));
  btn.setAttribute("aria-expanded", "false");
  if (id) btn.setAttribute("aria-describedby", id);

  const bubble = makeEl(d, "span", "os-tooltip-bubble", text);
  if (id) bubble.id = id;
  bubble.setAttribute("role", "tooltip");

  btn.addEventListener("click", (ev) => {
    ev.preventDefault?.();
    ev.stopPropagation?.();
    const isOpen = wrap.classList?.contains?.("is-open") || wrap.className.split(/\s+/).includes("is-open");
    closeOpenTooltips(d, wrap);
    if (wrap.classList) {
      wrap.classList.toggle("is-open", !isOpen);
    } else {
      wrap.className = !isOpen ? "os-info-tip is-open" : "os-info-tip";
    }
    btn.setAttribute("aria-expanded", String(!isOpen));
  });

  btn.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      ev.stopPropagation?.();
      if (wrap.classList) wrap.classList.remove("is-open");
      else wrap.className = "os-info-tip";
      btn.setAttribute("aria-expanded", "false");
      btn.blur?.();
    }
  });

  wrap.appendChild(btn);
  wrap.appendChild(bubble);
  return wrap;
}

/**
 * Render the 4 Workflow Checkpoint checkboxes with accessible info icons/tooltips
 * and optional live gate status badges into `containerEl`.
 */
export function renderCheckpointsFieldset(
  doc,
  containerEl,
  {
    idPrefix = "s1Chk",
    values = DEFAULT_CHECKPOINTS,
    disabled = false,
    statusByGate = null,
    onChange = null,
    showSkipAutoPipelines = false,
    skipAutoPipelines = false,
    onSkipAutoPipelinesChange = null,
  } = {}
) {
  if (!doc || !containerEl) return;
  const current = normalizeCheckpoints(values);
  const nodes = [];

  for (const spec of WORKFLOW_CHECKPOINTS) {
    const row = makeEl(doc, "div", "checkpoint-item");
    row.dataset.checkpoint = spec.id;

    const labelEl = makeEl(doc, "label", "checkpoint-label");
    const chkId = `${idPrefix}_${spec.id}`;
    labelEl.setAttribute("for", chkId);

    const chk = makeEl(doc, "input");
    chk.type = "checkbox";
    chk.id = chkId;
    chk.checked = Boolean(current[spec.id]);
    chk.disabled = Boolean(disabled);
    chk.dataset.checkpoint = spec.id;
    chk.setAttribute("data-testid", `${idPrefix}-${spec.id}`);

    const textWrap = makeEl(doc, "span", "checkpoint-text");
    textWrap.appendChild(makeEl(doc, "span", "checkpoint-title", spec.label));
    textWrap.appendChild(makeEl(doc, "span", "checkpoint-step", spec.step_label));

    chk.addEventListener("change", () => {
      const next = normalizeCheckpoints({
        ...current,
        [spec.id]: Boolean(chk.checked),
      });
      if (typeof onChange === "function") onChange(next, spec.id, Boolean(chk.checked));
    });

    labelEl.appendChild(chk);
    labelEl.appendChild(textWrap);
    row.appendChild(labelEl);

    const rightWrap = makeEl(doc, "div", "checkpoint-meta");
    const gateInfo = statusByGate && statusByGate[spec.id];
    if (gateInfo && gateInfo.enabled) {
      let badgeCls = "b-warn";
      let badgeText = "Pending";
      if (gateInfo.status === "approved" && gateInfo.green) {
        badgeCls = "b-pass";
        badgeText = "Approved ✓";
      } else if (gateInfo.status === "waiting_approval") {
        badgeCls = "b-warn";
        badgeText = "Waiting";
      } else if (gateInfo.stale) {
        badgeCls = "b-warn";
        badgeText = "Re-approve";
      }
      const badge = makeEl(doc, "span", `badge ${badgeCls} checkpoint-gate-pill`, badgeText);
      badge.dataset.checkpointStatus = gateInfo.status;
      rightWrap.appendChild(badge);
    }

    const tipNode = createInfoTooltipNode(doc, {
      id: `${idPrefix}_tip_${spec.id}`,
      text: spec.tooltip,
      ariaLabel: `About ${spec.label}`,
    });
    rightWrap.appendChild(tipNode);
    row.appendChild(rightWrap);
    nodes.push(row);
  }

  if (showSkipAutoPipelines) {
    const ovSpec = SKIP_AUTO_PIPELINES_SPEC;
    const ovRow = makeEl(doc, "div", "checkpoint-item checkpoint-override-row");
    ovRow.dataset.override = ovSpec.id;

    const ovLabel = makeEl(doc, "label", "checkpoint-label");
    const ovChkId = `${idPrefix}_${ovSpec.id}`;
    ovLabel.setAttribute("for", ovChkId);

    const ovChk = makeEl(doc, "input");
    ovChk.type = "checkbox";
    ovChk.id = ovChkId;
    ovChk.checked = Boolean(skipAutoPipelines);
    ovChk.disabled = Boolean(disabled);
    ovChk.dataset.override = ovSpec.id;
    ovChk.setAttribute("data-testid", `${idPrefix}-${ovSpec.id}`);

    const ovText = makeEl(doc, "span", "checkpoint-text");
    ovText.appendChild(makeEl(doc, "span", "checkpoint-title", ovSpec.label));
    ovText.appendChild(makeEl(doc, "span", "checkpoint-step", ovSpec.step_label));

    ovChk.addEventListener("change", () => {
      if (typeof onSkipAutoPipelinesChange === "function") {
        onSkipAutoPipelinesChange(Boolean(ovChk.checked));
      }
    });

    ovLabel.appendChild(ovChk);
    ovLabel.appendChild(ovText);
    ovRow.appendChild(ovLabel);

    const ovRight = makeEl(doc, "div", "checkpoint-meta");
    if (skipAutoPipelines) {
      ovRight.appendChild(makeEl(doc, "span", "badge b-warn checkpoint-gate-pill", "Override On"));
    }
    ovRight.appendChild(
      createInfoTooltipNode(doc, {
        id: `${idPrefix}_tip_${ovSpec.id}`,
        text: ovSpec.tooltip,
        ariaLabel: `About ${ovSpec.label}`,
      })
    );
    ovRow.appendChild(ovRight);
    nodes.push(ovRow);
  }

  containerEl.replaceChildren(...nodes);
}

/**
 * Render the cross-stage Workflow Checkpoints approval banner / compact gate strip.
 * - Full alert card when any gate is `waiting_approval`
 * - Compact green/amber gate strip when >= 1 gate is checked
 * - Hidden when no checkpoints are enabled
 */
export function renderCheckpointApprovalBanner(
  doc,
  bannerEl,
  {
    session = null,
    busyGate = null,
    onApprove = null,
    onInspect = null,
    onRequestChanges = null,
    onReset = null,
  } = {}
) {
  if (!doc || !bannerEl) return;
  const summary = resolveCheckpointSummary(session);
  const enabledGates = WORKFLOW_CHECKPOINTS.map((s) => summary[s.id]).filter((g) => g && g.enabled);
  if (enabledGates.length === 0) {
    bannerEl.hidden = true;
    bannerEl.replaceChildren();
    return;
  }

  const waitingGates = enabledGates.filter((g) => g.status === "waiting_approval");
  bannerEl.hidden = false;

  if (waitingGates.length > 0) {
    const active = waitingGates[0];
    bannerEl.className = "ai-rig-banner tone-warn checkpoint-banner is-waiting";
    bannerEl.setAttribute("role", "alert");

    const left = makeEl(doc, "div", "checkpoint-banner-left");
    left.appendChild(makeEl(doc, "span", "checkpoint-banner-icon", "🚦"));

    const copy = makeEl(doc, "div", "checkpoint-banner-copy");
    const headRow = makeEl(doc, "div", "checkpoint-banner-head");
    headRow.appendChild(makeEl(doc, "span", "checkpoint-banner-title", `CHECKPOINT APPROVAL REQUIRED · ${active.step_label.toUpperCase()}`));
    headRow.appendChild(makeEl(doc, "span", "badge b-warn", "Paused"));
    if (waitingGates.length > 1) {
      headRow.appendChild(makeEl(doc, "span", "badge b-muted", `+${waitingGates.length - 1} more`));
    }
    copy.appendChild(headRow);

    const reasonText =
      active.reason || `Approve ${active.short_label} output before OrbitScan continues.`;
    const msgEl = makeEl(doc, "div", "checkpoint-banner-msg", reasonText);
    msgEl.setAttribute("data-testid", "checkpoint-banner-message");
    copy.appendChild(msgEl);

    if (active.pending_actions && active.pending_actions.length > 0) {
      const queuedWrap = makeEl(doc, "div", "ai-rig-chips");
      for (const act of active.pending_actions.slice(0, 4)) {
        queuedWrap.appendChild(makeEl(doc, "span", "ai-rig-chip", `Queued: ${act.label || act.kind}`));
      }
      copy.appendChild(queuedWrap);
    }

    const pillsRow = makeEl(doc, "div", "checkpoint-pills-row");
    for (const g of enabledGates) {
      const cls = g.green ? "b-pass" : (g.status === "waiting_approval" ? "b-warn" : "b-muted");
      const symbol = g.green ? "✓" : "○";
      const pill = makeEl(doc, "span", `badge ${cls} checkpoint-gate-pill`, `${symbol} ${g.short_label}`);
      pill.setAttribute("data-testid", `checkpoint-pill-${g.id}`);
      pillsRow.appendChild(pill);
    }
    copy.appendChild(pillsRow);
    left.appendChild(copy);

    const actions = makeEl(doc, "div", "checkpoint-banner-actions");
    const approveBtn = makeEl(
      doc,
      "button",
      "sm emerald",
      busyGate === active.id ? "Approving…" : "✓ Approve & Continue"
    );
    approveBtn.type = "button";
    approveBtn.disabled = busyGate === active.id;
    approveBtn.setAttribute("data-testid", "checkpoint-approve-btn");
    approveBtn.dataset.checkpoint = active.id;
    approveBtn.addEventListener("click", () => {
      if (typeof onApprove === "function") onApprove(active.id, approveBtn);
    });
    actions.appendChild(approveBtn);

    const inspectBtn = makeEl(doc, "button", "sm ghost", `Inspect ${active.short_label}`);
    inspectBtn.type = "button";
    inspectBtn.setAttribute("data-testid", "checkpoint-inspect-btn");
    inspectBtn.addEventListener("click", () => {
      if (typeof onInspect === "function") onInspect(active);
    });
    actions.appendChild(inspectBtn);

    if (active.id === "cad_approval" && typeof onRequestChanges === "function") {
      const reqBtn = makeEl(doc, "button", "sm ghost", "Request CAD Changes");
      reqBtn.type = "button";
      reqBtn.setAttribute("data-testid", "checkpoint-request-changes-btn");
      reqBtn.addEventListener("click", () => onRequestChanges(active));
      actions.appendChild(reqBtn);
    }

    bannerEl.replaceChildren(left, actions);
    return;
  }

  // Compact gate status strip when checkpoints are enabled and none is currently blocking
  bannerEl.className = "ai-rig-banner checkpoint-banner is-compact";
  bannerEl.setAttribute("role", "region");
  const stripLeft = makeEl(doc, "div", "checkpoint-strip-left");
  stripLeft.appendChild(makeEl(doc, "span", "checkpoint-strip-label", "Checkpoints"));
  for (const g of enabledGates) {
    const cls = g.green ? "b-pass" : "b-muted";
    const symbol = g.green ? "✓" : "○";
    const pillText = `${symbol} ${g.short_label}${g.stale ? " (stale)" : ""}`;
    const pillBtn = makeEl(doc, "button", `badge ${cls} checkpoint-gate-pill`, pillText);
    pillBtn.type = "button";
    pillBtn.setAttribute("data-testid", `checkpoint-pill-${g.id}`);
    pillBtn.title = g.green
      ? `${g.label} is approved (click to reset)`
      : `Click to inspect ${g.short_label}`;
    pillBtn.addEventListener("click", () => {
      if (g.green && typeof onReset === "function") onReset(g.id, pillBtn);
      else if (typeof onInspect === "function") onInspect(g);
    });
    stripLeft.appendChild(pillBtn);
  }
  bannerEl.replaceChildren(stripLeft);
}
