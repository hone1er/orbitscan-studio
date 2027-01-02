// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Project & Pre-Flight Setup for Stage 1 of OrbitScan Studio.
 *
 * This panel is the one visible home of the project's settings. The original controls stay in the page, out of
 * sight, because the scan, mesh and CAD code reads them. The panel works in one of two modes:
 * - Project: shows and changes the open project. Each change goes to the original control and is saved.
 * - New project: the open project already holds work, so nothing here touches it until "Save & Continue".
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

import { normalizeSupportMaterial, supportMaterialSummary } from "./preflight_modal.js";
import {
  DEFAULT_CHECKPOINTS,
  normalizeCheckpoints,
  normalizePipelineOverrides,
  renderCheckpointsFieldset,
  renderPostRunPipelinesSelector,
  resolveCheckpointSummary,
  summarizeEnabledCheckpoints,
} from "./checkpoints.js";

const SAVE_DELAY_MS = 500;
const UNTITLED_NAME = "Untitled Part";

const displayNameForInput = (name) => (!name || name === UNTITLED_NAME ? "" : name);

/** Scan Quality choices: whole-scan recipes with a motorized arm, photos per ring when the arm is moved by hand. */
export const SCAN_RECIPES = Object.freeze([
  { value: "fast", label: "Fast 2-Ring · 36 shots", short: "Fast · 36 shots", hint: "2 rings of 18 photos. A quick look at the part." },
  { value: "high", label: "High-Detail 4-Ring · 72 shots", short: "High-Detail · 72 shots", hint: "4 rings of 18 photos. The best start for CAD." },
  { value: "ultra", label: "Ultra CAD 4-Ring · 96 shots", short: "Ultra CAD · 96 shots", hint: "4 rings of 24 photos. High detail for complex parts." },
  { value: "maximum", label: "Max Detail 5-Ring · 180 shots", short: "Max Detail · 180 shots", hint: "5 rings of 36 photos (180 total). Maximum capture density for complex geometry." },
]);
export const MANUAL_ARM_SHOTS = Object.freeze(["12", "18", "24", "36"].map((n) => ({
  value: n,
  label: `${n} shots/ring · Manual Arm`,
  short: `${n} shots/ring`,
  hint: n === "36"
    ? "36 photos per ring (every 10° · max detail). You move the arm to the next angle between rings."
    : `${n} photos per ring. You move the arm to the next angle between rings.`,
})));

const GOAL_LABELS = { exact_replica: "Exact Replica", functional_replacement: "Functional", fit_dummy: "Fit Dummy" };
const MAT_PRESETS = ["standard", "xl_450", "macro"];
const AP_STEPS = { infill: "chkAutopilotNbv", clean: "chkAutopilotClean", cad: "chkAutopilotCad" };

export const STANDARD_FILAMENT_OPTIONS = Object.freeze(["PETG", "PETG-CF", "ASA", "PLA", "TPU"]);

const COLOR_DOT_EMOJI = Object.freeze({
  white: "⚪",
  black: "⚫",
  gray: "⚪",
  silver: "⚪",
  red: "🔴",
  orange: "🟠",
  yellow: "🟡",
  green: "🟢",
  teal: "🟢",
  blue: "🔵",
  navy: "🔵",
  purple: "🟣",
  pink: "🟣",
  brown: "🟤",
  beige: "🟤",
});

function sanitizeHexColor(rawHex) {
  const s = String(rawHex || "").trim();
  return /^#[0-9a-fA-F]{6}$/.test(s) ? s.toUpperCase() : "";
}

export function filamentColorDotEmoji(colorName) {
  const key = String(colorName || "").trim().toLowerCase();
  if (!key) return "🔘";
  if (COLOR_DOT_EMOJI[key]) return COLOR_DOT_EMOJI[key];
  for (const [word, emoji] of Object.entries(COLOR_DOT_EMOJI)) {
    if (key.includes(word)) return emoji;
  }
  return "🔘";
}

function shortenSlotLabel(rawSlot) {
  const s = String(rawSlot || "").trim();
  if (!s) return "Slot";
  const amsMatch = s.match(/^AMS\s*(\d+)\s*[·•:\-]\s*Slot\s*(\d+)$/i);
  if (amsMatch) return `AMS ${amsMatch[1]}·${amsMatch[2]}`;
  return s;
}

export function formatStage1FilamentOption(tray) {
  if (!tray || typeof tray !== "object") return "Filament";
  const dot = filamentColorDotEmoji(tray.color_name);
  const rawSlot = tray.unit_label && tray.slot_label
    ? `${tray.unit_label} · ${tray.slot_label}`
    : (tray.slot_label || tray.slot_key || "Slot");
  const slot = shortenSlotLabel(rawSlot);
  const rawName = String(tray.filament_name || tray.material || "Filament").trim();
  const shortName = rawName.replace(/^Bambu\s+/i, "").trim() || rawName;
  const colorName = String(tray.color_name || "").trim();
  const colorPart = colorName ? ` (${colorName})` : "";
  const activePart = tray.is_active ? " ★" : "";
  return `${dot} ${slot} · ${shortName}${colorPart}${activePart}`;
}

export function mapTrayMaterialToStudioMaterial(rawMaterial) {
  const s = String(rawMaterial || "").trim().toUpperCase();
  if (!s) return "PETG";
  if (s.includes("PETG-CF") || s.includes("PETG CF")) return "PETG-CF";
  if (s.includes("PETG")) return "PETG";
  if (s.includes("PLA")) return "PLA";
  if (s.includes("ASA")) return "ASA";
  if (s.includes("TPU") || s.includes("TPE")) return "TPU";
  return "PETG";
}

export function resolveStage1FilamentChoice(value, syncedFilaments = []) {
  const raw = String(value || "").trim();
  const list = Array.isArray(syncedFilaments) ? syncedFilaments : [];
  const tray = raw ? list.find((t) => t && t.slot_key === raw) || null : null;
  if (tray) {
    const slot = String(tray.slot_label || tray.slot_key || "").trim();
    const name = String(tray.filament_name || tray.material || "Filament").trim();
    const colorName = String(tray.color_name || "").trim();
    const summaryLabel = `${slot ? `${slot} · ` : ""}${name}${colorName ? ` (${colorName})` : ""}`;
    return {
      material: mapTrayMaterialToStudioMaterial(tray.material || tray.filament_name),
      filamentSlot: String(tray.slot_key || ""),
      tray,
      summaryLabel,
    };
  }
  const mat = STANDARD_FILAMENT_OPTIONS.includes(raw) ? raw : "PETG";
  return {
    material: mat,
    filamentSlot: "",
    tray: null,
    summaryLabel: mat,
  };
}

export function scanQualityOptions(manualArm) {
  return manualArm ? MANUAL_ARM_SHOTS : SCAN_RECIPES;
}

/** True while nothing was captured, imported or built, so the project can still be set up in place. */
export function isProjectEmpty(session) {
  if (!session?.id) return true;
  return !(
    session.frames?.length
    || session.frame_count
    || session.metrology
    || session.has_model
    || session.reference_photos?.length
    || session.cad_rebuild
    || session.cad_cleanup
    || session.dual_pass_stitch
    || ["running", "queued", "completed"].includes(session.reconstruction?.status)
  );
}

/** The one-line summary shown while the setup is collapsed. */
export function summarizeSetup({ name = "", quality = "", dualPass = false, surface = "standard", filament = "", goal = "", notes = "", autopilot = false, aiPrescanSetup = false, needsArm = false, checkpointsSummary = "", skipAutoPipelines = false, pipelineOverridesMode = "auto" } = {}) {
  const effectiveMode = skipAutoPipelines ? "none" : (pipelineOverridesMode || "auto");
  const chips = [
    { key: "name", text: name },
    { key: "quality", text: quality },
    dualPass && { key: "dual", text: "Dual-pass flip" },
    surface === "smooth_plastic" && { key: "surface", text: "Smooth plastic" },
    { key: "filament", text: filament },
    { key: "goal", text: GOAL_LABELS[goal] || "" },
    { key: "autopilot", text: autopilot ? "Autopilot on" : "" },
    aiPrescanSetup && { key: "ai_prescan_setup", text: "AI Scan Setup" },
    checkpointsSummary && { key: "checkpoints", text: checkpointsSummary },
    effectiveMode === "none" && { key: "skip_auto_pipelines", text: "Auto-pipelines off", warn: true },
    effectiveMode === "custom" && { key: "pipeline_overrides", text: "Custom pipelines" },
    needsArm && { key: "arm", text: "AI rig not armed", warn: true },
    { key: "notes", text: String(notes).trim() ? `Notes: ${String(notes).trim().replace(/\s+/g, " ")}` : "" },
  ];
  return chips.filter((c) => c && c.text);
}

export function createSetupPanel({
  doc = typeof document !== "undefined" ? document : null,
  getState = () => ({}),
  callbacks = {},
  onDraftChange = () => {},
} = {}) {
  let draft = null; // { ap: {enabled, infill, clean, cad}, budget } while a new project is being set up
  let lastSessionId = null;
  let openChoice = { id: null, open: null }; // the user's own expand/collapse choice, per project
  let saveTimer = null;
  let creating = false;
  let creatingProject = false;

  const $ = (id) => doc?.getElementById(id) || null;
  const session = () => getState().session || null;
  const focused = (el) => doc?.activeElement === el;

  function setValue(el, value) {
    if (!el || focused(el) || el.value === value) return;
    if (el.tagName === "SELECT" && !Array.from(el.options).some((o) => o.value === value)) return;
    el.value = value;
  }

  function pressGoal(goal) {
    doc.querySelectorAll("#s1GoalGroup button[data-goal]").forEach((b) => {
      const on = b.dataset.goal === goal;
      b.setAttribute("aria-pressed", String(on));
      b.classList.toggle("active", on);
    });
  }
  const pressedGoal = () => doc.querySelector('#s1GoalGroup button[aria-pressed="true"]')?.dataset.goal || "exact_replica";

  /** Change the original control the way a user would, so its own handlers run. */
  function drive(id, value) {
    const el = $(id);
    if (!el || el.value === value) return;
    el.value = value;
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  /** Save a moment after the last change, and only into the project the change was made in. */
  function saveSoon(patch = {}) {
    const id = session()?.id;
    if (!id || draft) return;
    const merged = { ...(saveTimer?.id === id ? saveTimer.patch : {}), ...patch };
    clearTimeout(saveTimer?.handle);
    saveTimer = {
      id,
      patch: merged,
      handle: setTimeout(() => {
        saveTimer = null;
        if (session()?.id === id) callbacks.saveProjectSetup?.(merged);
      }, SAVE_DELAY_MS),
    };
  }

  function dropPendingSave() {
    clearTimeout(saveTimer?.handle);
    saveTimer = null;
  }

  /** Immediately persist discrete toggles while merging any pending debounced edits for this session. */
  function saveNow(patch = {}) {
    const id = session()?.id;
    if (!id || draft) return;
    const merged = { ...(saveTimer?.id === id ? saveTimer.patch : {}), ...patch };
    dropPendingSave();
    callbacks.saveProjectSetup?.(merged);
  }

  // ---------------------------------------------------------------------------------------------
  // Showing the values
  // ---------------------------------------------------------------------------------------------
  function fillQualityOptions() {
    const sel = $("s1ScanQuality");
    if (!sel) return;
    const kind = callbacks.isManualArm?.() ? "manual" : "auto";
    if (sel.dataset.kind === kind) return;
    sel.dataset.kind = kind;
    sel.replaceChildren(...scanQualityOptions(kind === "manual").map((o) => {
      const opt = doc.createElement("option");
      opt.value = o.value;
      opt.textContent = o.label;
      return opt;
    }));
    sel.value = $(kind === "manual" ? "manualArmShotsSelect" : "autoScanRecipe")?.value || "";
    if (!sel.value) sel.value = kind === "manual" ? "18" : "high";
  }

  function currentQuality() {
    const sel = $("s1ScanQuality");
    return scanQualityOptions(sel?.dataset.kind === "manual").find((o) => o.value === sel?.value) || null;
  }

  function getSyncedPrinterFilaments() {
    const pf = getState().printerFilaments;
    return {
      printerName: String(pf?.printerName || "").trim(),
      filaments: Array.isArray(pf?.filaments) ? pf.filaments.filter((t) => t && t.slot_key) : [],
    };
  }

  function fillFilamentOptions() {
    const sel = $("s1FilamentSelect");
    if (!sel) return;
    const { printerName, filaments } = getSyncedPrinterFilaments();
    const sig = `${printerName}|${filaments.map((t) => [
      t.slot_key,
      t.filament_name || t.material || "",
      t.color_hex || "",
      t.color_name || "",
      t.remain_pct ?? "",
      t.is_active ? 1 : 0,
    ].join(":")).join("|")}`;
    if (sel.dataset.filSig === sig) return;
    const prevVal = sel.value;
    sel.dataset.filSig = sig;
    if (filaments.length > 0) {
      const syncedGroup = doc.createElement("optgroup");
      syncedGroup.label = printerName ? `Synced · ${printerName}` : "Synced Printer Filaments";
      for (const tray of filaments) {
        const opt = doc.createElement("option");
        opt.value = String(tray.slot_key);
        opt.textContent = formatStage1FilamentOption(tray);
        syncedGroup.appendChild(opt);
      }
      const stdGroup = doc.createElement("optgroup");
      stdGroup.label = "Standard Materials";
      for (const mat of STANDARD_FILAMENT_OPTIONS) {
        const opt = doc.createElement("option");
        opt.value = mat;
        opt.textContent = mat;
        stdGroup.appendChild(opt);
      }
      sel.replaceChildren(syncedGroup, stdGroup);
    } else {
      sel.replaceChildren(...STANDARD_FILAMENT_OPTIONS.map((mat) => {
        const opt = doc.createElement("option");
        opt.value = mat;
        opt.textContent = mat;
        return opt;
      }));
    }
    if (prevVal && Array.from(sel.options).some((o) => o.value === prevVal)) {
      sel.value = prevVal;
    }
  }

  function renderFilamentColorPreview() {
    const box = $("s1FilamentColorPreview");
    const sel = $("s1FilamentSelect");
    if (!box || !sel) return;
    const { filaments } = getSyncedPrinterFilaments();
    const choice = resolveStage1FilamentChoice(sel.value, filaments);
    if (!choice.tray) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    const tray = choice.tray;
    const safeHex = sanitizeHexColor(tray.color_hex);
    const dot = doc.createElement("span");
    dot.setAttribute("aria-hidden", "true");
    dot.style.cssText = `display:inline-block;width:10px;height:10px;border-radius:50%;border:1px solid rgba(255,255,255,0.45);background-color:${safeHex || "#64748b"};flex-shrink:0;`;

    const parts = [];
    const colorName = String(tray.color_name || "").trim();
    if (colorName) parts.push(colorName);
    if (safeHex) parts.push(safeHex);
    const remain = Number(tray.remain_pct);
    if (tray.remain_pct !== null && tray.remain_pct !== undefined && Number.isFinite(remain) && remain >= 0) {
      parts.push(`${Math.max(0, Math.min(100, Math.round(remain)))}% left`);
    }
    if (tray.is_active) parts.push("Active spool");
    if (!parts.length) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    const textEl = doc.createElement("span");
    textEl.textContent = parts.join(" · ");
    box.replaceChildren(dot, textEl);
    box.hidden = false;
  }

  function readOriginals() {
    const s = session();
    const sid = s?.id || null;
    const switched = sid !== lastSessionId;
    lastSessionId = sid;
    if (switched) {
      setValue($("s1PartName"), displayNameForInput(s?.name));
      setValue($("s1ScaleSelect"), s?.mat_preset || "standard");
    } else {
      setValue($("s1PartName"), isProjectEmpty(s) ? ($("s1PartName")?.value || displayNameForInput(s?.name)) : displayNameForInput(s?.name));
      const scale = $("s1ScaleSelect");
      if (scale && MAT_PRESETS.includes(scale.value)) setValue(scale, s?.mat_preset || "standard");
    }
    setValue($("s1SurfaceSelect"), $("surfaceModeSelect")?.value || "standard");
    fillFilamentOptions();
    const apSlot = String(s?.auto_pipeline?.filament_slot || "").trim();
    const filSel = $("s1FilamentSelect");
    if (apSlot && filSel && Array.from(filSel.options).some((o) => o.value === apSlot)) {
      setValue(filSel, apSlot);
    } else {
      setValue(filSel, $("cadMaterial")?.value || "PETG");
    }
    setValue($("s1SupportMaterial"), normalizeSupportMaterial(saveTimer?.patch?.support_material ?? s?.auto_pipeline?.multi_material?.support));
    setValue($("s1ScanQuality"), $($("s1ScanQuality")?.dataset.kind === "manual" ? "manualArmShotsSelect" : "autoScanRecipe")?.value || "high");
    pressGoal(callbacks.getGoal?.() || "exact_replica");
    if ($("s1DualPass")) $("s1DualPass").checked = Boolean(callbacks.isDualPass?.());
    if ($("s1AiPrescanSetup")) $("s1AiPrescanSetup").checked = Boolean(saveTimer?.patch?.ai_prescan_setup ?? s?.auto_pipeline?.ai_prescan_setup);
    setValue($("s1AgentNotes"), callbacks.getProjectNotes?.() || "");
  }

  function autopilotState() {
    if (draft) return draft.ap;
    const ap = session()?.auto_pipeline || {};
    return { enabled: Boolean(ap.enabled), infill: Boolean(ap.ai_nbv_infill), clean: ap.clean_mesh !== false, cad: Boolean(ap.auto_cad) };
  }

  function checkpointsState() {
    if (draft) return normalizeCheckpoints(draft.checkpoints);
    return normalizeCheckpoints(saveTimer?.patch?.checkpoints ?? session()?.auto_pipeline?.checkpoints);
  }

  function pipelineOverridesState() {
    if (draft) {
      return normalizePipelineOverrides(draft.pipelineOverrides, draft.skipAutoPipelines);
    }
    const rawOv = saveTimer?.patch?.pipeline_overrides ?? session()?.auto_pipeline?.pipeline_overrides;
    const rawSkip = saveTimer?.patch?.skip_auto_pipelines ?? session()?.auto_pipeline?.skip_auto_pipelines;
    return normalizePipelineOverrides(rawOv, rawSkip);
  }

  function skipAutoPipelinesState() {
    return pipelineOverridesState().mode === "none";
  }

  function isOpen() {
    if (draft || creatingProject) return true;
    const s = session();
    if (openChoice.id === s?.id && openChoice.open !== null) return openChoice.open;
    return isProjectEmpty(s);
  }

  function sync() {
    if (!doc || !$("stage1Panel")) return;
    fillQualityOptions();
    fillFilamentOptions();
    if (!draft) readOriginals();
    renderFilamentColorPreview();
    const state = getState();
    const s = session();
    const ap = autopilotState();
    const chkValues = checkpointsState();
    const pipeOv = pipelineOverridesState();
    const skipAuto = pipeOv.mode === "none";
    const empty = isProjectEmpty(s);
    const open = isOpen();

    $("s1SetupTitle").textContent = draft ? "New Project" : "Project & Pre-Flight Setup";
    $("btnS1ToggleSetup").setAttribute("aria-expanded", String(open));
    $("btnS1ToggleSetup").disabled = Boolean(draft);
    $("s1SetupBody").hidden = !open;
    $("btnS1CancelNew").hidden = !draft;
    const create = $("btnS1CreateAndScan");
    const pendingSession = !draft && (creatingProject || !s?.id);
    create.hidden = !(draft || empty || creatingProject);
    create.disabled = creating || pendingSession;
    for (const id of ["s1PartName", "s1ScaleSelect", "s1SurfaceSelect", "s1FilamentSelect", "s1SupportMaterial", "s1ScanQuality", "s1DualPass", "s1AiPrescanSetup", "s1AgentNotes"]) {
      const field = $(id);
      if (field) field.disabled = pendingSession;
    }
    $("s1PartName").placeholder = !draft && empty ? (s?.name || UNTITLED_NAME) : "e.g. Clamp Bracket v2";

    const advSummary = $("s1AdvCaptureSummary");
    if (advSummary) {
      const scaleText = $("s1ScaleSelect")?.selectedOptions?.[0]?.textContent?.replace(/\s*\([^)]*\)/g, "")?.trim() || "ArUco Standard";
      const surfText = $("s1SurfaceSelect")?.value === "smooth_plastic" ? "Smooth Plastic" : "Standard";
      const dualText = $("s1DualPass")?.checked ? "Dual-Pass" : "Single-Pass";
      advSummary.textContent = `${scaleText} · ${surfText} · ${dualText}`;
    }

    const chkGrid = $("s1CheckpointsGrid");
    if (chkGrid) {
      renderCheckpointsFieldset(doc, chkGrid, {
        idPrefix: "s1Chk",
        layout: "pills",
        values: chkValues,
        disabled: pendingSession,
        statusByGate: draft ? null : resolveCheckpointSummary(s),
        showSkipAutoPipelines: false,
        onChange: (next) => {
          if (draft) {
            draft.checkpoints = next;
          } else {
            saveNow({ checkpoints: next });
          }
          sync();
        },
      });
    }

    const postRunHost = $("s1PostRunPipelinesHost");
    if (postRunHost) {
      renderPostRunPipelinesSelector(doc, postRunHost, {
        pipelines: Array.isArray(state.pipelines) ? state.pipelines : [],
        autoPrintArmed: Boolean(state.autoPrintArmed),
        pipelineOverrides: pipeOv,
        skipAutoPipelines: skipAuto,
        disabled: pendingSession,
        onChange: ({ skip_auto_pipelines, pipeline_overrides }) => {
          if (draft) {
            draft.skipAutoPipelines = Boolean(skip_auto_pipelines);
            draft.pipelineOverrides = normalizePipelineOverrides(pipeline_overrides, skip_auto_pipelines);
          } else {
            saveNow({
              skip_auto_pipelines: Boolean(skip_auto_pipelines),
              pipeline_overrides: normalizePipelineOverrides(pipeline_overrides, skip_auto_pipelines),
            });
          }
          sync();
        },
        onOpenExtensions: () => callbacks.openExtensionsPipelines?.(),
      });
    }

    const armed = Boolean(state.activeVision?.session_armed || s?.active_vision_armed);
    const filChoice = resolveStage1FilamentChoice($("s1FilamentSelect")?.value, getSyncedPrinterFilaments().filaments);
    const chips = open ? [] : summarizeSetup({
      name: s?.name,
      quality: currentQuality()?.short,
      dualPass: $("s1DualPass")?.checked,
      surface: $("s1SurfaceSelect")?.value,
      filament: [filChoice.summaryLabel, supportMaterialSummary($("s1SupportMaterial")?.value)].filter(Boolean).join(" · "),
      goal: pressedGoal(),
      notes: $("s1AgentNotes")?.value,
      autopilot: ap.enabled,
      aiPrescanSetup: Boolean($("s1AiPrescanSetup")?.checked),
      checkpointsSummary: summarizeEnabledCheckpoints(chkValues),
      skipAutoPipelines: skipAuto,
      pipelineOverridesMode: pipeOv.mode,
      needsArm: ap.enabled && (ap.infill || ap.cad) && !armed,
    });
    $("s1SetupChips").replaceChildren(...chips.map((c) => {
      const el = doc.createElement("span");
      el.className = `s1-setup-chip${c.warn ? " is-warn" : ""}`;
      el.dataset.chip = c.key;
      el.textContent = c.text;
      el.title = c.text;
      return el;
    }));

    const quality = currentQuality();
    if ($("s1ScanQualityHint")) $("s1ScanQualityHint").textContent = quality?.hint || "";

    $("s1AutopilotToggle")?.setAttribute("aria-checked", String(ap.enabled));
    $("s1AutopilotCard")?.classList.toggle("autopilot-on", ap.enabled);
    const steps = { scan: true, infill: ap.infill, clean: ap.clean, cad: ap.cad };
    doc.querySelectorAll("#s1AutopilotFlow button[data-ap-step]").forEach((btn) => {
      const on = Boolean(steps[btn.dataset.apStep]);
      btn.setAttribute("aria-pressed", String(on));
      btn.classList.toggle("on", ap.enabled && on);
      btn.classList.toggle("skip", !on);
    });

    const arm = $("btnS1ArmAiRig");
    if (arm) {
      arm.disabled = Boolean(draft);
      arm.title = draft ? "Create the project first, then arm its AI rig control" : "";
    }
    if ($("btnS1EditBrief")) $("btnS1EditBrief").hidden = Boolean(draft);
    if ($("s1ReadinessHost")) $("s1ReadinessHost").hidden = Boolean(draft);
    const syncFilBtn = $("btnS1SyncFilaments");
    if (syncFilBtn) syncFilBtn.hidden = !Boolean(state.printerFilaments?.canSync);
    syncPrinter();
  }

  function syncPrinter() {
    const src = $("printerSelect");
    const mirror = $("s1PrinterSelect");
    if (!src || !mirror) return;
    const sig = Array.from(src.options).map((o) => `${o.value}:${o.textContent}`).join("|");
    if (mirror.dataset.sig !== sig) {
      mirror.dataset.sig = sig;
      mirror.replaceChildren(...Array.from(src.options).map((o) => {
        const opt = doc.createElement("option");
        opt.value = o.value;
        opt.textContent = o.textContent;
        return opt;
      }));
    }
    mirror.value = src.value;
    const link = $("btnS1Printer");
    const name = src.selectedOptions?.[0]?.textContent?.trim();
    if (link) link.textContent = `🖨 ${name || "Printer…"}`;
  }

  // ---------------------------------------------------------------------------------------------
  // New project
  // ---------------------------------------------------------------------------------------------
  function startNew() {
    const s = session();
    openChoice = { id: s?.id, open: true };
    if (isProjectEmpty(s)) {
      sync(); // creating reuses the empty project, so it is set up in place
    } else {
      const defs = getState().studioDefaults || {};
      flushPendingSave();
      draft = {
        budget: 12,
        ap: {
          enabled: Boolean(defs.default_autopilot_enabled),
          infill: Boolean(defs.default_autopilot_nbv_infill),
          clean: true,
          cad: defs.default_autopilot_auto_cad !== false,
        },
        checkpoints: normalizeCheckpoints(defs.default_checkpoints || DEFAULT_CHECKPOINTS),
        skipAutoPipelines: false,
        pipelineOverrides: normalizePipelineOverrides(null, false),
      };
      $("s1PartName").value = "";
      $("s1AgentNotes").value = "";
      $("s1ScaleSelect").value = MAT_PRESETS.includes(defs.default_mat_preset) ? defs.default_mat_preset : "standard";
      $("s1SurfaceSelect").value = defs.default_surface_mode === "smooth_plastic" ? "smooth_plastic" : "standard";
      if (defs.default_material) $("s1FilamentSelect").value = defs.default_material;
      $("s1SupportMaterial").value = normalizeSupportMaterial(defs.default_support_material);
      if ($("s1ScanQuality").dataset.kind !== "manual") $("s1ScanQuality").value = "high";
      $("s1DualPass").checked = false;
      if ($("s1AiPrescanSetup")) $("s1AiPrescanSetup").checked = Boolean(defs.default_ai_prescan_setup);
      pressGoal(defs.default_cad_goal || "exact_replica");
      onDraftChange(true);
      sync();
    }
    setTimeout(() => $("s1PartName")?.focus?.(), 20);
  }

  /** A change to the open project that is still waiting to be saved is saved now, before the panel moves on. */
  function flushPendingSave() {
    const waiting = saveTimer;
    dropPendingSave();
    if (waiting && session()?.id === waiting.id) callbacks.saveProjectSetup?.(waiting.patch);
  }

  function endDraft() {
    if (!draft) return;
    draft = null;
    doc.activeElement?.blur?.();
    onDraftChange(false);
    sync();
  }

  async function create() {
    if (creating) return false;
    creating = true;
    dropPendingSave();
    const ap = { ...autopilotState() };
    const budget = draft?.budget ?? null;
    const name = $("s1PartName").value.trim() || UNTITLED_NAME;
    const scale = $("s1ScaleSelect").value;
    const dualPass = $("s1DualPass").checked;
    const manual = $("s1ScanQuality").dataset.kind === "manual";
    const filChoice = resolveStage1FilamentChoice($("s1FilamentSelect").value, getSyncedPrinterFilaments().filaments);
    const values = {
      name,
      matPreset: MAT_PRESETS.includes(scale) ? scale : "standard",
      surfaceMode: $("s1SurfaceSelect").value || "standard",
      filament: filChoice.material,
      filamentSlot: filChoice.filamentSlot,
      supportMaterial: normalizeSupportMaterial($("s1SupportMaterial").value),
      checkpoints: checkpointsState(),
      skipAutoPipelines: skipAutoPipelinesState(),
      pipelineOverrides: pipelineOverridesState(),
      goal: pressedGoal(),
      notes: $("s1AgentNotes").value.trim(),
      scanRecipe: manual ? $("autoScanRecipe")?.value || "high" : $("s1ScanQuality").value || "high",
      manualShots: manual ? $("s1ScanQuality").value : null,
      dualPass,
      aiPrescanSetup: Boolean($("s1AiPrescanSetup")?.checked),
      autopilot: ap,
      budget,
      fresh: Boolean(draft),
    };
    sync();
    try {
      const ok = await callbacks.createProject?.(values);
      if (ok === false) return false;
      draft = null;
      onDraftChange(false);
      $("s1PartName").value = values.fresh ? "" : displayNameForInput(session()?.name || values.name);
      openChoice = { id: session()?.id, open: false }; // the setup is done, the capture controls are next
      return true;
    } finally {
      creating = false;
      sync();
    }
  }

  /** Photos and meshes go into the new project, so create it first and then ask for the file. */
  async function importInto(buttonId) {
    if (draft && !(await create())) return;
    $(buttonId)?.click();
  }

  // ---------------------------------------------------------------------------------------------
  // Wiring
  // ---------------------------------------------------------------------------------------------
  function mount() {
    const move = (id, hostId, before = false) => {
      const el = $(id);
      const host = $(hostId);
      if (el && host) host.insertBefore(el, before ? host.firstChild : null);
    };
    move("autopilotReadinessWarn", "s1ReadinessHost");
    move("btnAvResetShots", "s1BudgetResetHost");
    move("autopilotNbvViews", "s1InfillViewsRow");
    for (const id of ["autoReconRow", "continuousSweepRow", "autopilotQuietRow"]) move(id, "s1MoreOptionsBody");
    const recovery = $("stoppedScanRecoveryCard");
    const panel = $("stage1Panel");
    if (recovery && panel) panel.parentElement.insertBefore(recovery, panel);
  }

  function bind() {
    const on = (id, type, fn) => $(id)?.addEventListener(type, fn);

    on("btnS1ToggleSetup", "click", () => {
      openChoice = { id: session()?.id, open: !isOpen() };
      sync();
    });
    on("btnS1CancelNew", "click", endDraft);
    on("btnS1CreateAndScan", "click", async () => {
      if (await create()) callbacks.onCreated?.();
    });
    on("btnS1Import48", "click", () => importInto("btnImportA"));
    on("btnS1ImportMesh", "click", () => importInto("btnImportMeshScan"));
    on("btnS1EditBrief", "click", () => $("btnAutopilotEditBrief")?.click());
    on("btnS1Printer", "click", () => callbacks.openPrinters?.());
    on("btnS1CalibrateRig", "click", () => $("btnOpenRigCalWizard")?.click());
    on("btnS1ArmAiRig", "click", (e) => callbacks.toggleArmAiRig?.(e.currentTarget));
    on("btnS1SyncFilaments", "click", (e) => callbacks.syncPrinterFilaments?.(e.currentTarget));
    on("btnS1JumpPolyBudget", "click", () => {
      callbacks.expandCard?.("s1-build");
      const buildCard = $("buildCard");
      if (buildCard) {
        if ("open" in buildCard) buildCard.open = true;
        if (buildCard.classList?.contains?.("is-collapsed")) {
          const toggleBtn = buildCard.querySelector?.('[data-testid="card-collapse-toggle-s1-build"], .studio-card-toggle');
          if (toggleBtn && typeof toggleBtn.click === "function") {
            toggleBtn.click();
          } else {
            buildCard.classList.remove("is-collapsed");
            const body = $("cardBody-s1-build");
            if (body) body.hidden = false;
          }
        }
      }
      const target = $("reconPolyBudgetRow") || $("reconPolyBudget") || $("reconDetail");
      target?.scrollIntoView?.({ behavior: "smooth", block: "center" });
      $("reconPolyBudget")?.focus?.();
    });

    const handleNameEdit = (e) => {
      if (draft || !session()?.id) return;
      const nextName = e.target.value.trim() || UNTITLED_NAME;
      if (nextName !== session()?.name) saveSoon({ name: nextName });
    };
    on("s1PartName", "input", handleNameEdit);
    on("s1PartName", "change", handleNameEdit);
    on("s1ScaleSelect", "change", (e) => {
      if (e.target.value === "rig_cal" && !draft) $("btnOpenRigCalWizard")?.click();
      if (MAT_PRESETS.includes(e.target.value)) saveSoon({ mat_preset: e.target.value });
    });
    on("s1SurfaceSelect", "change", (e) => { if (!draft) { drive("surfaceModeSelect", e.target.value); saveSoon(); } });
    on("s1FilamentSelect", "change", (e) => {
      const choice = resolveStage1FilamentChoice(e.target.value, getSyncedPrinterFilaments().filaments);
      if (!draft) {
        drive("cadMaterial", choice.material);
        saveSoon({ material: choice.material, filament_slot: choice.filamentSlot });
      }
      renderFilamentColorPreview();
      sync();
    });
    on("s1SupportMaterial", "change", (e) => {
      if (!draft) saveSoon({ support_material: normalizeSupportMaterial(e.target.value) });
      sync();
    });
    on("s1PrinterSelect", "change", (e) => drive("printerSelect", e.target.value));
    on("s1ScanQuality", "change", (e) => {
      if (!draft) {
        drive(e.target.dataset.kind === "manual" ? "manualArmShotsSelect" : "autoScanRecipe", e.target.value);
        saveSoon();
      } else if (e.target.value !== "high") {
        $("s1DualPass").checked = false; // dual-pass uses the 4-ring recipe
      }
      sync();
    });
    on("s1DualPass", "change", (e) => {
      if (draft) {
        if (e.target.checked && $("s1ScanQuality").dataset.kind !== "manual") $("s1ScanQuality").value = "high";
      } else {
        callbacks.setDualPass?.(e.target.checked);
        saveSoon();
      }
      sync();
    });
    on("s1AiPrescanSetup", "change", (e) => {
      if (!draft) saveNow({ ai_prescan_setup: Boolean(e.target.checked) });
      sync();
    });
    on("s1AgentNotes", "input", (e) => {
      if (draft) return;
      callbacks.setProjectNotes?.(e.target.value);
      saveSoon();
    });
    doc.querySelectorAll("#s1GoalGroup button[data-goal]").forEach((btn) => btn.addEventListener("click", () => {
      pressGoal(btn.dataset.goal);
      if (draft) return;
      doc.querySelector(`#cadGoalGroup button[data-goal="${btn.dataset.goal}"]`)?.click();
      saveSoon();
    }));

    on("s1AutopilotToggle", "click", () => {
      if (draft) { draft.ap.enabled = !draft.ap.enabled; sync(); return; }
      const chk = $("chkAutopilotEnabled");
      if (chk) { chk.checked = !chk.checked; chk.dispatchEvent(new Event("change")); }
    });
    doc.querySelectorAll("#s1AutopilotFlow button[data-ap-step]").forEach((btn) => btn.addEventListener("click", () => {
      const step = btn.dataset.apStep;
      if (!AP_STEPS[step]) return; // the scan itself is always on
      if (draft) { draft.ap[step] = !draft.ap[step]; sync(); return; }
      const chk = $(AP_STEPS[step]);
      if (chk) { chk.checked = !chk.checked; chk.dispatchEvent(new Event("change")); }
    }));

    // The originals can also change on their own: a rig button, the brief dialog or another window
    for (const id of ["autoScanRecipe", "manualArmShotsSelect", "surfaceModeSelect", "cadMaterial"]) on(id, "change", sync);
    on("cadNotes", "input", () => {
      sync();
      if (callbacks.notesAreProjectNotes?.() !== false) saveSoon();
    });
  }

  function focusNotes() {
    openChoice = { id: session()?.id, open: true };
    sync();
    const el = $("s1AgentNotes");
    el?.scrollIntoView?.({ behavior: "smooth", block: "center" });
    el?.focus?.();
  }

  function focusFilament() {
    openChoice = { id: session()?.id || null, open: true };
    sync();
    const el = $("s1FilamentSelect");
    el?.scrollIntoView?.({ behavior: "smooth", block: "center" });
    el?.focus?.();
  }

  function openForCurrentProject() {
    endDraft();
    openChoice = { id: session()?.id || null, open: true };
    sync();
    setTimeout(() => {
      const active = doc?.activeElement;
      if (!active || !$("s1SetupBody")?.contains(active)) {
        $("s1PartName")?.focus?.({ preventScroll: true });
      }
    }, 20);
  }

  function setCreatingProject(on) {
    creatingProject = Boolean(on);
    sync();
  }

  return {
    mount,
    bind,
    sync,
    startNew,
    openForCurrentProject,
    setCreatingProject,
    endDraft,
    focusNotes,
    focusFilament,
    isDrafting: () => Boolean(draft),
    getDraftBudget: () => (draft ? draft.budget : null),
    setDraftBudget: (n) => { if (draft) draft.budget = n; },
  };
}
