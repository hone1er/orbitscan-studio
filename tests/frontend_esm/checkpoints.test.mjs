// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  AUTO_PRINT_PIPELINE_ID,
  DEFAULT_CHECKPOINTS,
  SKIP_AUTO_PIPELINES_SPEC,
  WORKFLOW_CHECKPOINTS,
  countEnabledCheckpoints,
  createInfoTooltipNode,
  normalizeCheckpoints,
  normalizePipelineOverrides,
  renderCheckpointApprovalBanner,
  renderCheckpointsFieldset,
  renderPostRunPipelinesSelector,
  resolveCheckpointSummary,
  summarizeEnabledCheckpoints,
} from "../../frontend/assets/js/checkpoints.js";
import {
  createPreflightModalController,
  normalizeStudioDefaults,
} from "../../frontend/assets/js/preflight_modal.js";

function createFakeDom() {
  class FakeClassList {
    constructor(el) {
      this._el = el;
    }
    _set() {
      return new Set(String(this._el.className || "").split(/\s+/).filter(Boolean));
    }
    _write(set) {
      this._el.className = [...set].join(" ");
    }
    add(...names) {
      const s = this._set();
      names.forEach((n) => s.add(n));
      this._write(s);
    }
    remove(...names) {
      const s = this._set();
      names.forEach((n) => s.delete(n));
      this._write(s);
    }
    contains(name) {
      return this._set().has(name);
    }
    toggle(name, force) {
      const s = this._set();
      const next = force === undefined ? !s.has(name) : Boolean(force);
      if (next) s.add(name);
      else s.delete(name);
      this._write(s);
      return next;
    }
  }

  class FakeElement {
    constructor(tag) {
      this.nodeType = 1;
      this.tagName = String(tag).toUpperCase();
      this.className = "";
      this.classList = new FakeClassList(this);
      this.id = "";
      this.type = "";
      this.title = "";
      this.value = "";
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.dataset = {};
      this.attributes = Object.create(null);
      this.children = [];
      this._textContent = "";
      this._listeners = new Map();
    }
    set innerHTML(_v) {
      throw new Error("raw HTML assignment is strictly forbidden");
    }
    get textContent() {
      if (this.children.length) return this.children.map((c) => c.textContent).join("");
      return this._textContent;
    }
    set textContent(v) {
      this.children = [];
      this._textContent = String(v ?? "");
    }
    setAttribute(k, v) {
      this.attributes[String(k)] = String(v);
    }
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null;
    }
    appendChild(child) {
      this.children.push(child);
      return child;
    }
    replaceChildren(...nodes) {
      this.children = [...nodes];
      this._textContent = "";
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, []);
      this._listeners.get(type).push(fn);
    }
    dispatch(type, extra = {}) {
      let stopped = false;
      let prevented = false;
      const ev = {
        type,
        currentTarget: this,
        target: extra.target || this,
        stopPropagation() { stopped = true; },
        preventDefault() { prevented = true; },
        get defaultPrevented() { return prevented; },
        get propagationStopped() { return stopped; },
        ...extra,
      };
      for (const fn of this._listeners.get(type) || []) fn(ev);
      return ev;
    }
    click() {
      if (this.disabled) return null;
      return this.dispatch("click");
    }
    focus() {}
    blur() {}
    findAll(pred) {
      const out = [];
      const walk = (n) => {
        if (!n || n.nodeType !== 1) return;
        if (pred(n)) out.push(n);
        for (const c of n.children || []) walk(c);
      };
      walk(this);
      return out;
    }
    byId(id) {
      return this.findAll((n) => n.id === id)[0] || null;
    }
    querySelector(sel) {
      if (sel.startsWith(".")) {
        const cls = sel.slice(1);
        return this.findAll((n) => n.classList.contains(cls))[0] || null;
      }
      return null;
    }
  }

  const root = new FakeElement("body");
  const docListeners = new Map();
  return {
    createElement: (tag) => new FakeElement(tag),
    addEventListener: (type, fn) => {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    dispatchDoc: (type, ev = {}) => {
      for (const fn of docListeners.get(type) || []) fn(ev);
    },
    querySelectorAll: (sel) => {
      if (sel === ".os-info-tip.is-open") {
        return root.findAll((n) => n.classList.contains("os-info-tip") && n.classList.contains("is-open"));
      }
      return [];
    },
    root,
  };
}

describe("checkpoints helpers", () => {
  it("defines all 4 ordered workflow gates with concise action-first labels and auto+manual tooltip copy", () => {
    assert.deepEqual(
      WORKFLOW_CHECKPOINTS.map((c) => c.id),
      ["scan_approval", "mesh_approval", "cad_approval", "print_approval"]
    );
    const cad = WORKFLOW_CHECKPOINTS.find((c) => c.id === "cad_approval");
    assert.equal(cad.label, "Approve Final CAD");
    assert.ok(cad.tooltip.includes("finalized CAD output before any extensions run"));
    assert.ok(cad.tooltip.includes("both automatic and manual runs"));
    assert.deepEqual(normalizeCheckpoints({ cad_approval: true, bad: true }), {
      scan_approval: false,
      mesh_approval: false,
      cad_approval: true,
      print_approval: false,
    });
    assert.equal(countEnabledCheckpoints({ cad_approval: true }), 1);
    assert.equal(summarizeEnabledCheckpoints({ cad_approval: true }), "Checkpoint: CAD");
    assert.equal(summarizeEnabledCheckpoints({ scan_approval: true, cad_approval: true }), "2 Checkpoints");
    assert.equal(summarizeEnabledCheckpoints(DEFAULT_CHECKPOINTS), "");

    assert.deepEqual(normalizePipelineOverrides(null, true), { mode: "none", include_ids: [], exclude_ids: [] });
    assert.deepEqual(normalizePipelineOverrides({ mode: "custom", exclude_ids: [AUTO_PRINT_PIPELINE_ID, AUTO_PRINT_PIPELINE_ID], include_ids: ["p1"] }), {
      mode: "custom",
      include_ids: ["p1"],
      exclude_ids: [AUTO_PRINT_PIPELINE_ID],
    });
  });
});

describe("checkpoints UI components", () => {
  it("renders checkboxes with accessible info icons/tooltips and click stops propagation", () => {
    const doc = createFakeDom();
    const container = doc.createElement("div");
    let changed = null;
    renderCheckpointsFieldset(doc, container, {
      idPrefix: "s1Chk",
      values: { cad_approval: true },
      statusByGate: resolveCheckpointSummary({
        auto_pipeline: { checkpoints: { cad_approval: true } },
        workflow_checkpoints: { cad_approval: { status: "approved" } },
      }),
      onChange: (next, gateId, checked) => {
        changed = { next, gateId, checked };
      },
    });

    const checkboxes = container.findAll((n) => n.tagName === "INPUT" && n.type === "checkbox");
    assert.equal(checkboxes.length, 4);
    assert.equal(container.byId("s1Chk_cad_approval").checked, true);
    assert.equal(container.byId("s1Chk_scan_approval").checked, false);

    const tipBtn = container.findAll((n) => n.classList.contains("os-info-btn"))[2];
    const tipWrap = container.findAll((n) => n.classList.contains("os-info-tip"))[2];
    const ev = tipBtn.click();
    assert.equal(ev.defaultPrevented, true);
    assert.equal(ev.propagationStopped, true);
    assert.equal(tipWrap.classList.contains("is-open"), true);
    assert.equal(tipBtn.getAttribute("aria-expanded"), "true");

    const bubble = container.byId("s1Chk_tip_cad_approval");
    assert.equal(bubble.getAttribute("role"), "tooltip");
    assert.ok(bubble.textContent.includes("finalized CAD output before any extensions run"));

    const scanChk = container.byId("s1Chk_scan_approval");
    scanChk.checked = true;
    scanChk.dispatch("change");
    assert.equal(changed.gateId, "scan_approval");
    assert.equal(changed.checked, true);
    assert.equal(changed.next.cad_approval, true);
    assert.equal(changed.next.scan_approval, true);

    const singleTip = createInfoTooltipNode(doc, { id: "t1", text: "Hello tip" });
    doc.root.appendChild(singleTip);
    const singleBtn = singleTip.findAll((n) => n.classList.contains("os-info-btn"))[0];
    assert.equal(singleBtn.title, "");
    singleBtn.click();
    assert.equal(singleTip.classList.contains("is-open"), true);
    doc.dispatchDoc("click", { target: doc.root });
    assert.equal(singleTip.classList.contains("is-open"), false);
    singleBtn.click();
    assert.equal(singleTip.classList.contains("is-open"), true);
    singleBtn.dispatch("keydown", { key: "Escape" });
    assert.equal(singleTip.classList.contains("is-open"), false);
  });

  it("renders compact 4-pill bar and adaptive Post-Run Pipelines hybrid selector", () => {
    const doc = createFakeDom();
    const pillsHost = doc.createElement("div");
    let pillChange = null;
    renderCheckpointsFieldset(doc, pillsHost, {
      idPrefix: "s1Chk",
      layout: "pills",
      values: { scan_approval: true, cad_approval: true },
      statusByGate: resolveCheckpointSummary({
        auto_pipeline: { checkpoints: { scan_approval: true, cad_approval: true } },
        workflow_checkpoints: {
          scan_approval: { status: "approved" },
          cad_approval: { status: "waiting_approval" },
        },
      }),
      onChange: (next) => { pillChange = next; },
    });
    const chks = pillsHost.findAll((n) => n.tagName === "INPUT" && n.type === "checkbox");
    assert.equal(chks.length, 4);
    assert.equal(pillsHost.byId("s1Chk_scan_approval").checked, true);
    const scanPill = pillsHost.findAll((n) => n.dataset.checkpoint === "scan_approval" && n.tagName === "LABEL")[0];
    assert.ok(scanPill.classList.contains("is-approved"));
    const cadPill = pillsHost.findAll((n) => n.dataset.checkpoint === "cad_approval" && n.tagName === "LABEL")[0];
    assert.ok(cadPill.classList.contains("is-warn"));

    const printChk = pillsHost.byId("s1Chk_print_approval");
    printChk.checked = true;
    printChk.dispatch("change");
    assert.equal(pillChange.print_approval, true);

    // Post-run selector: 0 armed -> quiet 1-line link
    const prHost = doc.createElement("div");
    let openedExt = false;
    renderPostRunPipelinesSelector(doc, prHost, {
      pipelines: [{ id: "p_man", name: "Manual CNC", trigger: { type: "manual" } }],
      autoPrintArmed: false,
      onOpenExtensions: () => { openedExt = true; },
    });
    assert.ok(prHost.textContent.includes("None armed"));
    assert.equal(prHost.byId("s1PostRunMode"), null);
    prHost.findAll((n) => n.getAttribute("data-testid") === "s1-configure-pipelines-btn")[0].click();
    assert.equal(openedExt, true);

    // Post-run selector: >=1 armed -> Auto / None / Custom with __auto_print__ & manual opt-in
    let lastEmit = null;
    renderPostRunPipelinesSelector(doc, prHost, {
      pipelines: [
        { id: "p_scan", name: "DFM → Quote", trigger: { type: "on_scan_complete" } },
        { id: "p_man", name: "Manual CNC", trigger: { type: "manual" } },
      ],
      autoPrintArmed: true,
      pipelineOverrides: { mode: "custom", include_ids: [], exclude_ids: [] },
      onChange: (payload) => { lastEmit = payload; },
    });
    const modeSel = prHost.byId("s1PostRunMode");
    assert.ok(modeSel);
    assert.ok(prHost.textContent.includes("DFM → Quote"));
    assert.ok(prHost.textContent.includes("Auto-Print Dispatch"));
    const apChk = prHost.findAll((n) => n.getAttribute("data-testid") === `s1-pipe-ov-${AUTO_PRINT_PIPELINE_ID}`)[0];
    assert.equal(apChk.checked, true);
    apChk.checked = false;
    apChk.dispatch("change");
    assert.equal(lastEmit.skip_auto_pipelines, false);
    assert.deepEqual(lastEmit.pipeline_overrides.exclude_ids, [AUTO_PRINT_PIPELINE_ID]);

    modeSel.value = "none";
    modeSel.dispatch("change");
    assert.equal(lastEmit.skip_auto_pipelines, true);
    assert.equal(lastEmit.pipeline_overrides.mode, "none");
  });

  it("renders compact strip stale amber badge, inline reset confirmation, and multi-gate approval CTA", () => {
    const doc = createFakeDom();
    const banner = doc.createElement("div");

    let resetCalled = null;
    renderCheckpointApprovalBanner(doc, banner, {
      session: {
        checkpoint_summary: {
          mesh_approval: { enabled: true, status: "pending", green: false, stale: true },
          cad_approval: { enabled: true, status: "approved", green: true, stale: false },
        },
      },
      onReset: (gid) => { resetCalled = gid; },
    });
    const meshPill = banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-pill-mesh_approval")[0];
    assert.ok(meshPill.classList.contains("b-warn"));
    assert.ok(meshPill.textContent.includes("↻ 3D Mesh (re-approve)"));

    // Clicking approved CAD pill asks for inline confirmation instead of silent reset
    const cadPill = banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-pill-cad_approval")[0];
    cadPill.click();
    assert.equal(resetCalled, null);
    assert.ok(banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-reset-confirm-cad_approval").length === 1);
    banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-reset-yes-cad_approval")[0].click();
    assert.equal(resetCalled, "cad_approval");

    // Multi-gate blockedGates -> single "✓ Approve CAD & Print" CTA sending alsoApprove
    let approveCall = null;
    renderCheckpointApprovalBanner(doc, banner, {
      session: {
        auto_pipeline: { checkpoints: { cad_approval: true, print_approval: true } },
        workflow_checkpoints: {
          cad_approval: { status: "waiting_approval", reason: "Approve CAD & Print." },
          print_approval: { status: "pending" },
        },
      },
      blockedGates: ["cad_approval", "print_approval"],
      onApprove: (gid, _btn, opts) => { approveCall = { gid, opts }; },
    });
    const approveBtn = banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-approve-btn")[0];
    assert.equal(approveBtn.textContent, "✓ Approve CAD & Print");
    assert.ok(banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-mobile-summary").length === 1);
    approveBtn.click();
    assert.deepEqual(approveCall, { gid: "cad_approval", opts: { alsoApprove: ["print_approval"] } });
  });

  it("renders approval banner in hidden, compact, and waiting modes", () => {
    const doc = createFakeDom();
    const banner = doc.createElement("div");

    renderCheckpointApprovalBanner(doc, banner, {
      session: { auto_pipeline: { checkpoints: { ...DEFAULT_CHECKPOINTS } } },
    });
    assert.equal(banner.hidden, true);

    renderCheckpointApprovalBanner(doc, banner, {
      session: {
        auto_pipeline: { checkpoints: { cad_approval: true } },
        workflow_checkpoints: { cad_approval: { status: "approved" } },
      },
    });
    assert.equal(banner.hidden, false);
    assert.ok(banner.classList.contains("is-compact"));
    assert.ok(banner.textContent.includes("✓ CAD"));

    let approvedGate = null;
    let inspected = null;
    let changedRequested = false;
    renderCheckpointApprovalBanner(doc, banner, {
      session: {
        auto_pipeline: { checkpoints: { cad_approval: true, print_approval: true } },
        workflow_checkpoints: {
          cad_approval: {
            status: "waiting_approval",
            reason: "Approve Grade A CAD before extensions run.",
            pending_actions: [{ kind: "extension_run", label: "Run extension: Cost Estimator" }],
          },
        },
      },
      onApprove: (g) => { approvedGate = g; },
      onInspect: (info) => { inspected = info; },
      onRequestChanges: () => { changedRequested = true; },
    });
    assert.equal(banner.hidden, false);
    assert.ok(banner.classList.contains("is-waiting"));
    assert.ok(banner.textContent.includes("Approve Grade A CAD before extensions run."));
    assert.ok(banner.textContent.includes("Queued: Run extension: Cost Estimator"));

    banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-approve-btn")[0].click();
    assert.equal(approvedGate, "cad_approval");
    banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-inspect-btn")[0].click();
    assert.equal(inspected.inspect_stage, 3);
    banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-request-changes-btn")[0].click();
    assert.equal(changedRequested, true);
  });

  it("wires checkpoints through Pre-Flight modal for project save and Studio Defaults", async () => {
    const doc = createFakeDom();
    const modalEl = doc.createElement("div");
    let savedProject = null;
    let savedDefaults = null;
    const ctrl = createPreflightModalController({
      modalEl,
      doc,
      getState: () => ({
        projectName: "Bracket",
        studioDefaults: normalizeStudioDefaults(null),
        provider: "ollama",
        model: "qwen",
        providerConfigured: true,
        autoPipeline: { enabled: true, auto_cad: true, checkpoints: { ...DEFAULT_CHECKPOINTS } },
      }),
      onPersistProject: async (p) => { savedProject = p; },
      onSaveDefaults: async (d) => { savedDefaults = d; },
    });
    ctrl.open({ mode: "edit_brief" });

    const cadChk = modalEl.byId("pfChk_cad_approval");
    assert.ok(cadChk);
    assert.equal(cadChk.checked, false);
    cadChk.checked = true;
    cadChk.dispatch("change");

    const saveDef = modalEl.byId("pfSaveAsDefaults");
    saveDef.checked = true;
    saveDef.dispatch("change");

    await modalEl.byId("pfBtnSaveOnly").click();
    assert.equal(savedProject.checkpoints.cad_approval, true);
    assert.equal(savedDefaults.default_checkpoints.cad_approval, true);
  });

  it("renders skip_auto_pipelines override checkbox with tooltip and forwards it in project modes only", async () => {
    const doc = createFakeDom();
    const container = doc.createElement("div");
    let skipVal = null;
    renderCheckpointsFieldset(doc, container, {
      idPrefix: "s1Chk",
      values: DEFAULT_CHECKPOINTS,
      showSkipAutoPipelines: true,
      skipAutoPipelines: true,
      onSkipAutoPipelinesChange: (checked) => { skipVal = checked; },
    });

    const ovChk = container.byId("s1Chk_skip_auto_pipelines");
    assert.ok(ovChk);
    assert.equal(ovChk.checked, true);
    assert.equal(SKIP_AUTO_PIPELINES_SPEC.label, "None (Manual only) — skip automatic pipelines");
    const tip = container.byId("s1Chk_tip_skip_auto_pipelines");
    assert.equal(tip.getAttribute("role"), "tooltip");
    assert.ok(tip.textContent.includes("Skips all automatic and event-triggered extensions"));
    ovChk.checked = false;
    ovChk.dispatch("change");
    assert.equal(skipVal, false);

    // Modal shows override in edit_brief / new_project / launch, hides in studio_defaults
    const modalEl = doc.createElement("div");
    let savedProject = null;
    const ctrl = createPreflightModalController({
      modalEl,
      doc,
      getState: () => ({
        projectName: "NoPipes",
        studioDefaults: normalizeStudioDefaults(null),
        provider: "ollama",
        model: "qwen",
        providerConfigured: true,
        autoPipeline: { enabled: true, auto_cad: true, skip_auto_pipelines: false },
      }),
      onPersistProject: async (p) => { savedProject = p; },
    });
    ctrl.open({ mode: "studio_defaults" });
    assert.equal(modalEl.byId("pfChk_skip_auto_pipelines"), null);

    ctrl.open({ mode: "edit_brief" });
    const pfOv = modalEl.byId("pfChk_skip_auto_pipelines");
    assert.ok(pfOv);
    pfOv.checked = true;
    pfOv.dispatch("change");
    await modalEl.byId("pfBtnSaveOnly").click();
    assert.equal(savedProject.skipAutoPipelines, true);
  });

  it("keeps combined Approve CAD & Print CTA after reload using persisted required_gates", () => {
    const doc = createFakeDom();
    const banner = doc.createElement("div");
    let approveCall = null;
    renderCheckpointApprovalBanner(doc, banner, {
      blockedGates: [],
      session: {
        id: "scan_reload",
        checkpoint_summary: {
          scan_approval: { id: "scan_approval", short_label: "Scan", step_label: "Scan → Mesh", enabled: false, status: "disabled", green: true, stale: false, required_gates: [] },
          mesh_approval: { id: "mesh_approval", short_label: "3D Mesh", step_label: "Mesh → CAD", enabled: false, status: "disabled", green: true, stale: false, required_gates: [] },
          cad_approval: {
            id: "cad_approval",
            short_label: "CAD",
            step_label: "CAD → Extensions",
            enabled: true,
            status: "waiting_approval",
            green: false,
            stale: false,
            reason: "Human approval for CAD & Print is required before sending or starting a print.",
            required_gates: ["cad_approval", "print_approval"],
            pending_actions: [{ kind: "printer_dispatch", label: "Send to 3D Printer" }],
          },
          print_approval: {
            id: "print_approval",
            short_label: "Print",
            step_label: "Extensions → Print",
            enabled: true,
            status: "pending",
            green: false,
            stale: false,
            required_gates: [],
            pending_actions: [],
          },
        },
      },
      onApprove: (gateId, _btn, opts) => { approveCall = { gateId, opts }; },
    });

    const approveBtn = banner.findAll((n) => n.getAttribute("data-testid") === "checkpoint-approve-btn")[0];
    assert.ok(approveBtn);
    assert.equal(approveBtn.textContent, "✓ Approve CAD & Print");
    assert.equal(approveBtn.dataset.alsoApprove, "print_approval");
    approveBtn.click();
    assert.deepEqual(approveCall, { gateId: "cad_approval", opts: { alsoApprove: ["print_approval"] } });
  });
});
