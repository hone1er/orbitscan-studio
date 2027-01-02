// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, it } from "node:test";
import assert from "node:assert/strict";

import {
  DEFAULT_STUDIO_PREFS,
  STUDIO_MATERIALS,
  normalizeStudioDefaults,
  differsFromStudioDefaults,
  computeAutopilotReadiness,
  shouldOpenPreflightModal,
  createPreflightModalController,
} from "../../frontend/assets/js/preflight_modal.js";

function createStrictFakeDom() {
  class FakeTextNode {
    constructor(text) {
      this.nodeType = 3;
      this._text = String(text ?? "");
    }
    get textContent() {
      return this._text;
    }
    set textContent(v) {
      this._text = String(v ?? "");
    }
  }

  class FakeElement {
    constructor(tag) {
      this.nodeType = 1;
      this.tagName = String(tag).toUpperCase();
      this.className = "";
      this.id = "";
      this.type = "";
      this.title = "";
      this.placeholder = "";
      this.value = "";
      this.checked = false;
      this.disabled = false;
      this.hidden = false;
      this.tabIndex = 0;
      this.maxLength = 0;
      this.dataset = {};
      this.style = {};
      this.attributes = Object.create(null);
      this.children = [];
      this._textContent = "";
      this._listeners = new Map();
      this.focused = false;
    }
    set innerHTML(_v) {
      throw new Error("innerHTML assignment is strictly forbidden");
    }
    get textContent() {
      if (this.children.length) {
        return this.children.map((c) => c.textContent).join("");
      }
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
      const ev = {
        type,
        currentTarget: this,
        target: extra.target || this,
        preventDefault() {},
        ...extra,
      };
      for (const fn of this._listeners.get(type) || []) {
        fn(ev);
      }
    }
    click() {
      if (this.disabled) return;
      this.dispatch("click");
    }
    focus() {
      this.focused = true;
    }
    findAll(pred) {
      const out = [];
      const walk = (node) => {
        if (node && node.nodeType === 1) {
          if (pred(node)) out.push(node);
          for (const c of node.children || []) walk(c);
        }
      };
      walk(this);
      return out;
    }
    byId(id) {
      return this.findAll((n) => n.id === id)[0] || null;
    }
  }

  return {
    createElement: (tag) => new FakeElement(tag),
    createTextNode: (txt) => new FakeTextNode(txt),
  };
}

describe("normalizeStudioDefaults", () => {
  it("returns exact 18-key canonical defaults when raw is empty or null", () => {
    const norm = normalizeStudioDefaults(null);
    assert.deepEqual(Object.keys(norm).sort(), Object.keys(DEFAULT_STUDIO_PREFS).sort());
    assert.equal(Object.keys(norm).length, 18);
    assert.deepEqual(norm.default_checkpoints, {
      scan_approval: false,
      mesh_approval: false,
      cad_approval: false,
      print_approval: false,
    });
    assert.equal(norm.default_mat_preset, "standard");
    assert.equal(norm.default_material, "PETG");
    assert.equal(norm.default_cad_goal, "exact_replica");
    assert.deepEqual(norm.default_cad_feature_flags, []);
    assert.equal(norm.default_cad_include_scan_photos, true);
    assert.equal(norm.default_cad_scan_photo_count, 8);
    assert.equal(norm.require_independent_review, true);
    assert.equal(norm.default_surface_mode, "standard");
    assert.equal(norm.default_capture_profile, "standard_rear_1x");
    assert.equal(norm.default_autopilot_enabled, false);
    assert.equal(norm.default_autopilot_auto_cad, true);
    assert.equal(norm.default_autopilot_nbv_infill, false);
    assert.equal(norm.default_ai_prescan_setup, false);
    assert.equal(norm.skip_preflight_when_defaults_ready, false);
    assert.deepEqual(STUDIO_MATERIALS, ["PETG", "PETG-CF", "ASA", "PLA", "TPU"]);
  });

  it("clamps photo count to 4..16 and strips invalid flags and enums", () => {
    const low = normalizeStudioDefaults({
      default_mat_preset: "bogus_mat",
      default_material: "UNOBTAINIUM",
      default_cad_goal: "invalid_goal",
      default_cad_feature_flags: ["symmetric_lr", "bogus_flag", "keep_vents_louvers", "symmetric_lr"],
      default_cad_scan_photo_count: 1,
      default_surface_mode: "glossy_weird",
      default_capture_profile: "xray_9000",
      default_next_step: "evil_step",
      require_independent_review: false,
      default_autopilot_auto_cad: false,
    });
    assert.equal(low.default_mat_preset, "standard");
    assert.equal(low.default_material, "PETG");
    assert.equal(low.default_cad_goal, "exact_replica");
    assert.deepEqual(low.default_cad_feature_flags, ["keep_vents_louvers", "symmetric_lr"]);
    assert.equal(low.default_cad_scan_photo_count, 4);
    assert.equal(low.default_surface_mode, "standard");
    assert.equal(low.default_capture_profile, "standard_rear_1x");
    assert.equal(low.default_next_step, "cad_agent");
    assert.equal(low.require_independent_review, false);
    assert.equal(low.default_autopilot_auto_cad, false);

    const high = normalizeStudioDefaults({
      default_mat_preset: "xl_450",
      default_material: "ASA",
      default_cad_goal: "functional_replacement",
      default_cad_scan_photo_count: 99,
      default_surface_mode: "smooth_plastic",
      default_capture_profile: "photometric_4led",
      default_next_step: "manual",
      skip_preflight_when_defaults_ready: true,
    });
    assert.equal(high.default_mat_preset, "xl_450");
    assert.equal(high.default_material, "ASA");
    assert.equal(high.default_cad_goal, "functional_replacement");
    assert.equal(high.default_cad_scan_photo_count, 16);
    assert.equal(high.default_surface_mode, "smooth_plastic");
    assert.equal(high.default_capture_profile, "photometric_4led");
    assert.equal(high.default_next_step, "manual");
    assert.equal(high.skip_preflight_when_defaults_ready, true);
  });
});

describe("differsFromStudioDefaults", () => {
  it("detects exact matches and single-field differences across all tracked settings", () => {
    const defs = normalizeStudioDefaults(DEFAULT_STUDIO_PREFS);
    const matching = {
      matPreset: "standard",
      material: "PETG",
      goal: "exact_replica",
      includeScanPhotos: true,
      scanPhotoCount: 8,
      requireReview: true,
      surfaceMode: "standard",
      captureProfile: "standard_rear_1x",
      featureFlags: [],
    };
    assert.equal(differsFromStudioDefaults(matching, defs), false);

    assert.equal(differsFromStudioDefaults({ ...matching, matPreset: "xl_450" }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, material: "ASA" }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, goal: "fit_dummy" }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, includeScanPhotos: false }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, scanPhotoCount: 12 }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, requireReview: false }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, surfaceMode: "smooth_plastic" }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, captureProfile: "front_truedepth_ir" }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, featureFlags: ["flat_base_for_printing"] }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, checkpoints: { cad_approval: true } }, defs), true);
    assert.equal(differsFromStudioDefaults({ ...matching, checkpoints: { cad_approval: false } }, defs), false);
  });
});

describe("computeAutopilotReadiness", () => {
  it("builds all expected pills cleanly when everything is ready", () => {
    const res = computeAutopilotReadiness({
      goal: "functional_replacement",
      material: "PETG-CF",
      printerName: "Bambu H2C",
      provider: "claude_code",
      adapter: "solidcraft",
      providerConfigured: true,
      codeExecEnabled: true,
      includeScanPhotos: true,
      scanPhotoCount: 12,
      requireReview: true,
      purpose: "Mounts sensor to frame",
      surfaceMode: "smooth_plastic",
      matPreset: "standard",
      rigCalibrated: true,
      confirmScale1to1: true,
      aiNbvInfill: true,
      autoCad: true,
      avArmed: true,
    });

    assert.equal(res.blockingCount, 0);
    assert.equal(res.warningCount, 0);
    assert.equal(res.readinessText, "Ready to Launch");

    const byKey = new Map(res.pills.map((p) => [p.key, p]));
    assert.equal(byKey.get("goal")?.label, "Goal: Functional");
    assert.equal(byKey.get("material")?.label, "PETG-CF");
    assert.equal(byKey.get("printer")?.label, "Bambu H2C");
    assert.equal(byKey.get("provider_adapter")?.label, "Claude Code / SolidCraft");
    assert.equal(byKey.get("photos"), undefined);
    assert.equal(byKey.get("reviewer")?.label, "Reviewer: On");
    assert.equal(byKey.get("brief")?.label, "Brief ✓");
    assert.equal(byKey.get("brief")?.cls, "b-pass");
  });

  it("emits all 4 readiness warnings including blocking provider_unconfigured", () => {
    const res = computeAutopilotReadiness({
      goal: "exact_replica",
      material: "PETG",
      provider: "claude_code",
      adapter: "freecad",
      providerConfigured: false,
      codeExecEnabled: false,
      includeScanPhotos: false,
      scanPhotoCount: 8,
      requireReview: false,
      purpose: "",
      notes: "",
      surfaceMode: "smooth_plastic",
      matPreset: "handheld",
      rigCalibrated: false,
      confirmScale1to1: false,
      aiNbvInfill: true,
      autoCad: true,
      avArmed: false,
    });

    assert.equal(res.blockingCount, 1);
    assert.equal(res.warningCount, 4);
    const keys = res.warnings.map((w) => w.key);
    assert.deepEqual(keys, [
      "uncalibrated_scale",
      "local_exec_off",
      "rig_unarmed",
      "provider_unconfigured",
    ]);

    const warnByKey = new Map(res.warnings.map((w) => [w.key, w]));
    assert.equal(warnByKey.get("uncalibrated_scale")?.cls, "b-warn");
    assert.equal(warnByKey.get("local_exec_off")?.cls, "b-warn");
    assert.equal(warnByKey.get("rig_unarmed")?.cls, "b-warn");
    assert.equal(warnByKey.get("provider_unconfigured")?.cls, "b-fail");
    assert.equal(warnByKey.get("provider_unconfigured")?.blocking, true);

    const briefPill = res.pills.find((p) => p.key === "brief");
    assert.equal(briefPill?.label, "No part notes");
    assert.equal(briefPill?.cls, "b-muted");
  });
});

describe("shouldOpenPreflightModal", () => {
  const ready = { warnings: [], blockingCount: 0, warningCount: 0 };
  const rigUnarmed = {
    warnings: [{ key: "rig_unarmed", blocking: false }],
    blockingCount: 0,
    warningCount: 1,
  };
  const blocking = {
    warnings: [{ key: "provider_unconfigured", blocking: true }],
    blockingCount: 1,
    warningCount: 1,
  };
  const softWarn = {
    warnings: [{ key: "uncalibrated_scale", blocking: false }],
    blockingCount: 0,
    warningCount: 1,
  };

  it("never blocks physical GPIO 27 button launches", () => {
    assert.equal(
      shouldOpenPreflightModal({
        autoPipeline: { enabled: true, auto_cad: true },
        studioDefaults: DEFAULT_STUDIO_PREFS,
        readiness: blocking,
        fromPhysicalButton: true,
      }),
      false
    );
  });

  it("skips when autopilot or auto_cad is off", () => {
    assert.equal(
      shouldOpenPreflightModal({
        autoPipeline: { enabled: false, auto_cad: true },
        studioDefaults: DEFAULT_STUDIO_PREFS,
        readiness: ready,
      }),
      false
    );
    assert.equal(
      shouldOpenPreflightModal({
        autoPipeline: { enabled: true, auto_cad: false },
        studioDefaults: DEFAULT_STUDIO_PREFS,
        readiness: ready,
      }),
      false
    );
  });

  it("bypasses confirmed projects unless a blocking error or rig_unarmed warning exists", () => {
    const confirmed = {
      enabled: true,
      auto_cad: true,
      ai_nbv_infill: false,
      preflight_confirmed_at: "2026-12-28T16:00:00Z",
    };
    assert.equal(
      shouldOpenPreflightModal({ autoPipeline: confirmed, studioDefaults: DEFAULT_STUDIO_PREFS, readiness: softWarn }),
      false
    );
    assert.equal(
      shouldOpenPreflightModal({ autoPipeline: confirmed, studioDefaults: DEFAULT_STUDIO_PREFS, readiness: blocking }),
      true
    );
    assert.equal(
      shouldOpenPreflightModal({ autoPipeline: confirmed, studioDefaults: DEFAULT_STUDIO_PREFS, readiness: rigUnarmed }),
      true
    );
  });

  it("respects skip_preflight_when_defaults_ready only when zero warnings", () => {
    const skipDefs = { ...DEFAULT_STUDIO_PREFS, skip_preflight_when_defaults_ready: true };
    const unconfirmed = { enabled: true, auto_cad: true, preflight_confirmed_at: null };
    assert.equal(
      shouldOpenPreflightModal({ autoPipeline: unconfirmed, studioDefaults: skipDefs, readiness: ready }),
      false
    );
    assert.equal(
      shouldOpenPreflightModal({ autoPipeline: unconfirmed, studioDefaults: skipDefs, readiness: softWarn }),
      true
    );
    assert.equal(
      shouldOpenPreflightModal({ autoPipeline: unconfirmed, studioDefaults: DEFAULT_STUDIO_PREFS, readiness: ready }),
      true
    );
  });
});

describe("createPreflightModalController", () => {
  it("renders with zero innerHTML, toggles aria-pressed chips, supports smooth-plastic Enable photos chip, Save Only vs Launch, Save as Defaults, and Escape", async () => {
    const doc = createStrictFakeDom();
    const modalEl = doc.createElement("div");
    modalEl.id = "preflightModal";
    modalEl.hidden = true;

    let openCalls = 0;
    let closeCalls = 0;
    let escapeHandler = null;
    const savedDefaults = [];
    const persistedProjects = [];
    const launches = [];
    const printerChanges = [];
    let settingsOpened = 0;

    const liveState = {
      projectName: "Bracket Alpha",
      matPreset: "standard",
      rigCalibrated: true,
      confirmScale1to1: false,
      surfaceMode: "standard",
      captureProfile: "standard_rear_1x",
      presetSummary: "CAD Precision · 72 shots",
      printers: [
        { id: "bambu_h2d_h2c", name: "Bambu Lab H2C" },
        { id: "prusa_mk4s", name: "Prusa MK4S" },
      ],
      activePrinterId: "bambu_h2d_h2c",
      printerName: "Bambu Lab H2C",
      material: "PETG",
      goal: "exact_replica",
      purpose: "",
      notes: "",
      featureFlags: [],
      includeScanPhotos: false,
      scanPhotoCount: 8,
      requireReview: true,
      provider: "claude_code",
      model: "claude-sonnet-4",
      adapter: "solidcraft",
      providerConfigured: true,
      codeExecEnabled: true,
      needsLocalExec: true,
      avEnabled: true,
      avArmed: false,
      aiNbvInfill: false,
      autoCad: true,
      studioDefaults: normalizeStudioDefaults(DEFAULT_STUDIO_PREFS),
      autoPipeline: { enabled: true, auto_cad: true },
    };

    const ctrl = createPreflightModalController({
      modalEl,
      doc,
      openModalFn: (_el, onEsc) => {
        openCalls += 1;
        escapeHandler = onEsc;
      },
      closeModalFn: () => {
        closeCalls += 1;
      },
      getState: () => liveState,
      onSaveDefaults: async (patch) => {
        savedDefaults.push(patch);
      },
      onPersistProject: async (payload) => {
        persistedProjects.push(payload);
      },
      onLaunchScan: async (payload) => {
        launches.push(payload);
      },
      onArmRig: async () => {
        liveState.avArmed = true;
      },
      onOpenSettings: () => {
        settingsOpened += 1;
      },
      onPrinterChange: (pid) => {
        printerChanges.push(pid);
      },
    });

    ctrl.open({ mode: "launch" });
    assert.equal(openCalls, 1);
    assert.equal(modalEl.hidden, false);
    assert.equal(ctrl.isOpen(), true);
    assert.equal(modalEl.byId("preflightTitle")?.textContent, "Pre-Flight Check — Scan → Mesh → CAD");
    assert.equal(modalEl.byId("pfSaveAsDefaults")?.checked, false);

    // Toggle a feature flag chip -> aria-pressed + "✓ " prefix
    const flagChips = modalEl.byId("pfFeatureFlags").children;
    assert.equal(flagChips.length, 6);
    assert.equal(flagChips[0].getAttribute("aria-pressed"), "false");
    assert.equal(flagChips[0].textContent.startsWith("✓ "), false);
    flagChips[0].click();
    assert.equal(flagChips[0].getAttribute("aria-pressed"), "true");
    assert.equal(flagChips[0].textContent.startsWith("✓ "), true);

    // Scan-photo approval toggles are removed from the modal; photos stay available via MCP.
    assert.equal(modalEl.byId("pfIncludePhotos"), null);
    assert.equal(modalEl.byId("pfPhotoCount"), null);
    assert.equal(modalEl.byId("pfEnablePhotosSuggest"), null);
    assert.ok(modalEl.byId("pfRequireReview"));
    const surfSel = modalEl.byId("pfSurfaceMode");
    surfSel.value = "smooth_plastic";
    surfSel.dispatch("change");

    // Changing printer triggers onPrinterChange
    const printerSel = modalEl.byId("pfPrinterSelect");
    printerSel.value = "prusa_mk4s";
    printerSel.dispatch("change");
    assert.deepEqual(printerChanges, ["prusa_mk4s"]);

    // Inline Arm AI Rig Control updates live state & hides arm button
    const armBtn = modalEl.byId("pfBtnArmRig");
    assert.equal(armBtn.hidden, false);
    armBtn.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(liveState.avArmed, true);
    assert.equal(modalEl.byId("pfBtnArmRig").hidden, true);
    assert.equal(modalEl.byId("pfReadinessBadge").textContent, "Ready to Launch");

    // Save Only persists project without launching scan
    modalEl.byId("pfPurpose").value = "Holds 22 mm cable";
    modalEl.byId("pfPurpose").dispatch("input");
    modalEl.byId("pfBtnSaveOnly").click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(persistedProjects.length, 1);
    assert.equal(persistedProjects[0].confirmPreflight, false);
    assert.equal(persistedProjects[0].includeScanPhotos, true);
    assert.equal(persistedProjects[0].surfaceMode, "smooth_plastic");
    assert.deepEqual(persistedProjects[0].featureFlags, ["keep_vents_louvers"]);
    assert.equal(launches.length, 0);
    assert.equal(savedDefaults.length, 0);
    assert.equal(ctrl.isOpen(), false);
    assert.equal(modalEl.hidden, true);

    // Re-open, check Save as Defaults, and Launch
    ctrl.open({ mode: "launch" });
    modalEl.byId("pfSaveAsDefaults").checked = true;
    modalEl.byId("pfSaveAsDefaults").dispatch("change");
    modalEl.byId("pfMaterialSelect").value = "ASA";
    modalEl.byId("pfMaterialSelect").dispatch("change");
    modalEl.byId("btnPreflightLaunch").click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(persistedProjects.length, 2);
    assert.equal(persistedProjects[1].confirmPreflight, true);
    assert.ok(persistedProjects[1].preflight_confirmed_at);
    assert.equal(launches.length, 1);
    assert.equal(savedDefaults.length, 1);
    assert.equal(savedDefaults[0].default_material, "ASA");

    // Blocking warning disables Launch button
    liveState.providerConfigured = false;
    ctrl.open({ mode: "launch" });
    assert.equal(modalEl.byId("btnPreflightLaunch").disabled, true);
    assert.equal(modalEl.byId("pfReadinessBadge").className.includes("b-fail"), true);

    // Escape handler closes modal cleanly
    assert.equal(typeof escapeHandler, "function");
    escapeHandler();
    assert.equal(ctrl.isOpen(), false);
    assert.equal(modalEl.hidden, true);
    assert.ok(closeCalls >= 3);

    // Studio Defaults mode shows Studio Defaults title, checks pfSaveAsDefaults, hides Launch, Part Name & readiness badge
    liveState.providerConfigured = false;
    ctrl.open({ mode: "studio_defaults" });
    assert.equal(modalEl.byId("preflightTitle").textContent, "Studio Defaults");
    assert.equal(modalEl.byId("pfSaveAsDefaults").checked, true);
    assert.equal(modalEl.byId("btnPreflightLaunch").hidden, true);
    assert.equal(modalEl.byId("pfPartName"), null);
    assert.equal(modalEl.byId("pfReadinessBadge").hidden, true);

    // CAD Engineering Brief (edit_brief) narrows to CAD context without duplicating Stage 1 controls
    liveState.providerConfigured = true;
    ctrl.open({ mode: "edit_brief" });
    assert.equal(modalEl.byId("preflightTitle").textContent, "CAD Engineering Brief");
    assert.equal(modalEl.byId("pfPartName"), null);
    assert.equal(modalEl.byId("pfMatPreset"), null);
    assert.equal(modalEl.byId("pfMaterialSelect"), null);
    assert.equal(modalEl.byId("pfPrinterSelect"), null);
    assert.ok(modalEl.byId("pfPurpose"));
    assert.ok(modalEl.byId("pfFeatureFlags"));
    assert.ok(modalEl.byId("pfCheckpointsGrid"));

    // Configure button closes modal and calls onOpenSettings
    modalEl.byId("pfBtnConfigure").click();
    assert.equal(settingsOpened, 1);
    assert.equal(ctrl.isOpen(), false);
  });

  it("supports new_project mode with mat preset, autopilot toggles, unblocked create, and Save as Defaults", async () => {
    const doc = createStrictFakeDom();
    const modalEl = doc.createElement("div");
    modalEl.id = "preflightModal";
    modalEl.hidden = true;

    const createdProjects = [];
    const savedDefaults = [];
    const ctrl = createPreflightModalController({
      modalEl,
      doc,
      openModalFn: () => {},
      closeModalFn: () => {},
      getState: () => ({
        projectName: "Old Part",
        matPreset: "standard",
        printers: [{ id: "bambu_h2c", name: "Bambu H2C" }],
        activePrinterId: "bambu_h2c",
        providerConfigured: false,
        avEnabled: false,
        avArmed: false,
        studioDefaults: normalizeStudioDefaults({
          ...DEFAULT_STUDIO_PREFS,
          default_mat_preset: "xl_450",
          default_material: "PETG-CF",
          default_autopilot_enabled: true,
          default_autopilot_auto_cad: true,
          default_autopilot_nbv_infill: false,
        }),
      }),
      onSaveDefaults: async (patch) => savedDefaults.push(patch),
      onCreateProject: async (payload) => {
        createdProjects.push(payload);
        return true;
      },
    });

    ctrl.open({ mode: "new_project", initialProjectName: "Headlight Ear" });
    assert.equal(modalEl.byId("preflightTitle").textContent, "New Project Setup");
    assert.equal(modalEl.byId("pfPartName").value, "Headlight Ear");
    assert.equal(modalEl.byId("pfMatPreset").value, "xl_450");
    assert.equal(modalEl.byId("pfMaterialSelect").value, "PETG-CF");
    assert.equal(modalEl.byId("pfAutopilotEnabled").checked, true);
    assert.equal(modalEl.byId("pfAutopilotAutoCad").checked, true);
    assert.equal(modalEl.byId("pfAutopilotNbv").checked, false);

    // Primary Create Project button stays enabled even when AI provider is unconfigured
    const createBtn = modalEl.byId("btnPreflightCreateProject");
    assert.equal(createBtn.hidden, false);
    assert.equal(createBtn.disabled, false);
    assert.equal(modalEl.byId("btnPreflightLaunch").hidden, true);
    assert.equal(modalEl.byId("pfBtnSaveOnly").hidden, true);

    modalEl.byId("pfMatPreset").value = "macro";
    modalEl.byId("pfMatPreset").dispatch("change");
    modalEl.byId("pfAutopilotNbv").checked = true;
    modalEl.byId("pfAutopilotNbv").dispatch("change");
    modalEl.byId("pfSaveAsDefaults").checked = true;
    modalEl.byId("pfSaveAsDefaults").dispatch("change");

    createBtn.click();
    await new Promise((r) => setTimeout(r, 0));

    assert.equal(createdProjects.length, 1);
    assert.equal(createdProjects[0].projectName, "Headlight Ear");
    assert.equal(createdProjects[0].matPreset, "macro");
    assert.equal(createdProjects[0].autopilotEnabled, true);
    assert.equal(createdProjects[0].autopilotNbvInfill, true);
    assert.equal(createdProjects[0].confirmPreflight, true);
    assert.equal(savedDefaults.length, 1);
    assert.equal(savedDefaults[0].default_mat_preset, "macro");
    assert.equal(savedDefaults[0].default_autopilot_nbv_infill, true);
    assert.equal(ctrl.isOpen(), false);
  });

  it("supports AI provider & model picker, quick chips, async discovery, keyless guard, and forwarding", async () => {
    const doc = createStrictFakeDom();
    const modalEl = doc.createElement("div");
    modalEl.id = "preflightModal";
    modalEl.hidden = true;

    const savedAiConfigs = [];
    const createdProjects = [];
    const persistedProjects = [];
    const fetchedProviders = [];
    let liveModelsByProv = {
      claude_code: [{ id: "sonnet" }, { id: "opus" }],
      t3_code: [{ id: "antigravity:gemini-4-neon" }],
    };
    const providers = [
      { id: "claude_code", name: "Claude Code CLI", default_model: "sonnet", models: ["sonnet", "opus"], requires_api_key: false, available: true },
      { id: "t3_code", name: "T3 Code Harness", default_model: "antigravity:gemini-4-neon", models: ["antigravity:gemini-4-neon"], requires_api_key: false, available: true },
      { id: "openai", name: "OpenAI", default_model: "gpt-4.1", models: ["gpt-4.1"], requires_api_key: true, available: true },
    ];

    const ctrl = createPreflightModalController({
      modalEl,
      doc,
      openModalFn: () => {},
      closeModalFn: () => {},
      getState: () => ({
        projectName: "Bracket",
        matPreset: "standard",
        provider: "claude_code",
        model: "sonnet",
        providers,
        adapter: "solidcraft",
        providerConfigured: true,
        codeExecEnabled: true,
        avArmed: true,
        studioDefaults: DEFAULT_STUDIO_PREFS,
      }),
      getModelChoices: (provId) => liveModelsByProv[provId] || [],
      getDefaultModelForProvider: (provId) => providers.find((p) => p.id === provId)?.default_model || "",
      fetchProviderModelsFn: async (provId) => {
        fetchedProviders.push(provId);
        if (provId === "t3_code") {
          liveModelsByProv = {
            ...liveModelsByProv,
            t3_code: [
              { id: "antigravity:gemini-4-neon" },
              { id: "claudeAgent:claude-opus-5-6" },
            ],
          };
        }
      },
      providerNeedsKeyFn: (provId) => provId === "openai",
      onSaveAiConfig: async (cfg) => savedAiConfigs.push(cfg),
      onCreateProject: async (p) => { createdProjects.push(p); return true; },
      onPersistProject: async (p) => persistedProjects.push(p),
    });

    ctrl.open({ mode: "new_project", initialProjectName: "Lamp Ear" });
    await new Promise((r) => setTimeout(r, 0));

    const provSel = modalEl.byId("pfAiProvider");
    const modelInput = modalEl.byId("pfAiModel");
    const keyHint = modalEl.byId("pfAiKeyHint");
    assert.equal(provSel.value, "claude_code");
    assert.equal(modelInput.value, "sonnet");
    assert.equal(keyHint.hidden, true);
    assert.ok(fetchedProviders.includes("claude_code"));

    // Label marks keyless cloud provider
    const openaiOpt = provSel.findAll((n) => n.tagName === "OPTION").find((o) => o.value === "openai");
    assert.ok(openaiOpt.textContent.includes("(needs API key)"));

    // Switch to keyless cloud provider -> shows key hint, skips save on persist
    provSel.value = "openai";
    provSel.dispatch("change");
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(keyHint.hidden, false);
    assert.equal(modelInput.value, "gpt-4.1");
    assert.ok(!fetchedProviders.includes("openai"));

    // Switch to t3_code -> async discovery populates chips -> click chip -> create saves config + forwards
    provSel.value = "t3_code";
    provSel.dispatch("change");
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(keyHint.hidden, true);
    assert.ok(fetchedProviders.includes("t3_code"));

    const chips = modalEl.byId("pfAiModelChips").findAll((n) => n.tagName === "BUTTON");
    assert.equal(chips.length, 2);
    const opusChip = chips.find((c) => c.dataset.model === "claudeAgent:claude-opus-5-6");
    assert.ok(opusChip);
    opusChip.click();
    assert.equal(modelInput.value, "claudeAgent:claude-opus-5-6");

    modalEl.byId("btnPreflightCreateProject").click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(createdProjects.length, 1);
    assert.equal(createdProjects[0].aiProvider, "t3_code");
    assert.equal(createdProjects[0].model, "claudeAgent:claude-opus-5-6");
    assert.equal(savedAiConfigs.length, 1);
    assert.deepEqual(savedAiConfigs[0], { ai_provider: "t3_code", model: "claudeAgent:claude-opus-5-6" });

    // Keyless cloud selection does NOT call onSaveAiConfig
    ctrl.open({ mode: "edit_brief" });
    await new Promise((r) => setTimeout(r, 0));
    const provSel2 = modalEl.byId("pfAiProvider");
    provSel2.value = "openai";
    provSel2.dispatch("change");
    modalEl.byId("pfBtnSaveOnly").click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(savedAiConfigs.length, 1);
    assert.equal(persistedProjects.length, 1);
    assert.equal(persistedProjects[0].aiProvider, "openai");
  });
});
