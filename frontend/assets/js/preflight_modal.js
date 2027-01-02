// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pre-Flight Run Brief Modal, Saved Studio Defaults normalization/diffing,
 * and Live Autopilot Readiness evaluation.
 *
 * Strictly zero DOM string injection — uses only document.createElement,
 * textContent, and replaceChildren.
 */

import { CAD_GOAL_HINTS, CAD_FEATURE_FLAG_LABELS } from "./cad_context.js";
import { formatModelLabel } from "./model_picker.js";
import {
  DEFAULT_CHECKPOINTS,
  checkpointsEqual,
  countEnabledCheckpoints,
  normalizeCheckpoints,
  normalizePipelineOverrides,
  renderCheckpointsFieldset,
} from "./checkpoints.js";

export const STUDIO_MATERIALS = ["PETG", "PETG-CF", "ASA", "PLA", "TPU"];

/** What prints the supports that touch the part. The rest of the supports stays in whichever material is cheaper. */
export const SUPPORT_MATERIAL_CHOICES = [
  ["off", "Same as the part (one material)"],
  ["auto", "Easy release: pick for me"],
  ["PETG", "PETG (for PLA parts)"],
  ["PLA", "PLA (for PETG parts)"],
  ["SUPPORT", "Support for PLA/PETG spool"],
];
const VALID_SUPPORT_MATERIALS = new Set(SUPPORT_MATERIAL_CHOICES.map(([value]) => value));

export function normalizeSupportMaterial(raw) {
  return VALID_SUPPORT_MATERIALS.has(raw) ? raw : "off";
}

/** Short text for chips and summaries; empty while the part and its supports share one material. */
export function supportMaterialSummary(raw) {
  const value = normalizeSupportMaterial(raw);
  if (value === "off") return "";
  return { auto: "Easy-release supports", SUPPORT: "Support spool" }[value] || `${value} support contact`;
}

export const DEFAULT_STUDIO_PREFS = Object.freeze({
  default_next_step: "cad_agent",
  auto_launch_next_step: false,
  require_independent_review: true,
  default_mat_preset: "standard",
  default_material: "PETG",
  default_support_material: "off",
  default_checkpoints: Object.freeze({ ...DEFAULT_CHECKPOINTS }),
  default_cad_goal: "exact_replica",
  default_cad_feature_flags: Object.freeze([]),
  default_cad_include_scan_photos: true,
  default_cad_scan_photo_count: 8,
  default_surface_mode: "standard",
  default_capture_profile: "standard_rear_1x",
  default_autopilot_enabled: false,
  default_autopilot_auto_cad: true,
  default_autopilot_nbv_infill: false,
  default_ai_prescan_setup: false,
  skip_preflight_when_defaults_ready: false,
});

const VALID_MAT_PRESETS = new Set(["standard", "xl_450", "macro"]);
const MAT_PRESET_CHOICES = [
  ["standard", "Standard / Handheld Mat"],
  ["xl_450", "XL 450 mm Mat"],
  ["macro", "Macro Mat"],
];

const VALID_MATERIAL_SET = new Set(STUDIO_MATERIALS);
const VALID_GOAL_SET = new Set(Object.keys(CAD_GOAL_HINTS));
const CANONICAL_FLAG_ORDER = Object.keys(CAD_FEATURE_FLAG_LABELS);
const VALID_FLAG_SET = new Set(CANONICAL_FLAG_ORDER);
const VALID_SURFACE_MODES = new Set(["standard", "smooth_plastic"]);
const VALID_CAPTURE_PROFILES = new Set([
  "standard_rear_1x",
  "front_truedepth_ir",
  "two_pass_lidar_macro",
  "photometric_4led",
]);
const LOCAL_CLI_PROVIDERS = new Set(["claude_code", "opencode", "t3_code"]);

const GOAL_SHORT_LABELS = {
  exact_replica: "Exact Replica",
  functional_replacement: "Functional",
  fit_dummy: "Fit Dummy",
};

const PROVIDER_COMPACT_LABELS = {
  claude_code: "Claude Code",
  opencode: "OpenCode",
  t3_code: "T3 Code",
  external_agent: "External MCP",
  ollama: "Ollama",
  lmstudio: "LM Studio",
  llamacpp_vllm: "llama.cpp",
  openai: "OpenAI",
  anthropic: "Anthropic",
  google_gemini: "Gemini",
  openrouter: "OpenRouter",
  custom_openai: "Custom AI",
};

const ADAPTER_COMPACT_LABELS = {
  solidcraft: "SolidCraft",
  fusion360: "Fusion 360",
  freecad: "FreeCAD",
  openscad: "OpenSCAD",
  build123d: "Build123d",
  cadquery: "CadQuery",
  custom_mcp: "Custom MCP",
};

const PHOTO_COUNT_CHOICES = [4, 8, 12, 16];

function clampPhotoCount(raw) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return DEFAULT_STUDIO_PREFS.default_cad_scan_photo_count;
  return Math.max(4, Math.min(16, Math.round(n)));
}

function normalizeFlagList(raw) {
  if (!raw) return [];
  const items = raw instanceof Set ? Array.from(raw) : (Array.isArray(raw) ? raw : []);
  const seen = new Set();
  for (const item of items) {
    const key = String(item || "").trim();
    if (VALID_FLAG_SET.has(key)) seen.add(key);
  }
  return CANONICAL_FLAG_ORDER.filter((flag) => seen.has(flag));
}

function normalizeNextStep(raw) {
  const step = String(raw || "").trim();
  if (!step) return DEFAULT_STUDIO_PREFS.default_next_step;
  if (
    step === "cad_agent" ||
    step === "manual" ||
    step.startsWith("extension:") ||
    step.startsWith("pipeline:")
  ) {
    return step;
  }
  return DEFAULT_STUDIO_PREFS.default_next_step;
}

/**
 * Normalize a raw preferences payload into the canonical 18-key Studio Defaults object.
 */
export function normalizeStudioDefaults(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const matPreset = String(src.default_mat_preset || "").trim();
  const material = String(src.default_material || "").trim();
  const goal = String(src.default_cad_goal || "").trim();
  const surfaceMode = String(src.default_surface_mode || "").trim();
  const captureProfile = String(src.default_capture_profile || "").trim();

  return {
    default_next_step: normalizeNextStep(src.default_next_step),
    auto_launch_next_step: Boolean(src.auto_launch_next_step),
    require_independent_review:
      src.require_independent_review === undefined
        ? DEFAULT_STUDIO_PREFS.require_independent_review
        : Boolean(src.require_independent_review),
    default_mat_preset: VALID_MAT_PRESETS.has(matPreset)
      ? matPreset
      : DEFAULT_STUDIO_PREFS.default_mat_preset,
    default_material: VALID_MATERIAL_SET.has(material)
      ? material
      : DEFAULT_STUDIO_PREFS.default_material,
    default_support_material: normalizeSupportMaterial(src.default_support_material),
    default_checkpoints: normalizeCheckpoints(src.default_checkpoints),
    default_cad_goal: VALID_GOAL_SET.has(goal)
      ? goal
      : DEFAULT_STUDIO_PREFS.default_cad_goal,
    default_cad_feature_flags: normalizeFlagList(src.default_cad_feature_flags),
    default_cad_include_scan_photos:
      src.default_cad_include_scan_photos === undefined
        ? DEFAULT_STUDIO_PREFS.default_cad_include_scan_photos
        : Boolean(src.default_cad_include_scan_photos),
    default_cad_scan_photo_count: clampPhotoCount(src.default_cad_scan_photo_count),
    default_surface_mode: VALID_SURFACE_MODES.has(surfaceMode)
      ? surfaceMode
      : DEFAULT_STUDIO_PREFS.default_surface_mode,
    default_capture_profile: VALID_CAPTURE_PROFILES.has(captureProfile)
      ? captureProfile
      : DEFAULT_STUDIO_PREFS.default_capture_profile,
    default_autopilot_enabled: Boolean(src.default_autopilot_enabled),
    default_autopilot_auto_cad:
      src.default_autopilot_auto_cad === undefined
        ? DEFAULT_STUDIO_PREFS.default_autopilot_auto_cad
        : Boolean(src.default_autopilot_auto_cad),
    default_autopilot_nbv_infill: Boolean(src.default_autopilot_nbv_infill),
    default_ai_prescan_setup: Boolean(src.default_ai_prescan_setup),
    skip_preflight_when_defaults_ready: Boolean(src.skip_preflight_when_defaults_ready),
  };
}

/**
 * Returns true if any of the tracked studio settings differ from the saved defaults.
 */
export function differsFromStudioDefaults(current = {}, defaults = DEFAULT_STUDIO_PREFS) {
  const cur = current && typeof current === "object" ? current : {};
  const d = normalizeStudioDefaults(defaults);

  if (cur.matPreset !== undefined) {
    const mp = VALID_MAT_PRESETS.has(String(cur.matPreset))
      ? String(cur.matPreset)
      : DEFAULT_STUDIO_PREFS.default_mat_preset;
    if (mp !== d.default_mat_preset) return true;
  }

  if (cur.material !== undefined) {
    const mat = VALID_MATERIAL_SET.has(String(cur.material))
      ? String(cur.material)
      : DEFAULT_STUDIO_PREFS.default_material;
    if (mat !== d.default_material) return true;
  }

  if (cur.supportMaterial !== undefined) {
    if (normalizeSupportMaterial(cur.supportMaterial) !== d.default_support_material) return true;
  }

  if (cur.checkpoints !== undefined) {
    if (!checkpointsEqual(cur.checkpoints, d.default_checkpoints)) return true;
  }

  const rawGoal = cur.goal !== undefined ? cur.goal : cur.cadGoal;
  if (rawGoal !== undefined) {
    const goal = VALID_GOAL_SET.has(String(rawGoal))
      ? String(rawGoal)
      : DEFAULT_STUDIO_PREFS.default_cad_goal;
    if (goal !== d.default_cad_goal) return true;
  }

  if (cur.includeScanPhotos !== undefined) {
    if (Boolean(cur.includeScanPhotos) !== d.default_cad_include_scan_photos) return true;
  }

  if (cur.scanPhotoCount !== undefined) {
    if (clampPhotoCount(cur.scanPhotoCount) !== d.default_cad_scan_photo_count) return true;
  }

  if (cur.requireReview !== undefined) {
    if (Boolean(cur.requireReview) !== d.require_independent_review) return true;
  }

  if (cur.surfaceMode !== undefined) {
    const sm = VALID_SURFACE_MODES.has(String(cur.surfaceMode))
      ? String(cur.surfaceMode)
      : DEFAULT_STUDIO_PREFS.default_surface_mode;
    if (sm !== d.default_surface_mode) return true;
  }

  if (cur.captureProfile !== undefined) {
    const cp = VALID_CAPTURE_PROFILES.has(String(cur.captureProfile))
      ? String(cur.captureProfile)
      : DEFAULT_STUDIO_PREFS.default_capture_profile;
    if (cp !== d.default_capture_profile) return true;
  }

  if (cur.featureFlags !== undefined) {
    const curFlags = normalizeFlagList(cur.featureFlags);
    const defFlags = d.default_cad_feature_flags;
    if (curFlags.length !== defFlags.length) return true;
    for (let i = 0; i < curFlags.length; i += 1) {
      if (curFlags[i] !== defFlags[i]) return true;
    }
  }

  return false;
}

function compactProviderName(provider, fallbackLabel) {
  const id = String(provider || "").trim();
  if (PROVIDER_COMPACT_LABELS[id]) return PROVIDER_COMPACT_LABELS[id];
  if (fallbackLabel && String(fallbackLabel).trim()) return String(fallbackLabel).trim();
  return id || "AI";
}

function compactAdapterName(adapter, fallbackLabel) {
  const id = String(adapter || "").trim();
  if (ADAPTER_COMPACT_LABELS[id]) return ADAPTER_COMPACT_LABELS[id];
  if (fallbackLabel && String(fallbackLabel).trim()) return String(fallbackLabel).trim();
  return id || "CAD";
}

/**
 * Compute live Autopilot summary pills and readiness warnings for both
 * the Scan tab summary strip and the Pre-Flight Run Brief modal.
 */
export function computeAutopilotReadiness(ctx = {}) {
  const c = ctx && typeof ctx === "object" ? ctx : {};
  const goalKey = VALID_GOAL_SET.has(String(c.goal || ""))
    ? String(c.goal)
    : DEFAULT_STUDIO_PREFS.default_cad_goal;
  const material = VALID_MATERIAL_SET.has(String(c.material || ""))
    ? String(c.material)
    : DEFAULT_STUDIO_PREFS.default_material;
  const printerName = String(c.printerName || "").trim();
  const providerId = String(c.provider || "").trim();
  const modelId = String(c.model || "").trim();
  const adapterId = String(c.adapter || "").trim();
  const providerLabel = compactProviderName(providerId, c.providerLabel);
  const adapterLabel = compactAdapterName(adapterId, c.adapterLabel);
  const aiDisplayLabel = modelId ? `${providerLabel} (${formatModelLabel(modelId)})` : providerLabel;
  const requireReview = c.requireReview === undefined ? true : Boolean(c.requireReview);
  const purpose = String(c.purpose || "").trim();
  const notes = String(c.notes || "").trim();
  const hasBrief = Boolean(purpose || notes);
  const surfaceMode = VALID_SURFACE_MODES.has(String(c.surfaceMode || ""))
    ? String(c.surfaceMode)
    : "standard";
  const matPreset = String(c.matPreset || "standard").trim();
  const rigCalibrated = Boolean(c.rigCalibrated);
  const confirmScale1to1 = Boolean(c.confirmScale1to1);
  const codeExecEnabled = Boolean(c.codeExecEnabled);
  const needsLocalExec =
    typeof c.needsLocalExec === "boolean"
      ? c.needsLocalExec
      : LOCAL_CLI_PROVIDERS.has(providerId);
  const aiNbvInfill = Boolean(c.aiNbvInfill);
  const autoCad = c.autoCad === undefined ? true : Boolean(c.autoCad);
  const avArmed = Boolean(c.avArmed);
  const providerConfigured =
    typeof c.providerConfigured === "boolean"
      ? c.providerConfigured
      : Boolean(providerId);

  const pills = [
    {
      key: "goal",
      label: `Goal: ${GOAL_SHORT_LABELS[goalKey] || "Exact Replica"}`,
      cls: "b-a",
      focusField: "goal",
    },
    {
      key: "material",
      label: [material, supportMaterialSummary(c.supportMaterial)].filter(Boolean).join(" · "),
      cls: "b-muted",
      focusField: "material",
    },
  ];

  if (printerName) {
    pills.push({
      key: "printer",
      label: printerName,
      cls: "b-muted",
      focusField: "printer",
    });
  }

  pills.push(
    {
      key: "provider_adapter",
      label: `${aiDisplayLabel} / ${adapterLabel}`,
      cls: providerConfigured ? "b-muted" : "b-fail",
      focusField: "model",
    },
    {
      key: "reviewer",
      label: requireReview ? "Reviewer: On" : "Reviewer: Off",
      cls: requireReview ? "b-pass" : "b-muted",
      focusField: "review",
    },
    {
      key: "brief",
      label: hasBrief ? "Brief ✓" : "No part notes",
      cls: hasBrief ? "b-pass" : "b-muted",
      focusField: "purpose",
    }
  );

  const chkCount = countEnabledCheckpoints(c.checkpoints ?? c.autoPipeline?.checkpoints);
  if (chkCount > 0) {
    pills.push({
      key: "checkpoints",
      label: chkCount === 1 ? "1 Checkpoint" : `${chkCount} Checkpoints`,
      cls: "b-a",
      focusField: "checkpoints",
    });
  }
  if (c.skipAutoPipelines || c.autoPipeline?.skip_auto_pipelines) {
    pills.push({
      key: "skip_auto_pipelines",
      label: "Auto-pipelines off",
      cls: "b-warn",
      focusField: "checkpoints",
    });
  }

  const warnings = [];

  if (matPreset === "handheld" && !rigCalibrated && !confirmScale1to1) {
    warnings.push({
      key: "uncalibrated_scale",
      text: "⚠ No mat / rig cal — scale will need 2-Pt Caliper",
      cls: "b-warn",
      blocking: false,
      focusField: "scale",
    });
  }

  if (needsLocalExec && !codeExecEnabled) {
    warnings.push({
      key: "local_exec_off",
      text: "⚠ Local CAD exec OFF — will pause at handoff",
      cls: "b-warn",
      blocking: false,
      focusField: "settings",
    });
  }

  if ((aiNbvInfill || autoCad) && !avArmed) {
    warnings.push({
      key: "rig_unarmed",
      text: "⚠ AI Rig unarmed",
      cls: "b-warn",
      blocking: false,
      focusField: "rig",
    });
  }

  if (!providerConfigured) {
    warnings.push({
      key: "provider_unconfigured",
      text: "⚠ AI provider not configured",
      cls: "b-fail",
      blocking: true,
      focusField: "settings",
    });
  }

  const blockingCount = warnings.filter((w) => w.blocking).length;
  const warningCount = warnings.length;

  let readinessText = "Ready to Launch";
  if (blockingCount > 0) {
    readinessText =
      warningCount === 1
        ? "1 blocker to fix"
        : `${warningCount} items to review (${blockingCount} blocking)`;
  } else if (warningCount > 0) {
    readinessText =
      warningCount === 1
        ? "1 item to review"
        : `${warningCount} items to review`;
  }

  return {
    pills,
    warnings,
    blockingCount,
    warningCount,
    readinessText,
  };
}

/**
 * Determine whether the Pre-Flight Run Brief modal should intercept a motorized scan start.
 */
export function shouldOpenPreflightModal({
  autoPipeline,
  studioDefaults,
  readiness,
  fromPhysicalButton = false,
} = {}) {
  if (fromPhysicalButton) return false;
  if (!(autoPipeline?.enabled && autoPipeline?.auto_cad)) return false;

  const warnings = Array.isArray(readiness?.warnings) ? readiness.warnings : [];
  const hasBlocking = warnings.some((w) => Boolean(w?.blocking));
  const needsRigCheck = Boolean(autoPipeline?.ai_nbv_infill || autoPipeline?.auto_cad);
  const hasRigUnarmed = needsRigCheck && warnings.some((w) => w?.key === "rig_unarmed");

  if (hasBlocking || hasRigUnarmed) return true;
  if (autoPipeline?.preflight_confirmed_at) return false;
  if (studioDefaults?.skip_preflight_when_defaults_ready === true && warnings.length === 0) {
    return false;
  }
  return true;
}

function makeNode(d, tag, className = "", text = "") {
  const node = d.createElement(tag);
  if (className) node.className = className;
  if (text !== "" && text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

/**
 * Controller for the 4-section Pre-Flight Run Brief & Studio Defaults modal.
 */
export function createPreflightModalController({
  modalEl,
  doc = null,
  openModalFn = null,
  closeModalFn = null,
  getState = () => ({}),
  onSaveDefaults = null,
  onPersistProject = null,
  onCreateProject = null,
  onLaunchScan = null,
  onArmRig = null,
  onOpenSettings = null,
  onPrinterChange = null,
  getModelChoices = null,
  getDefaultModelForProvider = null,
  fetchProviderModelsFn = null,
  providerNeedsKeyFn = null,
  onSaveAiConfig = null,
} = {}) {
  const d = doc || modalEl?.ownerDocument || (typeof document !== "undefined" ? document : null);
  let openState = false;
  let currentMode = "launch";
  let draft = null;
  let initialSkipPreflight = false;
  let initialAiProvider = "";
  let initialModel = "";
  let modelLoadSeq = 0;
  let busy = false;
  let backdropWired = false;
  const refs = {};

  function availableProvidersList(live) {
    if (Array.isArray(live.providers) && live.providers.length > 0) {
      return live.providers.filter((p) => p && typeof p.id === "string" && p.id.trim());
    }
    const provId = String(live.provider || "").trim();
    if (!provId) return [];
    const fallbackModel = String(live.model || "").trim();
    return [{
      id: provId,
      name: compactProviderName(provId, live.providerLabel),
      default_model: fallbackModel,
      models: fallbackModel ? [fallbackModel] : [],
      requires_api_key: false,
    }];
  }

  function needsKeyForProvider(live, provId) {
    const id = String(provId || "").trim();
    if (!id) return false;
    if (typeof providerNeedsKeyFn === "function") {
      return Boolean(providerNeedsKeyFn(id, ""));
    }
    const meta = availableProvidersList(live).find((p) => p.id === id);
    if (!meta || meta.requires_api_key !== true) return false;
    return !(meta.api_key_configured === true || (id === live.provider && Boolean(live.providerConfigured)));
  }

  function providerIsConfigured(live, provId) {
    const id = String(provId || "").trim();
    if (!id) return false;
    if (needsKeyForProvider(live, id)) return false;
    if (id === String(live.provider || "").trim()) return Boolean(live.providerConfigured);
    const meta = availableProvidersList(live).find((p) => p.id === id);
    if (meta && typeof meta.available === "boolean") return meta.available;
    return true;
  }

  function choicesForDraftProvider(live, provId) {
    const id = String(provId || "").trim();
    if (!id) return [];
    let raw = [];
    if (typeof getModelChoices === "function") {
      const res = getModelChoices(id);
      if (Array.isArray(res)) raw = res;
    } else {
      const meta = availableProvidersList(live).find((p) => p.id === id);
      if (meta) {
        if (Array.isArray(meta.model_items) && meta.model_items.length) raw = meta.model_items;
        else if (Array.isArray(meta.models) && meta.models.length) raw = meta.models;
        else if (meta.default_model) raw = [meta.default_model];
      }
    }
    const seen = new Set();
    const out = [];
    const currentModel = String(draft?.model || "").trim();
    const pushItem = (entry) => {
      const itemId = typeof entry === "string" ? entry.trim() : String(entry?.id || "").trim();
      if (!itemId || seen.has(itemId)) return;
      seen.add(itemId);
      const itemLabel = typeof entry === "object" && entry && typeof entry.label === "string"
        ? entry.label.trim()
        : "";
      out.push({ id: itemId, label: itemLabel });
    };
    if (currentModel) pushItem(currentModel);
    raw.forEach(pushItem);
    return out.slice(0, 8);
  }

  function renderModelChips(live) {
    if (!refs.aiModelChips || !d || !draft) return;
    const picks = choicesForDraftProvider(live, draft.aiProvider);
    const cur = draft.model.trim();
    const chipNodes = picks.map((item) => {
      const active = item.id === cur;
      const chip = makeNode(
        d,
        "button",
        active ? "cad-model-chip active" : "cad-model-chip",
        formatModelLabel(item.id, item.label)
      );
      chip.type = "button";
      chip.title = item.id;
      chip.dataset.model = item.id;
      chip.setAttribute("aria-pressed", active ? "true" : "false");
      chip.disabled = busy;
      chip.addEventListener("click", () => {
        draft.model = item.id;
        if (refs.aiModel) refs.aiModel.value = item.id;
        syncDynamicSections();
      });
      return chip;
    });
    refs.aiModelChips.replaceChildren(...chipNodes);
  }

  function triggerModelDiscovery(provId) {
    const seq = ++modelLoadSeq;
    const id = String(provId || "").trim();
    if (typeof fetchProviderModelsFn !== "function" || !id) return;
    const live = readLiveState();
    if (needsKeyForProvider(live, id)) return;
    Promise.resolve(fetchProviderModelsFn(id))
      .then(() => {
        if (!openState || seq !== modelLoadSeq || !draft || draft.aiProvider !== id) return;
        renderModelChips(readLiveState());
      })
      .catch(() => {});
  }

  async function maybePersistAiConfig() {
    if (!draft) return;
    const nextProv = String(draft.aiProvider || "").trim();
    const nextModel = String(draft.model || "").trim();
    if (!nextProv || (nextProv === initialAiProvider && nextModel === initialModel)) return;
    const live = readLiveState();
    if (needsKeyForProvider(live, nextProv)) return;
    if (typeof onSaveAiConfig === "function") {
      await onSaveAiConfig({ ai_provider: nextProv, model: nextModel });
    }
  }

  function readLiveState() {
    const raw = typeof getState === "function" ? getState() : {};
    return raw && typeof raw === "object" ? raw : {};
  }

  function buildDraftFromState(live, mode, initialProjectName = null) {
    const defs = normalizeStudioDefaults(live.studioDefaults);
    const useDefsDirectly = mode === "studio_defaults" || mode === "new_project";
    const printers = Array.isArray(live.printers) ? live.printers : [];
    const activePrinterId = String(live.activePrinterId || printers[0]?.id || "");
    const activePrinter = printers.find((p) => p && p.id === activePrinterId) || null;
    const printerName = String(live.printerName || activePrinter?.name || "");

    const matPreset = useDefsDirectly
      ? defs.default_mat_preset
      : (VALID_MAT_PRESETS.has(String(live.matPreset || "")) ? String(live.matPreset) : defs.default_mat_preset);
    const goal = useDefsDirectly
      ? defs.default_cad_goal
      : (VALID_GOAL_SET.has(String(live.goal || "")) ? String(live.goal) : defs.default_cad_goal);
    const material = useDefsDirectly
      ? defs.default_material
      : (VALID_MATERIAL_SET.has(String(live.material || "")) ? String(live.material) : defs.default_material);
    const supportMaterial = useDefsDirectly
      ? defs.default_support_material
      : normalizeSupportMaterial(live.supportMaterial);
    const surfaceMode = useDefsDirectly
      ? defs.default_surface_mode
      : (VALID_SURFACE_MODES.has(String(live.surfaceMode || "")) ? String(live.surfaceMode) : defs.default_surface_mode);
    const captureProfile = useDefsDirectly
      ? defs.default_capture_profile
      : (VALID_CAPTURE_PROFILES.has(String(live.captureProfile || "")) ? String(live.captureProfile) : defs.default_capture_profile);
    const includeScanPhotos = true;
    const scanPhotoCount = useDefsDirectly
      ? defs.default_cad_scan_photo_count
      : clampPhotoCount(live.scanPhotoCount);
    const requireReview = useDefsDirectly
      ? defs.require_independent_review
      : (live.requireReview === undefined ? defs.require_independent_review : Boolean(live.requireReview));
    const featureFlags = useDefsDirectly
      ? [...defs.default_cad_feature_flags]
      : normalizeFlagList(live.featureFlags);
    const autopilotEnabled = useDefsDirectly
      ? defs.default_autopilot_enabled
      : Boolean(live.autoPipeline?.enabled);
    const autopilotAutoCad = useDefsDirectly
      ? defs.default_autopilot_auto_cad
      : (live.autoPipeline?.auto_cad === undefined ? defs.default_autopilot_auto_cad : Boolean(live.autoPipeline.auto_cad));
    const autopilotNbvInfill = useDefsDirectly
      ? defs.default_autopilot_nbv_infill
      : Boolean(live.autoPipeline?.ai_nbv_infill);
    const aiPrescanSetup = useDefsDirectly
      ? defs.default_ai_prescan_setup
      : Boolean(live.autoPipeline?.ai_prescan_setup);
    const checkpoints = useDefsDirectly
      ? normalizeCheckpoints(defs.default_checkpoints)
      : normalizeCheckpoints(live.checkpoints ?? live.autoPipeline?.checkpoints);
    const skipAutoPipelines = useDefsDirectly
      ? false
      : Boolean(live.skipAutoPipelines ?? live.autoPipeline?.skip_auto_pipelines);
    const pipelineOverrides = useDefsDirectly
      ? normalizePipelineOverrides(null, false)
      : normalizePipelineOverrides(live.pipelineOverrides ?? live.autoPipeline?.pipeline_overrides, skipAutoPipelines);

    initialSkipPreflight = defs.skip_preflight_when_defaults_ready;
    const aiProvider = String(live.provider || "").trim();
    const model = String(live.model || "").trim();
    initialAiProvider = aiProvider;
    initialModel = model;

    return {
      projectName: mode === "new_project"
        ? String(initialProjectName ?? "")
        : String(live.projectName || ""),
      matPreset,
      surfaceMode,
      captureProfile,
      activePrinterId,
      printerName,
      material,
      supportMaterial,
      goal,
      purpose: mode === "new_project" ? "" : String(live.purpose || ""),
      notes: mode === "new_project" ? "" : String(live.notes || ""),
      featureFlags,
      includeScanPhotos,
      scanPhotoCount,
      requireReview,
      autopilotEnabled,
      autopilotAutoCad,
      autopilotNbvInfill,
      aiPrescanSetup,
      checkpoints,
      skipAutoPipelines: pipelineOverrides.mode === "none",
      pipelineOverrides,
      aiProvider,
      model,
      saveAsDefaults: mode === "studio_defaults",
      skipPreflight: defs.skip_preflight_when_defaults_ready,
    };
  }

  function computeDraftReadiness(live) {
    const effProvider = String(draft.aiProvider || live.provider || "").trim();
    return computeAutopilotReadiness({
      ...live,
      matPreset: draft.matPreset,
      goal: draft.goal,
      material: draft.material,
      supportMaterial: draft.supportMaterial,
      printerName: draft.printerName,
      includeScanPhotos: draft.includeScanPhotos,
      scanPhotoCount: draft.scanPhotoCount,
      requireReview: draft.requireReview,
      purpose: draft.purpose,
      notes: draft.notes,
      surfaceMode: draft.surfaceMode,
      captureProfile: draft.captureProfile,
      autoCad: draft.autopilotAutoCad,
      aiNbvInfill: draft.autopilotNbvInfill,
      checkpoints: draft.checkpoints,
      skipAutoPipelines: Boolean(draft.skipAutoPipelines),
      provider: effProvider,
      model: draft.model.trim(),
      needsLocalExec: LOCAL_CLI_PROVIDERS.has(effProvider),
      providerConfigured: providerIsConfigured(live, effProvider),
    });
  }

  function buildDefaultsPayload() {
    return {
      default_mat_preset: VALID_MAT_PRESETS.has(draft.matPreset)
        ? draft.matPreset
        : DEFAULT_STUDIO_PREFS.default_mat_preset,
      default_material: draft.material,
      default_support_material: normalizeSupportMaterial(draft.supportMaterial),
      default_checkpoints: normalizeCheckpoints(draft.checkpoints),
      default_cad_goal: draft.goal,
      default_cad_feature_flags: normalizeFlagList(draft.featureFlags),
      default_cad_include_scan_photos: Boolean(draft.includeScanPhotos),
      default_cad_scan_photo_count: clampPhotoCount(draft.scanPhotoCount),
      require_independent_review: Boolean(draft.requireReview),
      default_surface_mode: draft.surfaceMode,
      default_capture_profile: draft.captureProfile,
      default_autopilot_enabled: Boolean(draft.autopilotEnabled),
      default_autopilot_auto_cad: Boolean(draft.autopilotAutoCad),
      default_autopilot_nbv_infill: Boolean(draft.autopilotNbvInfill),
      default_ai_prescan_setup: Boolean(draft.aiPrescanSetup),
      skip_preflight_when_defaults_ready: Boolean(draft.skipPreflight),
    };
  }

  function buildProjectPayload({ confirmPreflight = false } = {}) {
    const payload = {
      projectName: draft.projectName.trim(),
      matPreset: VALID_MAT_PRESETS.has(draft.matPreset) ? draft.matPreset : "standard",
      surfaceMode: draft.surfaceMode,
      captureProfile: draft.captureProfile,
      activePrinterId: draft.activePrinterId,
      material: draft.material,
      supportMaterial: normalizeSupportMaterial(draft.supportMaterial),
      checkpoints: normalizeCheckpoints(draft.checkpoints),
      skipAutoPipelines: Boolean(draft.skipAutoPipelines),
      pipelineOverrides: normalizePipelineOverrides(
        draft.skipAutoPipelines ? { ...draft.pipelineOverrides, mode: "none" } : (draft.pipelineOverrides?.mode === "none" ? { ...draft.pipelineOverrides, mode: "auto" } : draft.pipelineOverrides),
        Boolean(draft.skipAutoPipelines)
      ),
      goal: draft.goal,
      purpose: draft.purpose.trim().slice(0, 400),
      notes: draft.notes,
      featureFlags: normalizeFlagList(draft.featureFlags),
      includeScanPhotos: Boolean(draft.includeScanPhotos),
      scanPhotoCount: clampPhotoCount(draft.scanPhotoCount),
      requireReview: Boolean(draft.requireReview),
      autopilotEnabled: Boolean(draft.autopilotEnabled),
      autopilotAutoCad: Boolean(draft.autopilotAutoCad),
      autopilotNbvInfill: Boolean(draft.autopilotNbvInfill),
      aiPrescanSetup: Boolean(draft.aiPrescanSetup),
      aiProvider: String(draft.aiProvider || "").trim(),
      model: String(draft.model || "").trim(),
      confirmPreflight: Boolean(confirmPreflight),
    };
    if (confirmPreflight) {
      payload.preflight_confirmed_at = new Date().toISOString();
    }
    return payload;
  }

  function focusFieldInModal(focusField) {
    if (!focusField) return;
    const targetMap = {
      partName: refs.partName,
      name: refs.partName,
      mat: refs.matPreset,
      surface: refs.surfaceMode,
      scale: refs.matPreset || refs.surfaceMode,
      rig: refs.btnArmRig && !refs.btnArmRig.hidden ? refs.btnArmRig : refs.rigPill,
      printer: refs.printerSelect,
      material: refs.materialSelect,
      goal: refs.goalButtons?.find((b) => b.dataset?.goal === draft.goal) || refs.goalButtons?.[0],
      purpose: refs.purpose,
      photos: refs.includePhotos,
      review: refs.requireReview,
      checkpoints: refs.checkpointsGrid,
      provider: refs.aiProvider,
      model: refs.aiModel,
      settings: refs.btnConfigure,
    };
    const el = targetMap[focusField];
    if (el && typeof el.focus === "function" && !el.disabled && !el.hidden) {
      el.focus();
    }
  }

  function syncDynamicSections() {
    if (!draft) return;
    const live = readLiveState();
    const readiness = computeDraftReadiness(live);

    // Header readiness badge (hidden in global studio_defaults mode)
    if (refs.readinessBadge) {
      if (currentMode === "studio_defaults") {
        refs.readinessBadge.hidden = true;
      } else {
        refs.readinessBadge.hidden = false;
        if (readiness.blockingCount > 0) {
          refs.readinessBadge.className = "badge b-fail";
        } else if (readiness.warningCount > 0) {
          refs.readinessBadge.className = "badge b-warn";
        } else {
          refs.readinessBadge.className = "badge b-pass";
        }
        refs.readinessBadge.textContent = readiness.readinessText;
      }
    }

    // Section 1 scale status pill
    if (refs.scaleStatus) {
      const matPreset = String(draft.matPreset || live.matPreset || "standard");
      const rigCal = Boolean(live.rigCalibrated);
      const confirm1to1 = Boolean(live.confirmScale1to1);
      if (matPreset !== "handheld") {
        refs.scaleStatus.className = "badge b-pass";
        refs.scaleStatus.textContent = "ArUco Mat ✓";
      } else if (rigCal) {
        refs.scaleStatus.className = "badge b-pass";
        refs.scaleStatus.textContent = "Rig Cal ✓";
      } else if (confirm1to1) {
        refs.scaleStatus.className = "badge b-pass";
        refs.scaleStatus.textContent = "1:1 Scale Confirmed ✓";
      } else {
        refs.scaleStatus.className = "badge b-warn";
        refs.scaleStatus.textContent = '⚠ Scale Pending — check "Confirm 1:1" or plan 2-Pt Caliper';
      }
    }

    // Section 2 workflow / autopilot + rig readiness
    if (refs.autopilotEnabled) refs.autopilotEnabled.checked = Boolean(draft.autopilotEnabled);
    if (refs.autopilotAutoCad) {
      refs.autopilotAutoCad.checked = Boolean(draft.autopilotAutoCad);
      refs.autopilotAutoCad.disabled = !draft.autopilotEnabled && currentMode === "new_project";
    }
    if (refs.autopilotNbv) {
      refs.autopilotNbv.checked = Boolean(draft.autopilotNbvInfill);
      refs.autopilotNbv.disabled = !draft.autopilotEnabled && currentMode === "new_project";
    }
    if (refs.autopilotRigNote) {
      const needsNote = draft.autopilotEnabled && (draft.autopilotAutoCad || draft.autopilotNbvInfill);
      if (needsNote && !live.avEnabled) {
        refs.autopilotRigNote.hidden = false;
        refs.autopilotRigNote.textContent = "Note: AI Rig Control is off in CAD Settings — enable it later if you want AI close-ups or NBV infill.";
      } else if (needsNote && !live.avArmed) {
        refs.autopilotRigNote.hidden = false;
        refs.autopilotRigNote.textContent = "Tip: You can arm AI Rig Control on the Scan tab before starting if you want AI close-ups or NBV infill.";
      } else {
        refs.autopilotRigNote.hidden = true;
        refs.autopilotRigNote.textContent = "";
      }
    }

    if (refs.checkpointsGrid && d) {
      renderCheckpointsFieldset(d, refs.checkpointsGrid, {
        idPrefix: "pfChk",
        values: draft.checkpoints,
        disabled: busy,
        showSkipAutoPipelines: currentMode !== "studio_defaults",
        skipAutoPipelines: Boolean(draft.skipAutoPipelines),
        onChange: (next) => {
          draft.checkpoints = next;
          syncDynamicSections();
        },
        onSkipAutoPipelinesChange: (checked) => {
          draft.skipAutoPipelines = Boolean(checked);
          draft.pipelineOverrides = normalizePipelineOverrides(
            { ...(draft.pipelineOverrides || {}), mode: checked ? "none" : "auto" },
            Boolean(checked)
          );
          syncDynamicSections();
        },
      });
    }

    if (refs.presetSummary) {
      refs.presetSummary.textContent =
        String(live.presetSummary || "").trim() || "4-ring calibrated CAD capture";
    }
    if (refs.rigPill) {
      const avEnabled = Boolean(live.avEnabled);
      const avArmed = Boolean(live.avArmed);
      if (avArmed) {
        refs.rigPill.className = "badge b-pass";
        refs.rigPill.textContent = "AI Rig Armed ✓";
      } else if (!avEnabled) {
        refs.rigPill.className = "badge b-warn";
        refs.rigPill.textContent = "AI Rig Disabled";
      } else {
        refs.rigPill.className = "badge b-warn";
        refs.rigPill.textContent = "AI Rig Unarmed";
      }
    }
    if (refs.btnArmRig) {
      refs.btnArmRig.hidden = Boolean(live.avArmed) || currentMode === "new_project" || currentMode === "studio_defaults";
      refs.btnArmRig.disabled = busy;
      refs.btnArmRig.textContent = "Arm AI Rig Control";
    }

    // Section 3 goal radios & hint
    if (Array.isArray(refs.goalButtons)) {
      refs.goalButtons.forEach((btn) => {
        const active = btn.dataset?.goal === draft.goal;
        btn.className = active ? "cad-goal-btn active" : "cad-goal-btn";
        btn.setAttribute("aria-checked", active ? "true" : "false");
        btn.tabIndex = active ? 0 : -1;
      });
    }
    if (refs.goalHint) {
      refs.goalHint.textContent = CAD_GOAL_HINTS[draft.goal] || CAD_GOAL_HINTS.exact_replica;
    }

    // Feature flag chips
    if (Array.isArray(refs.flagButtons)) {
      const flagSet = new Set(draft.featureFlags);
      refs.flagButtons.forEach((btn) => {
        const flag = btn.dataset?.flag || "";
        const label = CAD_FEATURE_FLAG_LABELS[flag] || flag;
        const active = flagSet.has(flag);
        btn.className = active ? "cad-flag-chip active" : "cad-flag-chip";
        btn.setAttribute("aria-pressed", active ? "true" : "false");
        btn.textContent = active ? `✓ ${label}` : label;
      });
    }

    // Photos are always available to agents via MCP; no approval toggle needed.

    // Section 4 AI Model & Execution summary
    const effProvider = String(draft.aiProvider || live.provider || "").trim();
    const effModel = draft.model.trim();
    if (refs.aiSummaryText) {
      const prov = compactProviderName(effProvider, effProvider === live.provider ? live.providerLabel : "");
      const ad = compactAdapterName(live.adapter, live.adapterLabel);
      const aiPart = effModel ? `${prov} (${formatModelLabel(effModel)})` : prov;
      const execPart = live.codeExecEnabled ? "On" : "Off";
      refs.aiSummaryText.textContent = `AI: ${aiPart} · CAD: ${ad} · Local Exec: ${execPart}`;
    }
    if (refs.aiProvider) {
      refs.aiProvider.disabled = busy;
      if (effProvider && refs.aiProvider.value !== effProvider) refs.aiProvider.value = effProvider;
    }
    if (refs.aiModel) {
      refs.aiModel.disabled = busy;
    }
    if (refs.aiKeyHint) {
      refs.aiKeyHint.hidden = !needsKeyForProvider(live, effProvider);
    }
    renderModelChips(live);

    // Warnings list inside Section 4
    if (refs.warningsList) {
      if (readiness.warnings.length > 0) {
        const nodes = readiness.warnings.map((w) => {
          const item = makeNode(d, "div", `badge ${w.cls}`, w.text);
          item.dataset.warningKey = w.key;
          return item;
        });
        refs.warningsList.replaceChildren(...nodes);
        refs.warningsList.hidden = false;
      } else {
        refs.warningsList.replaceChildren();
        refs.warningsList.hidden = true;
      }
    }

    // Footer action buttons per mode
    if (refs.btnCreateProject) {
      refs.btnCreateProject.hidden = currentMode !== "new_project";
      refs.btnCreateProject.disabled = busy;
    }
    if (refs.btnLaunch) {
      refs.btnLaunch.hidden = currentMode !== "launch";
      refs.btnLaunch.disabled = busy || readiness.blockingCount > 0;
    }
    if (refs.btnSaveOnly) {
      refs.btnSaveOnly.hidden = currentMode === "new_project";
      refs.btnSaveOnly.disabled = busy;
      refs.btnSaveOnly.textContent =
        currentMode === "studio_defaults"
          ? "Save Studio Defaults"
          : (currentMode === "edit_brief" ? "Save Changes" : "Save Only");
    }
  }

  async function handleCreateProject() {
    if (busy || !draft) return;
    busy = true;
    syncDynamicSections();
    try {
      const projectPayload = buildProjectPayload({ confirmPreflight: true });
      if (draft.saveAsDefaults && typeof onSaveDefaults === "function") {
        await onSaveDefaults(buildDefaultsPayload());
      } else if (
        draft.skipPreflight !== initialSkipPreflight &&
        typeof onSaveDefaults === "function"
      ) {
        await onSaveDefaults({ skip_preflight_when_defaults_ready: Boolean(draft.skipPreflight) });
      }
      if (typeof onCreateProject === "function") {
        const created = await onCreateProject(projectPayload);
        if (created === false) return;
      }
      await maybePersistAiConfig();
      close();
    } finally {
      busy = false;
      if (openState) syncDynamicSections();
    }
  }

  async function handleSaveOnly() {
    if (busy || !draft) return;
    busy = true;
    syncDynamicSections();
    try {
      if (currentMode !== "studio_defaults" && typeof onPersistProject === "function") {
        await onPersistProject(buildProjectPayload({ confirmPreflight: false }));
      }
      if (draft.saveAsDefaults && typeof onSaveDefaults === "function") {
        await onSaveDefaults(buildDefaultsPayload());
      } else if (
        draft.skipPreflight !== initialSkipPreflight &&
        typeof onSaveDefaults === "function"
      ) {
        await onSaveDefaults({ skip_preflight_when_defaults_ready: Boolean(draft.skipPreflight) });
      }
      await maybePersistAiConfig();
      close();
    } finally {
      busy = false;
      if (openState) syncDynamicSections();
    }
  }

  async function handleLaunch() {
    if (busy || !draft) return;
    const live = readLiveState();
    const readiness = computeDraftReadiness(live);
    if (readiness.blockingCount > 0) return;

    busy = true;
    syncDynamicSections();
    try {
      const projectPayload = buildProjectPayload({ confirmPreflight: true });
      if (typeof onPersistProject === "function") {
        await onPersistProject(projectPayload);
      }
      if (draft.saveAsDefaults && typeof onSaveDefaults === "function") {
        await onSaveDefaults(buildDefaultsPayload());
      } else if (
        draft.skipPreflight !== initialSkipPreflight &&
        typeof onSaveDefaults === "function"
      ) {
        await onSaveDefaults({ skip_preflight_when_defaults_ready: Boolean(draft.skipPreflight) });
      }
      await maybePersistAiConfig();
      close();
      if (typeof onLaunchScan === "function") {
        await onLaunchScan(projectPayload);
      }
    } finally {
      busy = false;
      if (openState) syncDynamicSections();
    }
  }

  function render() {
    if (!modalEl || !d || !draft) return;
    const live = readLiveState();

    if (!backdropWired) {
      backdropWired = true;
      modalEl.addEventListener("click", (ev) => {
        if (ev.target === modalEl) close();
      });
    }

    const card = makeNode(d, "div", "modal-card preflight-card");

    // --- Header ---
    const head = makeNode(d, "div", "modal-head preflight-head");
    const headLeft = makeNode(d, "div", "preflight-head-left");
    const titleRow = makeNode(d, "div", "row-auto");
    const isStudioDefaults = currentMode === "studio_defaults";
    const isEditBrief = currentMode === "edit_brief";
    const titleEl = makeNode(
      d,
      "h2",
      "preflight-title",
      isStudioDefaults
        ? "Studio Defaults"
        : (currentMode === "new_project"
            ? "New Project Setup"
            : (isEditBrief ? "CAD Engineering Brief" : "Pre-Flight Check — Scan → Mesh → CAD"))
    );
    titleEl.id = "preflightTitle";

    const readinessBadge = makeNode(d, "span", "badge b-pass", "Ready to Launch");
    readinessBadge.id = "pfReadinessBadge";
    readinessBadge.hidden = isStudioDefaults;
    refs.readinessBadge = readinessBadge;

    titleRow.appendChild(titleEl);
    titleRow.appendChild(readinessBadge);
    headLeft.appendChild(titleRow);

    const subtitleEl = makeNode(
      d,
      "div",
      "preflight-subtitle",
      isStudioDefaults
        ? "Applied automatically to new projects and pre-flight checks"
        : (currentMode === "new_project"
            ? "Choose crucial scan & CAD settings for this part (pre-filled from your Studio Defaults)."
            : (isEditBrief
                ? `Advanced CAD context for ${draft.projectName || "Untitled Project"} (scan & filament settings live in Stage 1)`
                : `Project: ${draft.projectName || "Untitled Project"}`))
    );
    subtitleEl.id = "pfProjectSubtitle";
    refs.subtitleEl = subtitleEl;
    headLeft.appendChild(subtitleEl);

    const closeBtn = makeNode(d, "button", "sm ghost", "✕ Close");
    closeBtn.type = "button";
    closeBtn.id = "pfBtnClose";
    closeBtn.setAttribute("aria-label", "Close Pre-Flight modal");
    closeBtn.addEventListener("click", () => close());

    head.appendChild(headLeft);
    head.appendChild(closeBtn);
    card.appendChild(head);

    // --- Scrollable Body ---
    const body = makeNode(d, "div", "preflight-body");

    // Section 1 — Part, Mat & Surface (hidden in edit_brief to avoid duplicating Stage 1; Part Name hidden in studio_defaults)
    if (!isEditBrief) {
      const sec1 = makeNode(d, "section", "panel-sub preflight-section");
      sec1.appendChild(
        makeNode(d, "div", "section-kicker", isStudioDefaults ? "1. Default Mat & Surface" : "1. Part, Mat & Surface")
      );

      const sec1Grid = makeNode(d, "div", "field-grid-2");

      if (!isStudioDefaults) {
        const nameField = makeNode(d, "div", "field");
        const nameLbl = makeNode(d, "label", "", "Part Name");
        nameLbl.setAttribute("for", "pfPartName");
        const partNameInput = makeNode(d, "input", "pf-input");
        partNameInput.id = "pfPartName";
        partNameInput.type = "text";
        partNameInput.placeholder = "e.g. Mounting Bracket v2";
        partNameInput.value = draft.projectName;
        partNameInput.addEventListener("input", () => {
          draft.projectName = partNameInput.value;
          if (refs.subtitleEl && currentMode !== "studio_defaults" && currentMode !== "new_project") {
            refs.subtitleEl.textContent = `Project: ${draft.projectName.trim() || "Untitled Project"}`;
          }
        });
        refs.partName = partNameInput;
        nameField.appendChild(nameLbl);
        nameField.appendChild(partNameInput);
        sec1Grid.appendChild(nameField);
      } else {
        refs.partName = null;
      }

      const matPresetField = makeNode(d, "div", "field");
      const matPresetLbl = makeNode(d, "label", "", "Calibration Mat");
      matPresetLbl.setAttribute("for", "pfMatPreset");
      const matPresetSelect = makeNode(d, "select", "pf-select");
      matPresetSelect.id = "pfMatPreset";
      MAT_PRESET_CHOICES.forEach(([val, lbl]) => {
        const opt = makeNode(d, "option", "", lbl);
        opt.value = val;
        matPresetSelect.appendChild(opt);
      });
      matPresetSelect.value = draft.matPreset;
      matPresetSelect.addEventListener("change", () => {
        draft.matPreset = VALID_MAT_PRESETS.has(matPresetSelect.value) ? matPresetSelect.value : "standard";
        syncDynamicSections();
      });
      refs.matPreset = matPresetSelect;
      matPresetField.appendChild(matPresetLbl);
      matPresetField.appendChild(matPresetSelect);

      const surfField = makeNode(d, "div", "field");
      const surfLbl = makeNode(d, "label", "", "Surface Finish");
      surfLbl.setAttribute("for", "pfSurfaceMode");
      const surfSelect = makeNode(d, "select", "pf-select");
      surfSelect.id = "pfSurfaceMode";
      const surfOptStd = makeNode(d, "option", "", "Textured / Matte");
      surfOptStd.value = "standard";
      const surfOptSmooth = makeNode(d, "option", "", "Smooth / Single-Color Plastic");
      surfOptSmooth.value = "smooth_plastic";
      surfSelect.appendChild(surfOptStd);
      surfSelect.appendChild(surfOptSmooth);
      surfSelect.value = draft.surfaceMode;
      surfSelect.addEventListener("change", () => {
        draft.surfaceMode = surfSelect.value === "smooth_plastic" ? "smooth_plastic" : "standard";
        syncDynamicSections();
      });
      refs.surfaceMode = surfSelect;
      surfField.appendChild(surfLbl);
      surfField.appendChild(surfSelect);

      if (isStudioDefaults) {
        sec1Grid.appendChild(matPresetField);
        sec1Grid.appendChild(surfField);
        sec1.appendChild(sec1Grid);
        refs.scaleStatus = null;
      } else {
        sec1Grid.appendChild(surfField);
        sec1.appendChild(sec1Grid);

        const matRow = makeNode(d, "div", "field-grid-2");
        matRow.appendChild(matPresetField);
        const scaleCol = makeNode(d, "div", "field");
        scaleCol.appendChild(makeNode(d, "label", "", "Scale Status"));
        const scalePill = makeNode(d, "span", "badge b-pass", "ArUco Mat ✓");
        scalePill.id = "pfScaleStatus";
        refs.scaleStatus = scalePill;
        scaleCol.appendChild(scalePill);
        matRow.appendChild(scaleCol);
        sec1.appendChild(matRow);
      }
      body.appendChild(sec1);
    } else {
      refs.partName = null;
      refs.matPreset = null;
      refs.surfaceMode = null;
      refs.scaleStatus = null;
    }

    // Section 2 — Workflow & Autopilot / Rig Readiness
    const sec2 = makeNode(d, "section", "panel-sub preflight-section");
    if (currentMode === "new_project" || currentMode === "studio_defaults") {
      sec2.appendChild(makeNode(d, "div", "section-kicker", "2. Workflow & Autopilot"));
      const apChecks = makeNode(d, "div", "preflight-toggle-row");

      const apEnLbl = makeNode(d, "label", "check-pill preflight-check-pill");
      const chkApEn = makeNode(d, "input");
      chkApEn.type = "checkbox";
      chkApEn.id = "pfAutopilotEnabled";
      chkApEn.checked = Boolean(draft.autopilotEnabled);
      chkApEn.addEventListener("change", () => {
        draft.autopilotEnabled = Boolean(chkApEn.checked);
        syncDynamicSections();
      });
      refs.autopilotEnabled = chkApEn;
      apEnLbl.appendChild(chkApEn);
      apEnLbl.appendChild(makeNode(d, "span", "", "Zero-Touch Autopilot (Scan → Mesh → CAD)"));

      const apCadLbl = makeNode(d, "label", "check-pill preflight-check-pill");
      const chkApCad = makeNode(d, "input");
      chkApCad.type = "checkbox";
      chkApCad.id = "pfAutopilotAutoCad";
      chkApCad.checked = Boolean(draft.autopilotAutoCad);
      chkApCad.addEventListener("change", () => {
        draft.autopilotAutoCad = Boolean(chkApCad.checked);
        syncDynamicSections();
      });
      refs.autopilotAutoCad = chkApCad;
      apCadLbl.appendChild(chkApCad);
      apCadLbl.appendChild(makeNode(d, "span", "", "Auto-run AI Mesh → CAD after scan"));

      const apNbvLbl = makeNode(d, "label", "check-pill preflight-check-pill");
      const chkApNbv = makeNode(d, "input");
      chkApNbv.type = "checkbox";
      chkApNbv.id = "pfAutopilotNbv";
      chkApNbv.checked = Boolean(draft.autopilotNbvInfill);
      chkApNbv.addEventListener("change", () => {
        draft.autopilotNbvInfill = Boolean(chkApNbv.checked);
        syncDynamicSections();
      });
      refs.autopilotNbv = chkApNbv;
      apNbvLbl.appendChild(chkApNbv);
      apNbvLbl.appendChild(makeNode(d, "span", "", "AI Active Vision NBV mesh infill"));

      const apPrescanLbl = makeNode(d, "label", "check-pill preflight-check-pill");
      const chkApPrescan = makeNode(d, "input");
      chkApPrescan.type = "checkbox";
      chkApPrescan.id = "pfAiPrescanSetup";
      chkApPrescan.checked = Boolean(draft.aiPrescanSetup);
      chkApPrescan.addEventListener("change", () => {
        draft.aiPrescanSetup = Boolean(chkApPrescan.checked);
        syncDynamicSections();
      });
      refs.aiPrescanSetup = chkApPrescan;
      apPrescanLbl.appendChild(chkApPrescan);
      apPrescanLbl.appendChild(makeNode(d, "span", "", "AI Scan Setup (Auto-Zoom, Focus & Light)"));

      apChecks.appendChild(apEnLbl);
      apChecks.appendChild(apCadLbl);
      apChecks.appendChild(apNbvLbl);
      apChecks.appendChild(apPrescanLbl);
      sec2.appendChild(apChecks);

      const apRigNote = makeNode(d, "div", "preflight-hint", "");
      apRigNote.id = "pfAutopilotRigNote";
      apRigNote.hidden = true;
      refs.autopilotRigNote = apRigNote;
      sec2.appendChild(apRigNote);
    } else if (!isEditBrief) {
      sec2.appendChild(makeNode(d, "div", "section-kicker", "2. Capture & Rig Readiness"));
      const sec2Row = makeNode(d, "div", "preflight-between-row");
      const presetSum = makeNode(d, "span", "preflight-preset-text", "");
      presetSum.id = "pfPresetSummary";
      refs.presetSummary = presetSum;

      const rigActions = makeNode(d, "div", "row-auto");
      const rigPill = makeNode(d, "span", "badge b-warn", "AI Rig Unarmed");
      rigPill.id = "pfRigStatusPill";
      refs.rigPill = rigPill;
      const armBtn = makeNode(d, "button", "sm emerald", "Arm AI Rig Control");
      armBtn.type = "button";
      armBtn.id = "pfBtnArmRig";
      armBtn.addEventListener("click", async () => {
        if (typeof onArmRig === "function") {
          await onArmRig(armBtn);
          syncDynamicSections();
        }
      });
      refs.btnArmRig = armBtn;
      rigActions.appendChild(rigPill);
      rigActions.appendChild(armBtn);

      sec2Row.appendChild(presetSum);
      sec2Row.appendChild(rigActions);
      sec2.appendChild(sec2Row);
    } else {
      refs.presetSummary = null;
      refs.rigPill = null;
      refs.btnArmRig = null;
    }

    const chkSub = makeNode(d, "div", "pf-checkpoints-section");
    chkSub.setAttribute("data-testid", "pf-checkpoints-section");
    const chkHead = makeNode(d, "div", "s1-checkpoints-head");
    chkHead.appendChild(makeNode(d, "span", "s1-checkpoints-title", "Workflow Checkpoints"));
    chkHead.appendChild(makeNode(d, "span", "s1-hint", "Gates that must be green before OrbitScan continues"));
    chkSub.appendChild(chkHead);
    const chkGrid = makeNode(d, "div", "s1-checkpoints-grid");
    chkGrid.id = "pfCheckpointsGrid";
    chkGrid.setAttribute("data-testid", "pf-checkpoints-grid");
    refs.checkpointsGrid = chkGrid;
    chkSub.appendChild(chkGrid);
    sec2.appendChild(chkSub);
    body.appendChild(sec2);

    // Section 3 — Print & CAD Intent (in edit_brief, omit Printer/Filament/Support controls that live in Stage 1)
    const sec3 = makeNode(d, "section", "panel-sub preflight-section");
    sec3.appendChild(
      makeNode(d, "div", "section-kicker", isEditBrief ? "1. CAD Engineering Context" : "3. Print & CAD Intent")
    );

    if (!isEditBrief) {
      const sec3Grid = makeNode(d, "div", "field-grid-2");

      const printerField = makeNode(d, "div", "field");
      const printerLbl = makeNode(d, "label", "", "Target 3D Printer");
      printerLbl.setAttribute("for", "pfPrinterSelect");
      const printerSelect = makeNode(d, "select", "pf-select");
      printerSelect.id = "pfPrinterSelect";
      const printersList = Array.isArray(live.printers) ? live.printers : [];
      if (printersList.length > 0) {
        printersList.forEach((p) => {
          if (!p || !p.id) return;
          const opt = makeNode(d, "option", "", p.name || p.id);
          opt.value = String(p.id);
          printerSelect.appendChild(opt);
        });
        printerSelect.value = draft.activePrinterId || String(printersList[0].id);
      } else {
        const opt = makeNode(d, "option", "", draft.printerName || "Default Printer");
        opt.value = draft.activePrinterId || "default";
        printerSelect.appendChild(opt);
        printerSelect.value = opt.value;
      }
      printerSelect.addEventListener("change", () => {
        draft.activePrinterId = printerSelect.value;
        const found = printersList.find((p) => p && String(p.id) === printerSelect.value);
        draft.printerName = found ? String(found.name || found.id) : draft.printerName;
        if (typeof onPrinterChange === "function") onPrinterChange(draft.activePrinterId);
        syncDynamicSections();
      });
      refs.printerSelect = printerSelect;
      printerField.appendChild(printerLbl);
      printerField.appendChild(printerSelect);

      const matField = makeNode(d, "div", "field");
      const matLbl = makeNode(d, "label", "", "Target Filament");
      matLbl.setAttribute("for", "pfMaterialSelect");
      const matSelect = makeNode(d, "select", "pf-select");
      matSelect.id = "pfMaterialSelect";
      STUDIO_MATERIALS.forEach((m) => {
        const opt = makeNode(d, "option", "", m);
        opt.value = m;
        matSelect.appendChild(opt);
      });
      matSelect.value = draft.material;
      matSelect.addEventListener("change", () => {
        draft.material = VALID_MATERIAL_SET.has(matSelect.value) ? matSelect.value : "PETG";
        syncDynamicSections();
      });
      refs.materialSelect = matSelect;
      matField.appendChild(matLbl);
      matField.appendChild(matSelect);

      sec3Grid.appendChild(printerField);
      sec3Grid.appendChild(matField);

      const supField = makeNode(d, "div", "field");
      const supLbl = makeNode(d, "label", "", "Support Material");
      supLbl.setAttribute("for", "pfSupportMaterialSelect");
      const supSelect = makeNode(d, "select", "pf-select");
      supSelect.id = "pfSupportMaterialSelect";
      supSelect.title = "The layers of support that touch the part. A second material needs a multi-material printer.";
      SUPPORT_MATERIAL_CHOICES.forEach(([value, label]) => {
        const opt = makeNode(d, "option", "", label);
        opt.value = value;
        supSelect.appendChild(opt);
      });
      supSelect.value = draft.supportMaterial;
      supSelect.addEventListener("change", () => {
        draft.supportMaterial = normalizeSupportMaterial(supSelect.value);
        syncDynamicSections();
      });
      supField.appendChild(supLbl);
      supField.appendChild(supSelect);
      sec3Grid.appendChild(supField);
      sec3.appendChild(sec3Grid);
    } else {
      refs.printerSelect = null;
      refs.materialSelect = null;
    }

    // Rebuild Goal radiogroup
    const goalField = makeNode(d, "div", "field");
    const goalLbl = makeNode(d, "label", "", "Rebuild Goal");
    goalLbl.id = "pfGoalLabel";
    const goalGroup = makeNode(d, "div", "seg-group cad-goal-group");
    goalGroup.id = "pfGoalGroup";
    goalGroup.setAttribute("role", "radiogroup");
    goalGroup.setAttribute("aria-labelledby", "pfGoalLabel");

    const goalDefs = [
      ["exact_replica", "Exact Replica"],
      ["functional_replacement", "Functional"],
      ["fit_dummy", "Fit Dummy"],
    ];
    refs.goalButtons = [];
    goalDefs.forEach(([goalId, goalLabel], idx) => {
      const btn = makeNode(d, "button", "cad-goal-btn", goalLabel);
      btn.type = "button";
      btn.setAttribute("role", "radio");
      btn.dataset.goal = goalId;
      btn.addEventListener("click", () => {
        draft.goal = goalId;
        syncDynamicSections();
      });
      btn.addEventListener("keydown", (ev) => {
        if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key)) return;
        ev.preventDefault();
        const step = ev.key === "ArrowRight" || ev.key === "ArrowDown" ? 1 : -1;
        const nextIdx = (idx + step + goalDefs.length) % goalDefs.length;
        draft.goal = goalDefs[nextIdx][0];
        syncDynamicSections();
        refs.goalButtons[nextIdx]?.focus?.();
      });
      refs.goalButtons.push(btn);
      goalGroup.appendChild(btn);
    });
    const goalHint = makeNode(d, "div", "preflight-hint", CAD_GOAL_HINTS[draft.goal]);
    goalHint.id = "pfGoalHint";
    refs.goalHint = goalHint;
    goalField.appendChild(goalLbl);
    goalField.appendChild(goalGroup);
    goalField.appendChild(goalHint);
    sec3.appendChild(goalField);

    // Purpose input
    const purposeField = makeNode(d, "div", "field");
    const purposeLbl = makeNode(d, "label", "", "What does it fit or do?");
    purposeLbl.setAttribute("for", "pfPurpose");
    const purposeInput = makeNode(d, "input", "pf-input");
    purposeInput.id = "pfPurpose";
    purposeInput.type = "text";
    purposeInput.maxLength = 400;
    purposeInput.placeholder = "e.g. Clips onto a 22 mm handlebar, routes cable through rear slot…";
    purposeInput.value = draft.purpose;
    purposeInput.addEventListener("input", () => {
      draft.purpose = purposeInput.value;
      syncDynamicSections();
    });
    refs.purpose = purposeInput;
    purposeField.appendChild(purposeLbl);
    purposeField.appendChild(purposeInput);
    sec3.appendChild(purposeField);

    // Feature flags 6-chip grid
    const flagsField = makeNode(d, "div", "field");
    flagsField.appendChild(makeNode(d, "label", "", "Features to Keep or Ignore"));
    const flagsGrid = makeNode(d, "div", "cad-flag-grid");
    flagsGrid.id = "pfFeatureFlags";
    refs.flagButtons = [];
    CANONICAL_FLAG_ORDER.forEach((flag) => {
      const btn = makeNode(d, "button", "cad-flag-chip", CAD_FEATURE_FLAG_LABELS[flag]);
      btn.type = "button";
      btn.dataset.flag = flag;
      btn.setAttribute("aria-pressed", "false");
      btn.addEventListener("click", () => {
        const next = new Set(draft.featureFlags);
        if (next.has(flag)) next.delete(flag);
        else next.add(flag);
        draft.featureFlags = CANONICAL_FLAG_ORDER.filter((f) => next.has(f));
        syncDynamicSections();
      });
      refs.flagButtons.push(btn);
      flagsGrid.appendChild(btn);
    });
    flagsField.appendChild(flagsGrid);
    sec3.appendChild(flagsField);

    // Compact toggle row: Independent Reviewer (scan photos are always available via MCP)
    const toggleRow = makeNode(d, "div", "preflight-toggle-row");

    const reviewPill = makeNode(d, "label", "check-pill preflight-check-pill");
    const chkReview = makeNode(d, "input");
    chkReview.type = "checkbox";
    chkReview.id = "pfRequireReview";
    chkReview.checked = Boolean(draft.requireReview);
    chkReview.addEventListener("change", () => {
      draft.requireReview = Boolean(chkReview.checked);
      syncDynamicSections();
    });
    refs.requireReview = chkReview;
    reviewPill.appendChild(chkReview);
    reviewPill.appendChild(makeNode(d, "span", "", "Independent Reviewer"));

    toggleRow.appendChild(reviewPill);
    sec3.appendChild(toggleRow);
    body.appendChild(sec3);

    // Section 4 — AI Model & Execution
    const sec4 = makeNode(d, "section", "panel-sub preflight-section");
    sec4.appendChild(makeNode(d, "div", "section-kicker", "4. AI Model & Execution"));
    const aiBar = makeNode(d, "div", "preflight-between-row");
    const aiSummaryText = makeNode(d, "span", "preflight-ai-summary", "");
    aiSummaryText.id = "pfAiSummaryText";
    refs.aiSummaryText = aiSummaryText;
    const cfgBtn = makeNode(d, "button", "sm ghost", "Configure…");
    cfgBtn.type = "button";
    cfgBtn.id = "pfBtnConfigure";
    cfgBtn.addEventListener("click", () => {
      close();
      if (typeof onOpenSettings === "function") onOpenSettings();
    });
    refs.btnConfigure = cfgBtn;
    aiBar.appendChild(aiSummaryText);
    aiBar.appendChild(cfgBtn);
    sec4.appendChild(aiBar);

    const aiGrid = makeNode(d, "div", "field-grid-2");
    const provField = makeNode(d, "div", "field");
    const provLbl = makeNode(d, "label", "", "AI Provider");
    provLbl.setAttribute("for", "pfAiProvider");
    const provSelect = makeNode(d, "select", "pf-select");
    provSelect.id = "pfAiProvider";
    const providersList = availableProvidersList(live);
    providersList.forEach((p) => {
      const lblBase = p.name || compactProviderName(p.id);
      const optLabel = needsKeyForProvider(live, p.id) ? `${lblBase} (needs API key)` : lblBase;
      const opt = makeNode(d, "option", "", optLabel);
      opt.value = p.id;
      provSelect.appendChild(opt);
    });
    if (draft.aiProvider && !providersList.some((p) => p.id === draft.aiProvider)) {
      const opt = makeNode(d, "option", "", compactProviderName(draft.aiProvider, live.providerLabel));
      opt.value = draft.aiProvider;
      provSelect.appendChild(opt);
    }
    provSelect.value = draft.aiProvider;
    provSelect.addEventListener("change", () => {
      const nextProv = provSelect.value;
      draft.aiProvider = nextProv;
      const liveNow = readLiveState();
      const meta = availableProvidersList(liveNow).find((p) => p.id === nextProv);
      const nextModel = typeof getDefaultModelForProvider === "function"
        ? String(getDefaultModelForProvider(nextProv) || "")
        : String(meta?.default_model || "");
      draft.model = nextModel;
      if (refs.aiModel) refs.aiModel.value = nextModel;
      syncDynamicSections();
      triggerModelDiscovery(nextProv);
    });
    refs.aiProvider = provSelect;
    provField.appendChild(provLbl);
    provField.appendChild(provSelect);

    const modelField = makeNode(d, "div", "field");
    const modelLbl = makeNode(d, "label", "", "AI Model");
    modelLbl.setAttribute("for", "pfAiModel");
    const modelInput = makeNode(d, "input", "pf-input");
    modelInput.id = "pfAiModel";
    modelInput.type = "text";
    modelInput.placeholder = "Default model or type any ID…";
    modelInput.setAttribute("autocomplete", "off");
    modelInput.value = draft.model;
    modelInput.addEventListener("input", () => {
      draft.model = modelInput.value;
      syncDynamicSections();
    });
    refs.aiModel = modelInput;
    modelField.appendChild(modelLbl);
    modelField.appendChild(modelInput);

    aiGrid.appendChild(provField);
    aiGrid.appendChild(modelField);
    sec4.appendChild(aiGrid);

    const modelChips = makeNode(d, "div", "cad-model-chips");
    modelChips.id = "pfAiModelChips";
    modelChips.setAttribute("aria-label", "Quick model picks");
    refs.aiModelChips = modelChips;
    sec4.appendChild(modelChips);

    const keyHint = makeNode(
      d,
      "div",
      "preflight-hint",
      "API key needed — click Configure… to add it. Your saved global provider won't be overwritten."
    );
    keyHint.id = "pfAiKeyHint";
    keyHint.hidden = true;
    refs.aiKeyHint = keyHint;
    sec4.appendChild(keyHint);

    const warnList = makeNode(d, "div", "preflight-warnings-list");
    warnList.id = "pfWarningsList";
    warnList.hidden = true;
    refs.warningsList = warnList;
    sec4.appendChild(warnList);
    body.appendChild(sec4);

    card.appendChild(body);

    // --- Sticky Footer ---
    const footer = makeNode(d, "div", "preflight-footer");
    const footChecks = makeNode(d, "div", "preflight-footer-checks");

    const saveDefLbl = makeNode(d, "label", "preflight-foot-check");
    const chkSaveDef = makeNode(d, "input");
    chkSaveDef.type = "checkbox";
    chkSaveDef.id = "pfSaveAsDefaults";
    chkSaveDef.checked = Boolean(draft.saveAsDefaults);
    chkSaveDef.addEventListener("change", () => {
      draft.saveAsDefaults = Boolean(chkSaveDef.checked);
    });
    refs.saveAsDefaults = chkSaveDef;
    saveDefLbl.appendChild(chkSaveDef);
    saveDefLbl.appendChild(makeNode(d, "span", "", "Save these as my Studio Defaults"));

    const skipLbl = makeNode(d, "label", "preflight-foot-check preflight-foot-quiet");
    const chkSkip = makeNode(d, "input");
    chkSkip.type = "checkbox";
    chkSkip.id = "pfSkipPreflight";
    chkSkip.checked = Boolean(draft.skipPreflight);
    chkSkip.addEventListener("change", () => {
      draft.skipPreflight = Boolean(chkSkip.checked);
    });
    refs.skipPreflight = chkSkip;
    skipLbl.appendChild(chkSkip);
    skipLbl.appendChild(makeNode(d, "span", "", "Skip this check on future runs when ready"));

    footChecks.appendChild(saveDefLbl);
    footChecks.appendChild(skipLbl);
    footer.appendChild(footChecks);

    const footActions = makeNode(d, "div", "preflight-footer-actions");
    const btnCancel = makeNode(d, "button", "ghost", "Cancel");
    btnCancel.type = "button";
    btnCancel.id = "pfBtnCancel";
    btnCancel.addEventListener("click", () => close());

    const btnSaveOnly = makeNode(
      d,
      "button",
      currentMode === "studio_defaults" ? "primary" : "",
      currentMode === "studio_defaults" ? "Save Studio Defaults" : "Save Only"
    );
    btnSaveOnly.type = "button";
    btnSaveOnly.id = "pfBtnSaveOnly";
    btnSaveOnly.addEventListener("click", () => handleSaveOnly());
    refs.btnSaveOnly = btnSaveOnly;

    const btnCreateProject = makeNode(d, "button", "emerald", "Create Project");
    btnCreateProject.type = "button";
    btnCreateProject.id = "btnPreflightCreateProject";
    btnCreateProject.dataset.testid = "preflight-create-project-btn";
    btnCreateProject.setAttribute("data-testid", "preflight-create-project-btn");
    btnCreateProject.addEventListener("click", () => handleCreateProject());
    refs.btnCreateProject = btnCreateProject;

    const btnLaunch = makeNode(d, "button", "emerald", "● Launch Scan → CAD");
    btnLaunch.type = "button";
    btnLaunch.id = "btnPreflightLaunch";
    btnLaunch.dataset.testid = "preflight-launch-btn";
    btnLaunch.setAttribute("data-testid", "preflight-launch-btn");
    btnLaunch.addEventListener("click", () => handleLaunch());
    refs.btnLaunch = btnLaunch;

    footActions.appendChild(btnCancel);
    footActions.appendChild(btnSaveOnly);
    footActions.appendChild(btnCreateProject);
    footActions.appendChild(btnLaunch);
    footer.appendChild(footActions);
    card.appendChild(footer);

    modalEl.replaceChildren(card);
    syncDynamicSections();
  }

  function open({ mode = "launch", focusField = null, triggerEl = null, initialProjectName = null } = {}) {
    currentMode =
      mode === "studio_defaults" || mode === "edit_brief" || mode === "new_project" ? mode : "launch";
    const live = readLiveState();
    draft = buildDraftFromState(live, currentMode, initialProjectName);
    openState = true;
    render();
    triggerModelDiscovery(draft.aiProvider);
    if (modalEl) modalEl.hidden = false;
    if (typeof openModalFn === "function") {
      openModalFn(modalEl, close);
    }
    if (focusField) {
      focusFieldInModal(focusField);
    } else if (currentMode === "new_project") {
      focusFieldInModal("partName");
    }
    return { mode: currentMode, triggerEl: triggerEl || null };
  }

  function refresh() {
    if (!openState || !draft) return;
    syncDynamicSections();
  }

  function close() {
    if (!openState && modalEl?.hidden) return;
    openState = false;
    if (typeof closeModalFn === "function") {
      closeModalFn(modalEl);
    }
    if (modalEl) modalEl.hidden = true;
  }

  return {
    open,
    refresh,
    close,
    isOpen: () => openState,
    getDraft: () => (draft ? { ...draft, featureFlags: [...draft.featureFlags], checkpoints: { ...draft.checkpoints }, skipAutoPipelines: Boolean(draft.skipAutoPipelines) } : null),
  };
}
