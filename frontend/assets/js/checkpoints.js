// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pre-Flight Workflow Checkpoints (approval gates) & Adaptive Post-Run Pipelines
 * selector for OrbitScan Studio.
 *
 * Renders:
 * - Checkpoints in compact 4-pill bar (`layout: "pills"`) or 2-col grid (`layout: "grid"`)
 * - Adaptive 1-row Post-Run Pipelines hybrid selector (`Auto (N armed)` / `None` / `Custom…`)
 * - Cross-stage Checkpoint Approval Banner & Compact Gate Status Strip
 * - Accessible info tooltips with outside-click/tap and Escape dismissal
 *
 * Security invariant: strictly uses createElement / textContent / replaceChildren.
 */

export const WORKFLOW_CHECKPOINTS = Object.freeze([
  Object.freeze({
    id: "scan_approval",
    label: "Approve Scan Photos",
    short_label: "Scan",
    step_label: "Scan → 3D Mesh",
    tooltip:
      "Requires human approval of captured scan photos before 3D mesh reconstruction runs (applies to both automatic and manual runs).",
    inspect_stage: 1,
    inspect_layer: "raw",
  }),
  Object.freeze({
    id: "mesh_approval",
    label: "Approve 3D Mesh",
    short_label: "3D Mesh",
    step_label: "3D Mesh → AI CAD",
    tooltip:
      "Requires human approval of the reconstructed 3D mesh before AI Mesh → CAD or scan extensions run (applies to both automatic and manual runs).",
    inspect_stage: 1,
    inspect_layer: "raw",
  }),
  Object.freeze({
    id: "cad_approval",
    label: "Approve Final CAD",
    short_label: "CAD",
    step_label: "CAD → Extensions",
    tooltip:
      "Requires human approval of the finalized CAD output before any extensions run (applies to both automatic and manual runs).",
    inspect_stage: 3,
    inspect_layer: "cad",
  }),
  Object.freeze({
    id: "print_approval",
    label: "Approve Print Dispatch",
    short_label: "Print",
    step_label: "Print Dispatch",
    tooltip:
      "Requires human approval before sending or starting a print on your 3D printer (applies to both automatic and manual runs).",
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

export const AUTO_PRINT_PIPELINE_ID = "__auto_print__";

export const DEFAULT_PIPELINE_OVERRIDES = Object.freeze({
  mode: "auto",
  include_ids: Object.freeze([]),
  exclude_ids: Object.freeze([]),
});

export const SKIP_AUTO_PIPELINES_SPEC = Object.freeze({
  id: "skip_auto_pipelines",
  label: "None (Manual only) — skip automatic pipelines",
  step_label: "Override automatic triggers for this project",
  tooltip:
    "Skips all automatic and event-triggered extensions, pipelines, and auto-print dispatch for this project. You can still run them manually.",
});

const CHECKPOINT_BAR_TOOLTIP =
  "Pause for human approval before selected stages proceed. Checkpoints apply to both automatic and manual runs (Scan photos, 3D Mesh, finalized CAD output before any extensions run, and Print Dispatch).";

const VALID_OVERRIDE_MODES = new Set(["auto", "none", "custom"]);

function normalizeIdList(raw, maxLen = 50) {
  if (!Array.isArray(raw)) return [];
  const seen = new Set();
  const out = [];
  for (const entry of raw) {
    const id = String(entry || "").trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    out.push(id);
    if (out.length >= maxLen) break;
  }
  return out;
}

export function normalizePipelineOverrides(raw, skipAutoPipelines = undefined) {
  const src = raw && typeof raw === "object" ? raw : null;
  let mode = src && VALID_OVERRIDE_MODES.has(String(src.mode || "").toLowerCase())
    ? String(src.mode).toLowerCase()
    : null;
  if (!mode) {
    mode = skipAutoPipelines === true ? "none" : "auto";
  } else if (skipAutoPipelines === true && !src?.mode) {
    mode = "none";
  }
  return {
    mode,
    include_ids: normalizeIdList(src?.include_ids, 50),
    exclude_ids: normalizeIdList(src?.exclude_ids, 50),
  };
}

export function getArmedAutoPipelines(pipelines = [], { autoPrintArmed = false } = {}) {
  const list = Array.isArray(pipelines) ? pipelines : [];
  const armed = [];
  for (const pl of list) {
    if (!pl || !pl.id) continue;
    const t = String(pl.trigger?.type || "manual").toLowerCase();
    if (t === "on_scan_complete" || t === "on_cad_complete") {
      armed.push({
        id: String(pl.id),
        name: String(pl.name || pl.id),
        triggerType: t,
        triggerLabel: t === "on_scan_complete" ? "On Scan" : "On CAD",
        isAutoPrint: false,
      });
    }
  }
  if (autoPrintArmed) {
    armed.push({
      id: AUTO_PRINT_PIPELINE_ID,
      name: "Auto-Print Dispatch",
      triggerType: "on_cad_complete",
      triggerLabel: "Auto-Print",
      isAutoPrint: true,
    });
  }
  return armed;
}

export function summarizePostRunPipelines(overridesRaw, pipelines = [], { autoPrintArmed = false } = {}) {
  const ov = normalizePipelineOverrides(overridesRaw);
  const armed = getArmedAutoPipelines(pipelines, { autoPrintArmed });
  if (ov.mode === "none") {
    return "All automatic pipelines paused for this project — run manually in Extensions.";
  }
  const byId = new Map();
  for (const p of Array.isArray(pipelines) ? pipelines : []) {
    if (p?.id) byId.set(String(p.id), p);
  }
  const activeScan = [];
  const activeCad = [];
  const activeManual = [];

  if (ov.mode === "auto") {
    for (const item of armed) {
      if (item.triggerType === "on_scan_complete") activeScan.push(item.name);
      else activeCad.push(item.name);
    }
  } else {
    const excluded = new Set(ov.exclude_ids);
    const included = new Set(ov.include_ids);
    for (const item of armed) {
      if (excluded.has(item.id)) continue;
      if (item.triggerType === "on_scan_complete") activeScan.push(item.name);
      else activeCad.push(item.name);
    }
    for (const incId of included) {
      const pl = byId.get(incId);
      if (pl && String(pl.trigger?.type || "manual").toLowerCase() === "manual") {
        activeManual.push(String(pl.name || pl.id));
      }
    }
  }

  const parts = [];
  if (activeScan.length) parts.push(`On Scan: ${activeScan.join(", ")}`);
  if (activeCad.length) parts.push(`On CAD: ${activeCad.join(", ")}`);
  if (activeManual.length) parts.push(`Opt-in: ${activeManual.join(", ")}`);
  if (!parts.length) return "None selected for this project.";
  return parts.join(" · ");
}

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
          required_gates: Array.isArray(entry.required_gates)
            ? entry.required_gates.filter((id) => typeof id === "string" && id.trim())
            : (Array.isArray(entry.unapproved_gates)
              ? entry.unapproved_gates.filter((id) => typeof id === "string" && id.trim())
              : []),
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
          required_gates: [],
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
      stale: Boolean(stored.stale),
      has_output: false,
      reason: enabled && status === "waiting_approval" ? String(stored.reason || "") : "",
      required_gates: enabled && status === "waiting_approval" && Array.isArray(stored.required_gates)
        ? stored.required_gates.filter((id) => typeof id === "string" && id.trim())
        : [],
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

const boundTooltipDocs = new WeakSet();

function ensureDocumentTooltipDismiss(d) {
  if (!d || typeof d.addEventListener !== "function" || boundTooltipDocs.has(d)) return;
  boundTooltipDocs.add(d);
  d.addEventListener("click", (ev) => {
    const target = ev?.target;
    const insideTip = typeof target?.closest === "function" ? target.closest(".os-info-tip") : null;
    if (!insideTip) {
      closeOpenTooltips(d, null);
    }
  });
  d.addEventListener("keydown", (ev) => {
    if (ev?.key === "Escape") {
      closeOpenTooltips(d, null);
    }
  });
}

/**
 * Create an accessible info icon ("i") with hover, focus, click-to-toggle,
 * outside-click/tap dismiss, and Escape-dismiss tooltip bubble.
 * Intentionally omits `btn.title` to avoid double native OS tooltips.
 */
export function createInfoTooltipNode(doc, { id = "", text = "", ariaLabel = "More information" } = {}) {
  const d = doc;
  ensureDocumentTooltipDismiss(d);
  const wrap = makeEl(d, "span", "os-info-tip");

  const btn = makeEl(d, "button", "os-info-btn");
  btn.type = "button";
  btn.setAttribute("aria-label", String(ariaLabel || "More information"));
  btn.setAttribute("aria-expanded", "false");
  if (id) btn.setAttribute("aria-describedby", id);

  const glyph = makeEl(d, "span", "os-info-glyph", "i");
  glyph.setAttribute("aria-hidden", "true");
  btn.appendChild(glyph);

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
 * Render the 4 Workflow Checkpoint toggles into `containerEl`.
 * - `layout: "pills"` renders the compact 1-row 4-pill toggle bar for Stage 1 Execution card.
 * - `layout: "grid"` renders the full 2x2 checkbox grid with per-gate tooltips (Pre-Flight modal).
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
    layout = "grid",
    showSkipAutoPipelines = false,
    skipAutoPipelines = false,
    onSkipAutoPipelinesChange = null,
  } = {}
) {
  if (!doc || !containerEl) return;
  const current = normalizeCheckpoints(values);

  if (layout === "pills") {
    const bar = makeEl(doc, "div", "checkpoint-pill-bar");
    bar.setAttribute("data-testid", `${idPrefix}-pill-bar`);

    for (const spec of WORKFLOW_CHECKPOINTS) {
      const checked = Boolean(current[spec.id]);
      const gateInfo = statusByGate && statusByGate[spec.id];
      const isStale = Boolean(gateInfo?.enabled && gateInfo.stale);
      const isApproved = Boolean(gateInfo?.enabled && gateInfo.status === "approved" && gateInfo.green && !isStale);
      const isWaiting = Boolean(gateInfo?.enabled && gateInfo.status === "waiting_approval");

      let pillTone = "";
      if (checked) {
        if (isApproved) pillTone = " is-approved";
        else if (isStale || isWaiting) pillTone = " is-warn";
        else pillTone = " is-enabled";
      }

      const pill = makeEl(doc, "label", `checkpoint-pill-item${pillTone}`);
      pill.dataset.checkpoint = spec.id;
      const chkId = `${idPrefix}_${spec.id}`;
      pill.setAttribute("for", chkId);

      const chk = makeEl(doc, "input", "checkpoint-pill-chk");
      chk.type = "checkbox";
      chk.id = chkId;
      chk.checked = checked;
      chk.disabled = Boolean(disabled);
      chk.dataset.checkpoint = spec.id;
      chk.setAttribute("data-testid", `${idPrefix}-${spec.id}`);
      chk.setAttribute("aria-label", spec.label);

      chk.addEventListener("change", () => {
        const next = normalizeCheckpoints({
          ...current,
          [spec.id]: Boolean(chk.checked),
        });
        if (typeof onChange === "function") onChange(next, spec.id, Boolean(chk.checked));
      });

      const dotText = !checked ? "" : (isApproved ? "✓" : (isStale ? "↻" : (isWaiting ? "!" : "•")));
      pill.appendChild(chk);
      if (dotText) {
        const statusEl = makeEl(doc, "span", "checkpoint-pill-state", dotText);
        statusEl.setAttribute("aria-hidden", "true");
        pill.appendChild(statusEl);
      }
      pill.appendChild(makeEl(doc, "span", "checkpoint-pill-label", spec.short_label));
      bar.appendChild(pill);
    }

    const barTip = createInfoTooltipNode(doc, {
      id: `${idPrefix}_tip_bar`,
      text: CHECKPOINT_BAR_TOOLTIP,
      ariaLabel: "About workflow approval checkpoints",
    });
    bar.appendChild(barTip);
    containerEl.replaceChildren(bar);
    return;
  }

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
      if (gateInfo.stale) {
        badgeCls = "b-warn";
        badgeText = "Re-approve";
      } else if (gateInfo.status === "approved" && gateInfo.green) {
        badgeCls = "b-pass";
        badgeText = "Approved ✓";
      } else if (gateInfo.status === "waiting_approval") {
        badgeCls = "b-warn";
        badgeText = "Waiting";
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
      ovRight.appendChild(makeEl(doc, "span", "badge b-warn checkpoint-gate-pill", "Manual Only"));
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
 * Adaptive 1-Row Hybrid Post-Run Pipelines Selector (Option C):
 * - 0 armed globally -> quiet 1-line "None armed · Configure in Extensions →"
 * - >=1 armed globally -> 1-row selector (Auto / None / Custom…) + live 1-line preview
 *   + expandable inline checkboxes in Custom mode (including __auto_print__ & manual opt-in).
 */
export function renderPostRunPipelinesSelector(
  doc,
  containerEl,
  {
    pipelines = [],
    autoPrintArmed = false,
    pipelineOverrides = null,
    skipAutoPipelines = false,
    disabled = false,
    onChange = null,
    onOpenExtensions = null,
  } = {}
) {
  if (!doc || !containerEl) return;
  const ov = normalizePipelineOverrides(pipelineOverrides, skipAutoPipelines);
  const allPipelines = Array.isArray(pipelines) ? pipelines.filter((p) => p && p.id) : [];
  const armed = getArmedAutoPipelines(allPipelines, { autoPrintArmed });
  const manualPipelines = allPipelines.filter(
    (p) => !["on_scan_complete", "on_cad_complete"].includes(String(p.trigger?.type || "manual").toLowerCase())
  );

  if (armed.length === 0 && ov.mode !== "custom" && ov.include_ids.length === 0) {
    const quiet = makeEl(doc, "div", "post-run-quiet-row");
    quiet.setAttribute("data-testid", "s1-post-run-quiet");
    const left = makeEl(doc, "span", "post-run-quiet-label");
    left.appendChild(makeEl(doc, "strong", "", "Post-Run Pipelines: "));
    left.appendChild(makeEl(doc, "span", "s1-hint", "None armed"));
    quiet.appendChild(left);

    const cfgBtn = makeEl(doc, "button", "s3-refresh-link", "Configure in Extensions →");
    cfgBtn.type = "button";
    cfgBtn.setAttribute("data-testid", "s1-configure-pipelines-btn");
    cfgBtn.addEventListener("click", () => {
      if (typeof onOpenExtensions === "function") onOpenExtensions();
    });
    quiet.appendChild(cfgBtn);
    containerEl.replaceChildren(quiet);
    return;
  }

  const wrap = makeEl(doc, "div", "post-run-hybrid");
  wrap.setAttribute("data-testid", "s1-post-run-hybrid");

  const topRow = makeEl(doc, "div", "post-run-top-row");
  const lbl = makeEl(doc, "label", "s1-ap-label", "Post-Run Pipelines");
  lbl.setAttribute("for", "s1PostRunMode");
  topRow.appendChild(lbl);

  const sel = makeEl(doc, "select", "post-run-select");
  sel.id = "s1PostRunMode";
  sel.disabled = Boolean(disabled);
  sel.setAttribute("data-testid", "s1-post-run-mode");

  const opts = [
    ["auto", armed.length > 0 ? `Auto (${armed.length} armed)` : "Auto (None armed)"],
    ["none", "None (Manual only)"],
    ["custom", "Custom for this project…"],
  ];
  for (const [val, text] of opts) {
    const opt = makeEl(doc, "option", "", text);
    opt.value = val;
    sel.appendChild(opt);
  }
  sel.value = ov.mode;

  const emit = (nextOv) => {
    const clean = normalizePipelineOverrides(nextOv);
    if (typeof onChange === "function") {
      onChange({
        skip_auto_pipelines: clean.mode === "none",
        pipeline_overrides: clean,
      });
    }
  };

  sel.addEventListener("change", () => {
    const nextMode = VALID_OVERRIDE_MODES.has(sel.value) ? sel.value : "auto";
    emit({
      mode: nextMode,
      include_ids: nextMode === "custom" ? ov.include_ids : [],
      exclude_ids: nextMode === "custom" ? ov.exclude_ids : [],
    });
  });

  topRow.appendChild(sel);
  wrap.appendChild(topRow);

  const previewText = summarizePostRunPipelines(ov, allPipelines, { autoPrintArmed });
  const previewEl = makeEl(doc, "div", "s1-hint post-run-preview", previewText);
  previewEl.setAttribute("data-testid", "s1-post-run-preview");
  wrap.appendChild(previewEl);

  if (ov.mode === "custom") {
    const customList = makeEl(doc, "div", "post-run-custom-list");
    customList.setAttribute("data-testid", "s1-post-run-custom-list");
    const excludedSet = new Set(ov.exclude_ids);
    const includedSet = new Set(ov.include_ids);

    for (const item of armed) {
      const row = makeEl(doc, "label", "post-run-custom-item");
      const chk = makeEl(doc, "input");
      chk.type = "checkbox";
      chk.disabled = Boolean(disabled);
      chk.checked = !excludedSet.has(item.id);
      chk.dataset.pipelineId = item.id;
      chk.setAttribute("data-testid", `s1-pipe-ov-${item.id}`);
      chk.addEventListener("change", () => {
        const nextEx = new Set(ov.exclude_ids);
        if (chk.checked) nextEx.delete(item.id);
        else nextEx.add(item.id);
        emit({ ...ov, mode: "custom", exclude_ids: [...nextEx] });
      });
      row.appendChild(chk);
      row.appendChild(makeEl(doc, "span", "post-run-custom-name", item.name));
      row.appendChild(makeEl(doc, "span", `badge ${item.isAutoPrint ? "b-warn" : "b-a"}`, item.triggerLabel));
      customList.appendChild(row);
    }

    for (const pl of manualPipelines) {
      const pid = String(pl.id);
      const row = makeEl(doc, "label", "post-run-custom-item");
      const chk = makeEl(doc, "input");
      chk.type = "checkbox";
      chk.disabled = Boolean(disabled);
      chk.checked = includedSet.has(pid);
      chk.dataset.pipelineId = pid;
      chk.setAttribute("data-testid", `s1-pipe-ov-${pid}`);
      chk.addEventListener("change", () => {
        const nextInc = new Set(ov.include_ids);
        if (chk.checked) nextInc.add(pid);
        else nextInc.delete(pid);
        emit({ ...ov, mode: "custom", include_ids: [...nextInc] });
      });
      row.appendChild(chk);
      row.appendChild(makeEl(doc, "span", "post-run-custom-name", String(pl.name || pid)));
      row.appendChild(makeEl(doc, "span", "badge b-muted", "Manual"));
      customList.appendChild(row);
    }

    if (!armed.length && !manualPipelines.length) {
      customList.appendChild(makeEl(doc, "span", "s1-hint", "No saved pipelines yet — create one in Extensions."));
    }
    wrap.appendChild(customList);
  }

  containerEl.replaceChildren(wrap);
}

const confirmResetGateByBanner = new WeakMap();

/**
 * Render the cross-stage Workflow Checkpoints approval banner / compact gate strip.
 * - Full alert card when any gate is `waiting_approval` or in `blockedGates`
 *   - Supports multi-gate `unapproved_gates` via single "✓ Approve X & Y" button sending `{ alsoApprove }`
 *   - Includes compact 1-line mobile summary for `< 640 px`
 * - Compact green/amber gate strip when >= 1 gate is checked
 *   - Stale gates show amber `b-warn` + `↻ <Name> (re-approve)`
 *   - Approved pills require explicit inline confirmation before resetting
 * - Hidden when no checkpoints are enabled
 */
export function renderCheckpointApprovalBanner(
  doc,
  bannerEl,
  {
    session = null,
    busyGate = null,
    blockedGates = [],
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
    confirmResetGateByBanner.delete(bannerEl);
    bannerEl.hidden = true;
    bannerEl.replaceChildren();
    return;
  }

  const waitingGates = enabledGates.filter((g) => g.status === "waiting_approval");
  const blockedIdSet = new Set(
    (Array.isArray(blockedGates) ? blockedGates : []).map((id) => String(id || "").trim()).filter(Boolean)
  );
  for (const wg of waitingGates) {
    const persisted = [
      ...(Array.isArray(wg.required_gates) ? wg.required_gates : []),
      ...(Array.isArray(wg.unapproved_gates) ? wg.unapproved_gates : []),
    ];
    for (const gid of persisted) {
      const clean = String(gid || "").trim();
      if (clean) blockedIdSet.add(clean);
    }
  }
  const blockedUnapproved = enabledGates.filter((g) => blockedIdSet.has(g.id) && (!g.green || g.stale));

  const targetGates = [];
  const seenTarget = new Set();
  for (const g of [...waitingGates, ...blockedUnapproved]) {
    if (!seenTarget.has(g.id)) {
      seenTarget.add(g.id);
      targetGates.push(g);
    }
  }

  bannerEl.hidden = false;

  if (targetGates.length > 0) {
    confirmResetGateByBanner.delete(bannerEl);
    const active = targetGates[0];
    const extraApproveIds = targetGates.slice(1).map((g) => g.id);
    const multiApprove = targetGates.length > 1;
    const activePos = enabledGates.findIndex((g) => g.id === active.id) + 1;

    bannerEl.className = "ai-rig-banner tone-warn checkpoint-banner is-waiting";
    bannerEl.setAttribute("role", "alert");

    const left = makeEl(doc, "div", "checkpoint-banner-left");
    left.appendChild(makeEl(doc, "span", "checkpoint-banner-icon", "🚦"));

    const copy = makeEl(doc, "div", "checkpoint-banner-copy");
    const headRow = makeEl(doc, "div", "checkpoint-banner-head");
    headRow.appendChild(
      makeEl(doc, "span", "checkpoint-banner-title", `CHECKPOINT APPROVAL REQUIRED · ${active.step_label.toUpperCase()}`)
    );
    headRow.appendChild(makeEl(doc, "span", "badge b-warn", "Paused"));
    if (targetGates.length > 1) {
      headRow.appendChild(makeEl(doc, "span", "badge b-muted", `+${targetGates.length - 1} more`));
    }
    copy.appendChild(headRow);

    const reasonText =
      active.reason || `Approve ${active.short_label} output before OrbitScan continues.`;
    const msgEl = makeEl(doc, "div", "checkpoint-banner-msg", reasonText);
    msgEl.setAttribute("data-testid", "checkpoint-banner-message");
    copy.appendChild(msgEl);

    const queuedCount = Array.isArray(active.pending_actions) ? active.pending_actions.length : 0;
    const mobileBits = [];
    if (queuedCount > 0) mobileBits.push(`${queuedCount} queued`);
    mobileBits.push(`${active.short_label} ${activePos}/${enabledGates.length}`);
    if (multiApprove) mobileBits.push(`+${extraApproveIds.length} gate${extraApproveIds.length === 1 ? "" : "s"}`);
    const mobileSummary = makeEl(doc, "div", "checkpoint-mobile-summary", mobileBits.join(" · "));
    mobileSummary.setAttribute("data-testid", "checkpoint-mobile-summary");
    copy.appendChild(mobileSummary);

    if (queuedCount > 0) {
      const queuedWrap = makeEl(doc, "div", "ai-rig-chips");
      for (const act of active.pending_actions.slice(0, 4)) {
        queuedWrap.appendChild(makeEl(doc, "span", "ai-rig-chip", `Queued: ${act.label || act.kind}`));
      }
      copy.appendChild(queuedWrap);
    }

    const pillsRow = makeEl(doc, "div", "checkpoint-pills-row");
    for (const g of enabledGates) {
      const isStale = Boolean(g.stale);
      const isApproved = Boolean(g.green) && !isStale;
      const cls = isStale
        ? "b-warn"
        : (isApproved ? "b-pass" : (g.status === "waiting_approval" || seenTarget.has(g.id) ? "b-warn" : "b-muted"));
      const symbol = isStale ? "↻" : (isApproved ? "✓" : "○");
      const pill = makeEl(doc, "span", `badge ${cls} checkpoint-gate-pill`, `${symbol} ${g.short_label}`);
      pill.setAttribute("data-testid", `checkpoint-pill-${g.id}`);
      pillsRow.appendChild(pill);
    }
    copy.appendChild(pillsRow);
    left.appendChild(copy);

    const actions = makeEl(doc, "div", "checkpoint-banner-actions");
    const approveLabel = busyGate === active.id
      ? "Approving…"
      : (multiApprove
          ? `✓ Approve ${targetGates.map((g) => g.short_label).join(" & ")}`
          : "✓ Approve & Continue");
    const approveBtn = makeEl(doc, "button", "sm emerald checkpoint-approve-cta", approveLabel);
    approveBtn.type = "button";
    approveBtn.disabled = busyGate === active.id;
    approveBtn.setAttribute("data-testid", "checkpoint-approve-btn");
    approveBtn.dataset.checkpoint = active.id;
    if (extraApproveIds.length) approveBtn.dataset.alsoApprove = extraApproveIds.join(",");
    approveBtn.addEventListener("click", () => {
      if (typeof onApprove === "function") {
        onApprove(active.id, approveBtn, { alsoApprove: extraApproveIds });
      }
    });
    actions.appendChild(approveBtn);

    const inspectBtn = makeEl(doc, "button", "sm ghost checkpoint-inspect-cta", `Inspect ${active.short_label}`);
    inspectBtn.type = "button";
    inspectBtn.setAttribute("data-testid", "checkpoint-inspect-btn");
    inspectBtn.addEventListener("click", () => {
      if (typeof onInspect === "function") onInspect(active);
    });
    actions.appendChild(inspectBtn);

    if (active.id === "cad_approval" && typeof onRequestChanges === "function") {
      const reqBtn = makeEl(doc, "button", "sm ghost checkpoint-req-changes-cta", "Request CAD Changes");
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
  const confirmingId = confirmResetGateByBanner.get(bannerEl) || null;
  const rerenderCompact = () => renderCheckpointApprovalBanner(doc, bannerEl, {
    session,
    busyGate,
    blockedGates,
    onApprove,
    onInspect,
    onRequestChanges,
    onReset,
  });

  const stripLeft = makeEl(doc, "div", "checkpoint-strip-left");
  stripLeft.appendChild(makeEl(doc, "span", "checkpoint-strip-label", "Checkpoints"));
  for (const g of enabledGates) {
    const isStale = Boolean(g.stale);
    const isApproved = Boolean(g.green) && !isStale;
    const cls = isStale ? "b-warn" : (isApproved ? "b-pass" : "b-muted");
    const symbol = isStale ? "↻" : (isApproved ? "✓" : "○");
    const pillText = `${symbol} ${g.short_label}${isStale ? " (re-approve)" : ""}`;

    if (isApproved && confirmingId === g.id) {
      const confirmWrap = makeEl(doc, "span", "checkpoint-reset-confirm");
      confirmWrap.setAttribute("data-testid", `checkpoint-reset-confirm-${g.id}`);
      confirmWrap.appendChild(makeEl(doc, "span", "checkpoint-reset-prompt", `Reset ${g.short_label}?`));
      const yesBtn = makeEl(doc, "button", "sm danger checkpoint-reset-yes", "Reset");
      yesBtn.type = "button";
      yesBtn.setAttribute("data-testid", `checkpoint-reset-yes-${g.id}`);
      yesBtn.addEventListener("click", () => {
        confirmResetGateByBanner.delete(bannerEl);
        if (typeof onReset === "function") onReset(g.id, yesBtn);
        rerenderCompact();
      });
      const noBtn = makeEl(doc, "button", "sm ghost checkpoint-reset-cancel", "Cancel");
      noBtn.type = "button";
      noBtn.setAttribute("data-testid", `checkpoint-reset-cancel-${g.id}`);
      noBtn.addEventListener("click", () => {
        confirmResetGateByBanner.delete(bannerEl);
        rerenderCompact();
      });
      confirmWrap.appendChild(yesBtn);
      confirmWrap.appendChild(noBtn);
      stripLeft.appendChild(confirmWrap);
      continue;
    }

    const pillBtn = makeEl(doc, "button", `badge ${cls} checkpoint-gate-pill`, pillText);
    pillBtn.type = "button";
    pillBtn.setAttribute("data-testid", `checkpoint-pill-${g.id}`);
    pillBtn.title = isApproved
      ? `${g.label} is approved (click to reset approval)`
      : (isStale ? `${g.label} output changed — click to inspect and re-approve` : `Click to inspect ${g.short_label}`);
    pillBtn.addEventListener("click", () => {
      if (isApproved && typeof onReset === "function") {
        confirmResetGateByBanner.set(bannerEl, g.id);
        rerenderCompact();
      } else if (typeof onInspect === "function") {
        onInspect(g);
      }
    });
    stripLeft.appendChild(pillBtn);
  }
  bannerEl.replaceChildren(stripLeft);
}
