// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Unified 4-Stage Agentic Studio Shell for OrbitScan Studio.
 *
 * Orchestrates:
 * - Top bar: Projects, + New Project, pinned Stop Rig, iPhone and Rig status chips, Rig & Defaults, Agent Chat
 * - Stage strip: 1. Scan & Mesh · 2. AI → CAD · 3. Review & Print · 4. Extensions, in step with the 3 canonical tabs
 * - Persistent 3D stage: layers, 3D pins, caliper, mesh edit, sections, Scan ↔ CAD blend (layout: stage_view.js)
 * - Stage 1: project setup, the one home of every project setting (setup_panel.js), and the stopped-scan card
 * - Stage 2: 12+ AI providers, live models, 6 CAD adapters, run brief and the agent's visual work
 * - Stage 3: 3-card Review & Print dock (deviation and pins, print and export, reviewer and model switch)
 * - Stage 4: Extensions & Pipelines quick-chip bar
 * - Projects library and the 6-tab Rig & Defaults drawer, which hosts the live iPhone, rig and printer panels
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

import { initCollapsibleCards } from "./collapsible_cards.js";
import { focusableIn } from "./dom.js";
import { createSetupPanel } from "./setup_panel.js";
import { createStageView } from "./stage_view.js";

const clampInt = (v, lo, hi) => {
  const n = Math.round(Number(v));
  if (!Number.isFinite(n)) return lo;
  return n < lo ? lo : n > hi ? hi : n;
};

/**
 * Pure helper computing Stopped-Scan Recovery Card state from auto_scan + reconstruction + session.
 */
export function computeStoppedScanRecoveryState({ session = null, autoScan = null, reconStatus = "" } = {}) {
  const frames = Array.isArray(session?.frames) ? session.frames : [];
  const savedPhotos = Math.max(
    frames.length,
    Number(autoScan?.captured_photos || 0),
    Number(session?.frame_count || 0)
  );
  const autoStatus = String(autoScan?.status || "").toLowerCase();
  const buildStatus = String(reconStatus || session?.reconstruction?.status || "").toLowerCase();

  if (autoStatus === "stopped") {
    const canResume = autoScan?.can_resume !== false;
    return {
      visible: true,
      kind: "auto_scan_stopped",
      badgeText: "Scan Stopped",
      headline: `Scan stopped — ${savedPhotos} photo${savedPhotos === 1 ? "" : "s"} saved`,
      detail: canResume
        ? "Your captured photos are safe on disk. Continue from the stopped angle or discard this scan to start clean."
        : "Your captured photos are safe on disk. You can resume scanning or discard the current frames.",
      savedPhotos,
      canResume,
      continueLabel: "▶ Continue Scan",
    };
  }
  if (buildStatus === "cancelled") {
    return {
      visible: true,
      kind: "recon_cancelled",
      badgeText: "Build Cancelled",
      headline: `3D build cancelled — ${savedPhotos} photo${savedPhotos === 1 ? "" : "s"} saved`,
      detail: "Your captured photos are intact. Resume building the 3D mesh or discard this scan to shoot fresh.",
      savedPhotos,
      canResume: false,
      continueLabel: "▶ Continue Scan",
    };
  }
  return {
    visible: false,
    kind: "none",
    badgeText: "",
    headline: "",
    detail: "",
    savedPhotos,
    canResume: false,
    continueLabel: "▶ Continue Scan",
  };
}

/**
 * Filter & sort projects for the Option D2 Projects slide-over drawer.
 */
export function filterProjectsList(projects = [], { query = "", filter = "all" } = {}) {
  const q = String(query || "").trim().toLowerCase();
  const f = String(filter || "all").toLowerCase();
  return (Array.isArray(projects) ? projects : []).filter((p) => {
    if (!p) return false;
    if (q && !String(p.name || "").toLowerCase().includes(q)) return false;
    if (f === "cad") return Boolean(p.has_cad_rebuild);
    if (f === "mesh") return Boolean(p.has_model) && !p.has_cad_rebuild;
    if (f === "drafts") return !p.has_model && !p.has_cad_rebuild;
    return true;
  });
}

/** The canonical tab a stage lives in: Stages 2 and 3 share the CAD tab. */
export function stageToCanonicalTab(stage) {
  const n = clampInt(stage, 1, 4);
  if (n === 1) return "scan";
  if (n <= 3) return "cad-agent";
  return "extensions";
}

const CAD_VIEW_RENDERS = [
  ["scan_only_views.png", "Before · Raw scan"],
  ["rebuilt_cad_mm_views.png", "After · Rebuilt CAD"],
  ["cad_vs_scan_views.png", "Scan vs CAD"],
  ["comparison_views.png", "Comparison views"],
];

/** The renders worth showing as thumbnails, in before → after order. */
export function pickAgentRenders(job) {
  const arts = Array.isArray(job?.artifacts) ? job.artifacts : [];
  const found = CAD_VIEW_RENDERS
    .map(([name, label]) => ({ name, label, url: arts.find((a) => String(a?.name || "").toLowerCase() === name)?.url }))
    .filter((v) => v.url);
  if (!found.length && job?.analysis?.comparison_png_url) {
    found.push({ name: "comparison_views.png", label: "Raw scan views", url: job.analysis.comparison_png_url });
  }
  return found.slice(0, 3);
}

/** Badge for what the CAD agent is doing right now. */
export function describeAgentPhase(job) {
  const st = String(job?.status || "").toLowerCase();
  if (!job) return { text: "Ready", cls: "b-muted", live: false };
  if (st === "running") {
    const stage = String(job.stage || "").toLowerCase();
    const phases = { inspect: "Reading the scan", rebuild: "Building CAD", audit: "Checking the fit", review: "Independent review", export: "Exporting" };
    return { text: phases[stage] || "Working", cls: "b-v", live: true };
  }
  if (st === "queued") return { text: "Queued", cls: "b-a", live: true };
  if (st === "waiting_input") return { text: "Needs your answer", cls: "b-warn", live: false };
  if (st === "handoff_ready" || st === "waiting_for_agent" || job.waiting_for_agent) return { text: "Waiting for agent", cls: "b-warn", live: false };
  if (st === "paused") return { text: "Paused", cls: "b-warn", live: false };
  if (st === "failed") return { text: "Needs attention", cls: "b-fail", live: false };
  if (st === "cancelled") return { text: "Cancelled", cls: "b-muted", live: false };
  if (st === "completed") return job.promoted === false
    ? { text: "Draft held by QA", cls: "b-warn", live: false }
    : { text: "CAD ready", cls: "b-pass", live: false };
  return { text: st || "Ready", cls: "b-muted", live: false };
}

/**
 * Clamp and normalize a flexible AI shot budget value (0..maxCap, default 100 matching backend MAX_SHOTS_USER_CAP).
 */
export function clampShotBudget(value, maxCap = 100) {
  const cap = Math.max(1, clampInt(maxCap, 1, 100));
  return clampInt(value, 0, cap);
}

/**
 * Create and mount the unified 4-Stage Agentic Studio Shell.
 */
export function createStudioShell({
  doc = typeof document !== "undefined" ? document : null,
  win = typeof window !== "undefined" ? window : null,
  pinManager = null,
  agentChat = null,
  scanViewport = null,
  cadViewport = null,
  callbacks = {},
} = {}) {
  let activeStage = 1;
  let stage4Mode = "extension"; // "extension" | "pipelines"
  let activeLayer = "raw"; // "raw" | "heatmap" | "cad"
  let projectsDrawerOpen = false;
  let rigDrawerOpen = false;
  let projectsDrawerOpener = null;
  let rigDrawerOpener = null;
  let rigDrawerTab = "defaults";
  let rigDrawerSig = "";
  let selectedFace = null; // the face the camera was last turned to in Stage 3
  let ghostPct = 0; // how much of the raw scan is laid over the rebuilt CAD
  let projectsFilter = "all";
  let projectsSearch = "";
  let inlineRenameId = null;
  let discardConfirming = false;
  let pendingProjectName = null;
  let creatingNewProject = false;
  let lastState = {
    session: null,
    projects: [],
    rig: null,
    autoScan: null,
    reconStatus: "",
    activeVision: null,
    cadAgentStatus: null,
    cadJob: null,
    extensions: [],
    selectedExtId: null,
    pipelines: [],
    autoPrintArmed: false,
    pipelineRun: null,
    devices: [],
    printers: [],
    activePrinterId: "",
    studioDefaults: {},
    rigCalBadge: { state: "uncalibrated", cls: "b-warn", text: "Calibrate Rig (30s)" },
    wsConnected: true,
    hardwareLease: null,
    meshEditOpen: false,
  };

  const $ = (id) => doc?.getElementById(id) || null;

  const stageView = createStageView({
    doc,
    win,
    scanViewport,
    cadViewport,
    pinManager,
    setLiveViewEnabled: (on) => callbacks.setLiveViewEnabled?.(on),
    onChange: () => syncPhonePipControls(),
  });

  const setup = createSetupPanel({
    doc,
    getState: () => lastState,
    callbacks: {
      ...callbacks,
      createProject: async (values) => {
        const ok = await callbacks.createProjectFromStage1?.(values);
        if (ok !== false && values.budget !== null) await callbacks.updateShotBudget?.(values.budget, null);
        return ok;
      },
      onCreated: () => {
        setStage(1);
        const heroBtn = $("btnHeroMotorizedScan");
        const rigReady = Boolean(heroBtn && heroBtn.style.display !== "none");
        callbacks.showToast?.(
          "Setup saved",
          rigReady ? "Click Start Motorized 360° Scan [R] when ready." : "Ready to capture photos or import a mesh.",
          "ok",
          4000,
        );
        $("viewScan")?.scrollIntoView?.({ behavior: "smooth", block: "start" });
      },
      openPrinters: () => setRigDrawerOpen(true, "printers"),
      expandCard: (key) => collapsibleCards?.setCollapsed?.(key, false),
      openExtensionsPipelines: () => {
        setStage(4);
        setStage4Mode("pipelines");
      },
    },
    onDraftChange: () => { syncDraftUi(); syncBudgetControls(); },
  });

  // -------------------------------------------------------------------------
  // Persistent Live 3D Stage Mounting (zero flicker, preserves static DOM!)
  // -------------------------------------------------------------------------
  let viewportsMounted = false;

  function mountPersistentStageViewports() {
    if (viewportsMounted || !doc) return;
    const slot = $("studioStageViewportSlot");
    const scanVpEl = $("viewer3d");
    const cadVpEl = $("cadViewer3d");
    const hmControls = $("cadHeatmapControls");
    const hmHost = $("studioStageHeatmapHost");
    if (!slot || !scanVpEl || !cadVpEl) return;

    slot.appendChild(scanVpEl);
    slot.appendChild(cadVpEl);
    if (hmControls && hmHost) {
      hmHost.appendChild(hmControls);
    }
    viewportsMounted = true;
    stageView.mount();
    setup.mount();
    mountDrawerPanels();
    // Per-face insight actions and the file list belong to Review & Print
    const refine = $("btnRefineMissedAreas");
    if (refine) $("btnS4FixPins")?.before(refine);
    const files = $("cadArtifactLinks");
    if (files) $("s4AllFilesHost")?.appendChild(files);

    // Bind 3D Pin click drop on both viewports
    const bindPinClick = (el) => {
      let downPt = null;
      el.addEventListener("pointerdown", (ev) => {
        downPt = { x: ev.clientX, y: ev.clientY };
      });
      el.addEventListener("pointerup", (ev) => {
        if (!downPt || !pinManager?.isPinMode()) {
          downPt = null;
          return;
        }
        const moved = Math.hypot(ev.clientX - downPt.x, ev.clientY - downPt.y);
        downPt = null;
        if (moved > 6) return;
        // Ignore clicks on buttons/popovers inside viewport
        if (ev.target?.closest?.("button, input, textarea, select, .caliper-scale-popover, .studio-pin-popover")) {
          return;
        }
        ev.stopPropagation();
        pinManager.handleStageClick(ev);
      });
    };
    bindPinClick(scanVpEl);
    bindPinClick(cadVpEl);

    // Subscribe to Three.js render frames so pins stay glued to 3D surface on orbit
    scanViewport?.addFrameListener?.(() => {
      if (activeLayer === "raw") pinManager?.updateProjectedPositions();
    });
    cadViewport?.addFrameListener?.(() => {
      if (activeLayer !== "raw") pinManager?.updateProjectedPositions();
    });

    applyStageLayerVisibility();
  }

  function getActiveViewportInstance() {
    return activeLayer === "raw" ? scanViewport : cadViewport;
  }

  function applyStageLayerVisibility() {
    const scanVpEl = $("viewer3d");
    const cadVpEl = $("cadViewer3d");
    const showRaw = activeLayer === "raw";
    if (scanVpEl) scanVpEl.classList.toggle("stage-vp-active", showRaw);
    if (cadVpEl) cadVpEl.classList.toggle("stage-vp-active", !showRaw);

    // Update layer pills
    doc?.querySelectorAll("#stageLayerGroup button[data-stage-layer]").forEach((btn) => {
      const pressed = btn.dataset.stageLayer === activeLayer;
      btn.setAttribute("aria-pressed", String(pressed));
      btn.classList.toggle("active", pressed);
    });

    // Sync heatmap & CAD/Scan model toggle
    const hmControls = $("cadHeatmapControls");
    const hmHost = $("studioStageHeatmapHost");
    if (activeLayer === "heatmap") {
      if (cadViewport && !cadViewport.isHeatmapActive?.()) {
        const hmBtn = $("btnCadHeatmapToggle");
        if (hmBtn && !hmBtn.disabled) hmBtn.click();
      }
      if (hmControls && !$("btnCadHeatmapToggle")?.disabled) {
        hmControls.hidden = false;
      }
    } else if (activeLayer === "cad") {
      if (cadViewport?.isHeatmapActive?.()) {
        const hmBtn = $("btnCadHeatmapToggle");
        if (hmBtn && !hmBtn.disabled) hmBtn.click();
      }
      if (hmControls) hmControls.hidden = true;
      const btnCad = $("btnViewCadModel");
      if (btnCad && !btnCad.classList.contains("active")) btnCad.click();
    } else {
      if (hmControls) hmControls.hidden = true;
    }
    if (hmHost) hmHost.hidden = !hmControls || hmControls.hidden;

    syncGhostControl();
    syncStageCaliperButton();
    syncMeshEditButton();
    syncRigButton();
    syncAimRigButton();
    if (typeof win?.requestAnimationFrame === "function") {
      win.requestAnimationFrame(() => {
        scanViewport?.resize?.();
        cadViewport?.resize?.();
        pinManager?.updateProjectedPositions();
      });
    }
  }

  function hasRebuiltCad() {
    return Boolean(lastState.cadJob?.rebuilt_stl_url || lastState.session?.cad_rebuild?.stl_url);
  }

  function syncStageCaliperButton() {
    const btn = $("btnStageCaliper");
    if (!btn) return;
    const active = Boolean(getActiveViewportInstance()?.isMeasuring?.());
    btn.setAttribute("aria-pressed", String(active));
    btn.classList.toggle("active", active);
  }

  function syncMeshEditButton() {
    const btn = $("btnStageMeshEdit");
    if (!btn) return;
    const hasScanMesh = Boolean(
      callbacks.hasScanMesh?.()
      || scanViewport?.hasMesh?.()
      || lastState.session?.has_model
    );
    const open = Boolean(lastState.meshEditOpen);
    btn.disabled = !hasScanMesh;
    btn.setAttribute("aria-pressed", String(open));
    btn.classList?.toggle?.("active", open);
  }

  function syncRigButton() {
    const btn = $("btnStageRig");
    if (!btn) return;
    btn.hidden = activeLayer !== "raw";
    const on = Boolean(scanViewport?.isRigVisible?.());
    btn.setAttribute("aria-pressed", String(on));
    btn.classList.toggle("active", on);
  }

  function syncAimRigButton() {
    const btn = $("btnStageAimRig");
    if (!btn) return;
    const connected = Boolean(lastState.rig?.connected);
    const busy = Boolean(
      lastState.rig?.busy
      || lastState.autoScan?.status === "running"
      || lastState.activeVision?.busy
      || lastState.activeVision?.activity?.active
    );
    const hasSession = Boolean(lastState.session?.id && !setup.isDrafting());
    const vp = activeLayer === "raw" ? scanViewport : cadViewport;
    const hasMesh = Boolean(vp?.hasMesh?.());
    const enabled = connected && !busy && hasSession && hasMesh;
    btn.disabled = !enabled;
    if (!connected) {
      btn.title = "Connect the ESP32 rig (or Simulator) to aim at this view";
    } else if (busy) {
      btn.title = "Rig is currently busy — wait or stop active motion first";
    } else if (!hasSession || !hasMesh) {
      btn.title = "Load a 3D scan or CAD model to match its viewing angle";
    } else if (lastState.rig?.elev_mode === "stepper" && !lastState.rig?.arm_homed) {
      btn.title = "Home the elevation arm first before aiming to this view";
    } else {
      btn.title = "Move turntable and arm to match your current 3D viewing angle";
    }
  }

  /** The Scan ↔ CAD blend belongs to the CAD viewport, and needs both models. */
  function syncGhostControl() {
    const wrap = $("stageGhostWrap");
    if (!wrap) return;
    const usable = activeLayer !== "raw" && hasRebuiltCad() && callbacks.canBlendScan?.() !== false;
    wrap.hidden = !usable;
    // The heatmap has its own overlay strength, so the CAD view keeps the blend it had
    const pct = activeLayer === "heatmap" ? Number($("cadScanOpacitySlider")?.value ?? 0) : ghostPct;
    const slider = $("stageGhostSlider");
    if (slider && doc.activeElement !== slider) slider.value = String(pct);
    if ($("stageGhostVal")) $("stageGhostVal").textContent = `${pct}%`;
  }

  function setGhost(pct) {
    const next = clampInt(pct, 0, 100);
    if (activeLayer !== "heatmap") ghostPct = next;
    if ($("stageGhostVal")) $("stageGhostVal").textContent = `${next}%`;
    callbacks.setScanBlend?.(next);
  }

  /** The layer that says most about a stage: the scan, the CAD, or how far apart they are. */
  function defaultLayerFor(stage) {
    if (stage === 1) return "raw";
    if (stage === 2 && !hasRebuiltCad() && callbacks.hasScanMesh?.()) return "raw";
    if (stage === 3 && hasRebuiltCad() && !$("btnCadHeatmapToggle")?.disabled) return "heatmap";
    if (stage === 4 && !hasRebuiltCad()) return "raw";
    return "cad";
  }

  /** Forget the previous project's layer, blend, sections and swapped view. */
  function resetForProject() {
    ghostPct = 0;
    activeLayer = "raw";
    setup.endDraft();
    doc?.body?.classList?.remove("s1-drafting");
    if ($("studioStageDraftNote")) $("studioStageDraftNote").hidden = true;
    stageView.setSwapped(false);
    pressSection("off");
    applyStageLayerVisibility();
  }

  function pressSection(axis) {
    doc?.querySelectorAll("#stageSectionGroup button[data-axis]").forEach((b) => {
      const on = b.dataset.axis === axis;
      b.setAttribute("aria-pressed", String(on));
      b.classList.toggle("active", on);
    });
  }

  function syncDraftUi() {
    const drafting = setup.isDrafting() && activeStage === 1;
    doc?.body?.classList.toggle("s1-drafting", drafting);
    if ($("studioStageDraftNote")) $("studioStageDraftNote").hidden = !drafting;
    if (drafting) pinManager?.closePopover?.();
  }

  async function startNewProject() {
    if (creatingNewProject) return;
    setProjectsDrawerOpen(false);
    setRigDrawerOpen(false);
    stageView.setMaximized(false);
    setup.endDraft();
    setStage(1);
    if (typeof callbacks.createUntitledProject === "function") {
      creatingNewProject = true;
      setup.setCreatingProject?.(true);
      try {
        const ok = await callbacks.createUntitledProject();
        creatingNewProject = false;
        setup.setCreatingProject?.(false);
        if (ok !== false) {
          setup.openForCurrentProject();
          win?.scrollTo?.({ top: 0, behavior: "smooth" });
        }
      } finally {
        creatingNewProject = false;
        setup.setCreatingProject?.(false);
      }
      return;
    }
    setup.startNew();
    win?.scrollTo?.({ top: 0, behavior: "smooth" });
  }

  function setStageLayer(layer, { userInitiated = false } = {}) {
    const next = ["raw", "heatmap", "cad"].includes(layer) ? layer : "raw";
    if (next === "heatmap" && $("btnCadHeatmapToggle")?.disabled && userInitiated) {
      callbacks.showToast?.("Heatmap available after CAD rebuild", "Run AI Mesh → CAD to compare surface deviation.", "info");
      return;
    }
    const prevLayer = activeLayer;
    activeLayer = next;
    if ((prevLayer === "raw") !== (next === "raw")) {
      callbacks.syncLayerCameraAngle?.({ fromLayer: prevLayer, toLayer: next });
    }
    applyStageLayerVisibility();
  }

  // -------------------------------------------------------------------------
  // Phone Live View status (the window itself, swap and maximize live in stage_view.js)
  // -------------------------------------------------------------------------
  function connectedPhone() {
    const list = lastState.devices || [];
    return list.find((d) => d?.connected !== false && d?.role !== "studio") || list[0] || null;
  }

  const DEFAULT_PIP_ZOOM_STOPS = [1, 1.5, 2, 4];

  function formatLiveZoom(rawZoom) {
    const n = Number(rawZoom);
    if (!Number.isFinite(n) || n <= 0) return "";
    const rounded = Math.round(n * 100) / 100;
    const hundredths = Math.round(rounded * 100) % 10;
    return `${hundredths !== 0 ? rounded.toFixed(2) : rounded.toFixed(1)}×`;
  }

  function resolveLiveZoomValue(phone) {
    const phoneZoom = phone && phone.zoom_factor != null && Number.isFinite(Number(phone.zoom_factor))
      ? Number(phone.zoom_factor)
      : null;
    const fallbackZoom = lastState.remoteZoomFactor != null && Number.isFinite(Number(lastState.remoteZoomFactor))
      ? Number(lastState.remoteZoomFactor)
      : null;
    return phoneZoom !== null ? phoneZoom : fallbackZoom;
  }

  function isAiZoomActive() {
    const src = String(lastState.remoteZoomSource || "");
    if (src.startsWith("ai_")) return true;
    if (src === "auto_scan" && Boolean(lastState.session?.auto_pipeline?.prescan_optics_plan)) return true;
    const psSt = String(lastState.session?.prescan_setup?.status || "").toLowerCase();
    return ["probing", "calibrating", "awaiting_agent"].includes(psSt);
  }

  function handlePipZoomClick(zoom) {
    if (!Number.isFinite(zoom)) return;
    if (callbacks.sendRemoteZoom?.(zoom) === false) return;
    const group = $("pipZoomGroup");
    const buttons = group
      ? (typeof group.querySelectorAll === "function"
        ? Array.from(group.querySelectorAll("button[data-zoom]"))
        : Array.from(group.children || []).filter((el) => el.tagName === "BUTTON"))
      : Array.from(doc?.querySelectorAll?.("#pipZoomGroup button[data-zoom]") || []);
    buttons.forEach((b) => {
      const on = Math.abs(Number(b.dataset?.zoom) - zoom) < 0.01;
      b.setAttribute("aria-pressed", String(on));
      b.classList?.toggle?.("active", on);
    });
    const customPill = group
      ? Array.from(group.children || []).find((el) => el.getAttribute?.("data-testid") === "pip-zoom-live-readout")
      : null;
    if (customPill) customPill.remove?.();
  }

  function syncPipZoomGroup(phone) {
    const group = $("pipZoomGroup");
    if (!group) return;
    let stops;
    if (phone && Array.isArray(phone.zoom_stops)) {
      stops = [...new Set(phone.zoom_stops.map(Number).filter((z) => Number.isFinite(z) && z > 0))].sort((a, b) => a - b);
      group.hidden = stops.length <= 1;
      if (group.hidden) return;
    } else if (Array.isArray(lastState.remoteZoomStops) && lastState.remoteZoomStops.length > 1) {
      stops = lastState.remoteZoomStops;
      group.hidden = false;
    } else {
      stops = DEFAULT_PIP_ZOOM_STOPS;
      group.hidden = false;
    }
    const key = stops.join();
    if (group.dataset && group.dataset.stops !== key) {
      group.dataset.stops = key;
      if (typeof doc?.createElement === "function" && typeof group.replaceChildren === "function") {
        group.replaceChildren(...stops.map((zoom) => {
          const btn = doc.createElement("button");
          btn.type = "button";
          btn.dataset.zoom = String(zoom);
          btn.textContent = `${Number(zoom.toFixed(1))}×`;
          btn.setAttribute("aria-pressed", "false");
          btn.addEventListener("click", () => handlePipZoomClick(zoom));
          return btn;
        }));
      }
    }
    const activeZoom = resolveLiveZoomValue(phone);
    const matchedStop = activeZoom !== null && stops.length
      ? stops.find((z) => Math.abs(z - activeZoom) <= 0.03) ?? null
      : null;
    const buttons = typeof group.querySelectorAll === "function"
      ? Array.from(group.querySelectorAll("button[data-zoom]"))
      : Array.from(group.children || []).filter((el) => el.tagName === "BUTTON");
    buttons.forEach((b) => {
      const on = matchedStop !== null && Math.abs(Number(b.dataset?.zoom) - matchedStop) <= 0.03;
      b.setAttribute("aria-pressed", String(on));
      b.classList?.toggle?.("active", on);
      b.disabled = !phone;
    });
    const existingPill = Array.from(group.children || []).find(
      (el) => el.getAttribute?.("data-testid") === "pip-zoom-live-readout"
    ) || null;
    if (activeZoom !== null && matchedStop === null) {
      const label = formatLiveZoom(activeZoom);
      if (existingPill) {
        existingPill.textContent = label;
      } else if (typeof doc?.createElement === "function" && typeof group.appendChild === "function") {
        const pill = doc.createElement("span");
        pill.className = "pip-zoom-custom-pill";
        pill.setAttribute("data-testid", "pip-zoom-live-readout");
        pill.textContent = label;
        group.appendChild(pill);
      }
    } else if (existingPill) {
      if (typeof existingPill.remove === "function") {
        existingPill.remove();
      } else if (typeof group.removeChild === "function") {
        group.removeChild(existingPill);
      }
    }
  }

  function syncPhonePipControls() {
    const dot = $("studioPhonePipDot");
    if (dot) dot.className = `studio-dot ${connectedPhone() ? "ok" : "off"}`;
    const metaEl = $("studioPhonePipMeta");
    const phone = connectedPhone();
    const activeZoom = resolveLiveZoomValue(phone);
    const zoomLabel = activeZoom !== null ? formatLiveZoom(activeZoom) : "";
    if (metaEl) {
      if (phone) {
        const parts = [];
        if (phone.transport) parts.push(String(phone.transport).toUpperCase());
        else parts.push("iPhone Live");
        if (zoomLabel) parts.push(zoomLabel);
        if (phone.battery_pct != null && Number.isFinite(Number(phone.battery_pct))) {
          parts.push(`🔋 ${Math.round(Number(phone.battery_pct))}%`);
        }
        metaEl.textContent = parts.join(" · ");
      } else {
        metaEl.textContent = "Waiting for iPhone…";
      }
    }
    const zoomBadge = $("studioPhonePipZoomBadge");
    if (zoomBadge) {
      if (activeZoom !== null && (phone || lastState.remoteZoomFactor != null)) {
        const aiActive = isAiZoomActive();
        zoomBadge.textContent = aiActive ? `AI ${zoomLabel}` : zoomLabel;
        if (zoomBadge.dataset) zoomBadge.dataset.source = aiActive ? "ai" : "manual";
        zoomBadge.hidden = false;
      } else {
        zoomBadge.hidden = true;
      }
    }
    const torchBtn = $("btnPipTorch");
    const srcTorch = $("btnRemoteTorch");
    if (torchBtn) {
      if (srcTorch) {
        const on = srcTorch.getAttribute("aria-pressed") === "true";
        torchBtn.setAttribute("aria-pressed", String(on));
        torchBtn.textContent = on ? "🔦 Torch On" : "🔦 Torch";
        torchBtn.hidden = Boolean(srcTorch.hidden);
        torchBtn.disabled = !phone || Boolean(srcTorch.disabled);
      } else {
        torchBtn.disabled = !phone;
      }
    }
    syncPipZoomGroup(phone);
    const focusBtn = $("btnPipFocusPlatter");
    const srcFocus = $("btnRemoteFocusPlatter");
    if (focusBtn) {
      if (srcFocus) {
        const locked = srcFocus.getAttribute("aria-pressed") === "true";
        const focusBusy = Boolean(srcFocus.disabled) || String(srcFocus.textContent || "").includes("Focusing");
        focusBtn.setAttribute("aria-pressed", String(locked));
        focusBtn.hidden = Boolean(srcFocus.hidden);
        focusBtn.disabled = !phone || Boolean(srcFocus.disabled);
        focusBtn.textContent = focusBusy
          ? "🎯 Focusing…"
          : (locked ? "🎯 Locked" : "🎯 Focus Platter");
      } else {
        focusBtn.disabled = !phone;
      }
    }
    const focusAutoBtn = $("btnPipFocusAuto");
    const srcFocusAuto = $("btnRemoteFocusAuto");
    if (focusAutoBtn) {
      if (srcFocusAuto) {
        focusAutoBtn.hidden = Boolean(srcFocusAuto.hidden);
        focusAutoBtn.disabled = !phone || Boolean(srcFocusAuto.disabled);
      } else {
        focusAutoBtn.disabled = !phone;
      }
    }
    const captureBtn = $("btnPipCapture");
    if (captureBtn) {
      captureBtn.disabled = !phone;
    }
    const lockBadge = $("studioPhonePipLockBadge");
    if (lockBadge && srcFocus) {
      lockBadge.hidden = srcFocus.getAttribute("aria-pressed") !== "true";
    }
  }

  // -------------------------------------------------------------------------
  // 4-Stage Navigation Sync
  // -------------------------------------------------------------------------
  function setStage(stageNum, { syncCanonical = true } = {}) {
    const next = clampInt(stageNum, 1, 4);
    activeStage = next;
    if (doc?.body) {
      doc.body.dataset.studioStage = String(next);
    }

    if (syncCanonical) {
      const tab = stageToCanonicalTab(next);
      callbacks.switchTab?.(tab, { fromShell: true });
    }

    doc?.querySelectorAll("#studioStageStrip button[data-stage]").forEach((btn) => {
      const sel = Number(btn.dataset.stage) === next;
      btn.setAttribute("aria-selected", String(sel));
      btn.classList.toggle("active", sel);
    });

    setStageLayer(defaultLayerFor(next));

    const s1 = $("stage1Panel");
    if (s1) s1.hidden = next !== 1;
    const s3 = $("stage4Panel");
    if (s3) s3.hidden = next !== 3;
    syncDraftUi();
    syncStagePanels();
    agentChat?.syncRouteUi?.();
  }

  function syncStagePanels() {
    if (activeStage === 1) syncStage1Panel();
    else if (activeStage === 2) syncStage2Panel();
    else if (activeStage === 3) syncStage3ReviewPanel();
    else syncStage4ExtensionsBar();
  }

  function onExternalTabSwitch(tab) {
    if (tab === stageToCanonicalTab(activeStage)) return;
    setStage(tab === "scan" ? 1 : tab === "cad-agent" ? 2 : 4, { syncCanonical: false });
  }

  // -------------------------------------------------------------------------
  // Flexible AI Shot Budget Helper (0..100 direct number + - / + steppers)
  // -------------------------------------------------------------------------
  function getCurrentBudget() {
    const av = lastState.activeVision;
    const rawCap = Number(av?.max_shots_user_cap);
    const maxCap = Number.isFinite(rawCap) && rawCap >= 1 ? Math.min(100, rawCap) : 100;
    const used = Number.isFinite(Number(av?.shots_used)) ? Number(av.shots_used) : 0;
    const rawMax = av && av.max_shots !== undefined && av.max_shots !== null
      ? Number(av.max_shots)
      : Number($("avMaxShotsSelect")?.value ?? 12);
    const max = clampShotBudget(Number.isFinite(rawMax) ? rawMax : 12, maxCap);
    if (setup.isDrafting()) return { used: 0, max: setup.getDraftBudget(), maxCap };
    return { used, max, maxCap };
  }

  async function applyShotBudgetValue(nextVal, btnEl = null) {
    const { maxCap } = getCurrentBudget();
    const clamped = clampShotBudget(nextVal, maxCap);
    if (setup.isDrafting()) { // sent when the project is created
      setup.setDraftBudget(clamped);
      syncBudgetControls();
      return;
    }

    // Update UI inputs optimistically
    const s1In = $("s1ShotBudgetInput");
    const s3In = $("avShotBudgetInput");
    if (s1In && doc.activeElement !== s1In) s1In.value = String(clamped);
    if (s3In && doc.activeElement !== s3In) s3In.value = String(clamped);

    // Sync legacy select if matching option exists
    const sel = $("avMaxShotsSelect");
    if (sel) {
      const hasOpt = Array.from(sel.options || []).some((o) => Number(o.value) === clamped);
      if (!hasOpt) {
        const opt = doc.createElement("option");
        opt.value = String(clamped);
        opt.textContent = `${clamped} shots`;
        sel.appendChild(opt);
      }
      sel.value = String(clamped);
    }

    if (typeof callbacks.updateShotBudget === "function") {
      await callbacks.updateShotBudget(clamped, btnEl);
    }
    syncBudgetControls();
  }

  function syncBudgetControls() {
    const { used, max, maxCap } = getCurrentBudget();
    for (const id of ["s1ShotBudgetInput", "avShotBudgetInput"]) {
      const inp = $(id);
      if (!inp) continue;
      inp.min = "0";
      inp.max = String(maxCap);
      if (doc?.activeElement !== inp || setup.isDrafting()) inp.value = String(max);
    }
    const decBtns = [$("s1ShotBudgetDec"), $("avShotBudgetDec")].filter(Boolean);
    const incBtns = [$("s1ShotBudgetInc"), $("avShotBudgetInc")].filter(Boolean);
    decBtns.forEach((b) => { b.disabled = max <= 0; });
    incBtns.forEach((b) => { b.disabled = max >= maxCap; });

    const s1ArmBtn = $("btnS1ArmAiRig");
    if (s1ArmBtn) {
      const armed = !setup.isDrafting() && Boolean(lastState.activeVision?.session_armed || lastState.session?.active_vision_armed);
      s1ArmBtn.classList.toggle("armed", armed);
      s1ArmBtn.textContent = armed
        ? `✓ AI Rig Armed (${used}/${max} shots) · Disarm`
        : `⚡ Arm AI Rig Control (${used}/${max})`;
    }
    const s1BudgetLbl = $("s1ShotBudgetLabel");
    if (s1BudgetLbl) {
      s1BudgetLbl.textContent = `${used} used / ${max} max`;
    }
  }

  // -------------------------------------------------------------------------
  // Stage 1: Project & Pre-Flight Setup (setup_panel.js) + rig calibration status
  // -------------------------------------------------------------------------
  function syncStage1Panel() {
    setup.sync();

    // Sync Calibrate Rig (30s) button
    const calBtn = $("btnS1CalibrateRig");
    const calStatus = $("s1CalibrateStatus");
    const cal = lastState.rigCalBadge || { state: "uncalibrated", cls: "b-warn", text: "Calibrate Rig (30s)" };
    if (calBtn) {
      calBtn.textContent = cal.state === "calibrated" ? `✓ ${cal.text}` : `🎯 ${cal.text}`;
      calBtn.className = `sm ${cal.state === "calibrated" ? "emerald" : "amber"}`;
    }
    if (calStatus) {
      calStatus.textContent = cal.state === "calibrated"
        ? "Kinematic calibration active"
        : cal.state === "mismatch"
          ? "Hardware/zoom changed — re-calibrate"
          : "Uncalibrated — takes 30s";
    }

    syncBudgetControls();
  }

  // -------------------------------------------------------------------------
  // Stage 1: Mandatory Stopped-Scan Recovery Card
  // -------------------------------------------------------------------------
  function syncStoppedScanCard() {
    const card = $("stoppedScanRecoveryCard");
    if (!card) return;
    const st = computeStoppedScanRecoveryState({
      session: lastState.session,
      autoScan: lastState.autoScan,
      reconStatus: lastState.reconStatus,
    });
    card.hidden = !st.visible;
    if (!st.visible) {
      discardConfirming = false;
      return;
    }
    const badge = $("stoppedScanBadge");
    const summary = $("stoppedScanSummary");
    const detail = $("stoppedScanDetail");
    const btnCont = $("btnStoppedScanContinue");
    const btnDisc = $("btnStoppedScanDiscard");
    const confRow = $("stoppedScanDiscardConfirm");

    if (badge) badge.textContent = st.badgeText;
    if (summary) summary.textContent = st.headline;
    if (detail) detail.textContent = st.detail;
    if (btnCont) {
      btnCont.textContent = st.continueLabel;
      btnCont.dataset.recoveryKind = st.kind;
    }
    if (btnDisc) btnDisc.hidden = discardConfirming;
    if (confRow) confRow.hidden = !discardConfirming;
  }

  // -------------------------------------------------------------------------
  // Stage 2: Full AI Provider + Model + CAD Adapter Selector Bar, run brief and visual agent work
  // -------------------------------------------------------------------------
  function syncStage2Panel() {
    const srcProv = $("cadAiProvider");
    const dstProv = $("s3AiProviderSelect");
    if (srcProv && dstProv) {
      // Mirror ALL optgroups & options (12+ providers, 100% parity!)
      const sig = Array.from(srcProv.options || []).map((o) => `${o.value}:${o.textContent}`).join("|");
      if (dstProv.dataset.sig !== sig) {
        dstProv.dataset.sig = sig;
        const frag = doc.createDocumentFragment();
        for (const child of Array.from(srcProv.children)) {
          if (child.tagName === "OPTGROUP") {
            const grp = doc.createElement("optgroup");
            grp.label = child.label;
            for (const opt of Array.from(child.children)) {
              const o = doc.createElement("option");
              o.value = opt.value;
              o.textContent = opt.textContent;
              grp.appendChild(o);
            }
            frag.appendChild(grp);
          } else if (child.tagName === "OPTION") {
            const o = doc.createElement("option");
            o.value = child.value;
            o.textContent = child.textContent;
            frag.appendChild(o);
          }
        }
        dstProv.replaceChildren(frag);
      }
      if (dstProv.value !== srcProv.value) dstProv.value = srcProv.value;
    }

    const srcModel = $("cadAiModel");
    const dstModel = $("s3AiModelInput");
    if (srcModel && dstModel && doc.activeElement !== dstModel) {
      dstModel.value = srcModel.value;
    }

    // Mirror ALL CAD adapters from cadAgentStatus (fallback to canonical 6)
    const dstAdapter = $("s3CadAdapterSelect");
    if (dstAdapter) {
      const adapters = Array.isArray(lastState.cadAgentStatus?.cad_adapters) && lastState.cadAgentStatus.cad_adapters.length
        ? lastState.cadAgentStatus.cad_adapters
        : [
            { id: "solidcraft", name: "SolidCraft MCP" },
            { id: "fusion360", name: "Fusion 360" },
            { id: "freecad", name: "FreeCAD" },
            { id: "openscad", name: "OpenSCAD" },
            { id: "build123d", name: "Build123d / CadQuery" },
            { id: "custom_mcp", name: "Custom MCP / CLI" },
          ];
      const sig = adapters.map((a) => `${a.id}:${a.name}`).join("|");
      if (dstAdapter.dataset.sig !== sig) {
        dstAdapter.dataset.sig = sig;
        dstAdapter.replaceChildren(...adapters.map((a) => {
          const opt = doc.createElement("option");
          opt.value = a.id;
          opt.textContent = a.name || a.id;
          return opt;
        }));
      }
      const curAdapter = callbacks.getSelectedCadAdapter?.() || lastState.cadAgentStatus?.config?.cad_adapter || "solidcraft";
      if (curAdapter && Array.from(dstAdapter.options).some((o) => o.value === curAdapter)) {
        dstAdapter.value = curAdapter;
      }
    }

    // Sync Stage 2 Pin Tray
    const s3Tray = $("s3PinTray");
    if (s3Tray && pinManager) {
      pinManager.renderPinChips(s3Tray, { emptyText: "", showClearAll: true });
    }
    const btnFixPins = $("btnS3FixPins");
    if (btnFixPins && pinManager) {
      const cnt = pinManager.getPins().length;
      btnFixPins.hidden = cnt === 0;
      btnFixPins.textContent = `✨ Revise CAD with ${cnt} Pin${cnt === 1 ? "" : "s"}`;
    }

    const brief = $("s2BriefText");
    if (brief) {
      const text = callbacks.getBriefSummary?.() || "";
      brief.textContent = text;
      brief.title = text;
    }
    const connectors = $("btnS3OpenFullConnectors");
    if (connectors) {
      const needsSetup = lastState.cadAgentStatus?.configured === false;
      connectors.setAttribute("aria-expanded", String(Boolean($("cadConnectorsDrawer")?.open)));
      connectors.textContent = needsSetup ? "⚙ Set Up AI & CAD" : "⚙ API Key & MCP";
      connectors.className = needsSetup ? "sm amber" : "sm ghost";
    }
    const restartBtn = $("btnS3RestartJob");
    if (restartBtn) {
      const job = lastState.cadJob;
      const st = String(job?.status || "").toLowerCase();
      const uiSt = String(job?.ui_state || "").toLowerCase();
      const sameScan = Boolean(job && lastState.session?.id && (!job.scan_id || job.scan_id === lastState.session.id));
      const isLive = ["running", "queued", "waiting_input"].includes(st);
      const canRestart = sameScan && !isLive && (
        ["failed", "error", "cancelled"].includes(st)
        || ["failed_setup", "failed_stopped"].includes(uiSt)
      );
      restartBtn.hidden = !canRestart;
    }
    syncAgentWork();
    syncBudgetControls();
  }

  /** Before/after thumbnails, 1-line live activity bar, and Open Live Chat launcher. */
  function syncAgentWork() {
    const job = lastState.cadJob;
    const phase = describeAgentPhase(job);
    const badge = $("s2PhaseBadge");
    if (badge) {
      badge.className = `badge ${phase.cls}${phase.live ? " cad-rev-pulse-badge" : ""}`;
      badge.textContent = phase.text;
    }

    const bar = $("s2LiveActivityBar");
    if (bar) {
      bar.hidden = !job;
      const actText = $("s2LiveActivityText");
      if (actText) {
        const line = String(job?.latest_activity || "").trim() || phase.text || "Ready";
        actText.textContent = line;
        actText.title = line;
      }
      const unreadEl = $("s2ChatUnreadBadge");
      if (unreadEl) {
        const count = Number(agentChat?.getUnreadCount?.() || 0);
        const chatOpen = Boolean(agentChat?.isOpen?.());
        unreadEl.hidden = count <= 0 || chatOpen;
        unreadEl.textContent = count > 99 ? "99+" : String(count);
      }
    }

    const box = $("s2VisualWork");
    if (!box) return;
    const renders = pickAgentRenders(job);
    box.hidden = !renders.length;
    // Renders keep their URL across revisions, so the revision decides when to load them again
    const version = `${job?.id || ""}-${job?.revision_count || 0}-${job?.status || ""}`;
    const sig = JSON.stringify([version, renders.map((v) => v.url), phase.live]);
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;

    $("s2Thumbs")?.replaceChildren(...renders.map((view) => {
      const btn = doc.createElement("button");
      btn.type = "button";
      btn.className = "s2-thumb";
      btn.setAttribute("data-testid", `s2-thumb-${view.name.replace(/\.png$/, "")}`);
      const img = doc.createElement("img");
      img.src = `${view.url}${view.url.includes("?") ? "&" : "?"}v=${encodeURIComponent(version)}`;
      img.alt = view.label;
      img.loading = "lazy";
      const cap = doc.createElement("span");
      cap.textContent = view.label;
      btn.append(img, cap);
      btn.addEventListener("click", () => callbacks.openArtifact?.(view));
      return btn;
    }));
    const list = $("s2StepTimeline");
    if (list) {
      list.hidden = true;
      list.replaceChildren();
    }
  }

  // -------------------------------------------------------------------------
  // Stage 3: Review & Print (Option D2 Crisp 3-Card Dock)
  // -------------------------------------------------------------------------
  function syncStage3ReviewPanel() {
    const job = lastState.cadJob;
    const s = lastState.session;

    // Card 1: Per-Face Deviation & 3D Pins
    const faceBarsEl = $("s4FaceBars");
    if (faceBarsEl) {
      const perFace = job?.deviation?.per_face_mm || s?.cad_rebuild?.deviation?.per_face_mm || {};
      const faces = [
        ["top", "Top"], ["bottom", "Bottom"], ["front", "Front"],
        ["back", "Back"], ["left", "Left"], ["right", "Right"],
      ];
      const nodes = faces.map(([key, label]) => {
        const val = perFace[key];
        const hasNum = val !== null && val !== undefined && Number.isFinite(Number(val));
        const num = hasNum ? Number(val) : null;
        const tone = !hasNum ? "muted" : num <= 0.5 ? "pass" : num <= 1.5 ? "warn" : "fail";
        const btn = doc.createElement("button");
        btn.type = "button";
        btn.className = `s4-face-bar tone-${tone}`;
        btn.dataset.face = key;
        btn.setAttribute("data-testid", `s4-face-${key}`);
        btn.setAttribute("aria-pressed", String(selectedFace === key));
        btn.title = `Orbit 3D view to ${label} face`;
        const topRow = doc.createElement("div");
        topRow.className = "s4-face-bar-row";
        const nameSp = doc.createElement("span");
        nameSp.textContent = label;
        const valB = doc.createElement("b");
        valB.textContent = hasNum ? `${num.toFixed(2)} mm` : "—";
        topRow.appendChild(nameSp);
        topRow.appendChild(valB);

        const track = doc.createElement("div");
        track.className = "s4-face-bar-track";
        const fill = doc.createElement("div");
        fill.className = "s4-face-bar-fill";
        fill.style.width = hasNum ? `${Math.min(100, Math.max(10, Math.round((num / 2.0) * 100)))}%` : "0%";
        track.appendChild(fill);

        btn.appendChild(topRow);
        btn.appendChild(track);
        btn.addEventListener("click", () => {
          selectedFace = key;
          setStageLayer($("btnCadHeatmapToggle")?.disabled ? "cad" : "heatmap");
          cadViewport?.orientToFace?.(key);
          syncStage3ReviewPanel();
        });
        return btn;
      });
      const focusedFace = doc.activeElement?.closest?.("#s4FaceBars button")?.dataset.face;
      faceBarsEl.replaceChildren(...nodes);
      if (focusedFace) faceBarsEl.querySelector(`button[data-face="${focusedFace}"]`)?.focus?.({ preventScroll: true });
      const worst = faces
        .map(([key, label]) => ({ label, mm: perFace[key] == null ? NaN : Number(perFace[key]) }))
        .filter((f) => Number.isFinite(f.mm))
        .sort((a, b) => b.mm - a.mm)[0];
      const insight = $("s4FaceInsight");
      if (insight) {
        insight.textContent = !worst
          ? "Face scores appear after the first CAD rebuild."
          : worst.mm <= 0.5
            ? `Every face is within 0.50 mm. The largest gap is ${worst.label}, ${worst.mm.toFixed(2)} mm.`
            : `Look at ${worst.label} first: it is ${worst.mm.toFixed(2)} mm from the scan.`;
      }
    }

    const s4PinsTray = $("s4PinTray");
    if (s4PinsTray && pinManager) {
      pinManager.renderPinChips(s4PinsTray, {
        emptyText: "No 3D pins yet — click 📌 Pin in the viewport to mark a spot.",
        showClearAll: true,
      });
    }
    const s4FixBtn = $("btnS4FixPins");
    if (s4FixBtn && pinManager) {
      const cnt = pinManager.getPins().length;
      s4FixBtn.disabled = cnt === 0 && !job?.id;
      s4FixBtn.textContent = cnt > 0 ? `✨ Fix ${cnt} Pin${cnt === 1 ? "" : "s"}` : "✨ Annotate & Revise";
    }
    const s4OverrideBtn = $("btnS4OverrideQa");
    if (s4OverrideBtn) {
      const canOverride = Boolean(job && job.promoted === false && (job.rebuilt_stl_url || job.failure_guidance?.has_draft_cad));
      s4OverrideBtn.hidden = !canOverride;
    }

    // Card 2: Print & Export Readiness
    const s4PrintMeta = $("s4PrintMeta");
    const qa = job?.printability || s?.metrology || null;
    const dims = job?.printability?.extents_mm || s?.cad_rebuild?.dimensions_mm || s?.metrology?.dimensions_mm || null;
    if (s4PrintMeta) {
      const bits = [];
      if (dims) {
        const dArr = Array.isArray(dims) ? dims : [dims.x, dims.y, dims.z];
        bits.push(`${dArr.map((n) => Number(n || 0).toFixed(1)).join(" × ")} mm`);
      }
      if (qa) {
        const wt = qa.watertight ?? qa.is_watertight;
        if (wt !== undefined) bits.push(wt ? "Watertight ✓" : "Open mesh");
      }
      s4PrintMeta.textContent = bits.length ? bits.join(" · ") : "Build or scan a model to inspect print readiness.";
    }

    // Export links (STEP / 3MF / STL / ZIP)
    const arts = Array.isArray(job?.artifacts) ? job.artifacts : [];
    const findArt = (ext) => arts.find((a) => String(a?.name || "").toLowerCase().endsWith(ext))?.url || "";
    const stepUrl = findArt(".step") || findArt(".stp");
    const tmfUrl = findArt(".3mf");
    const stlUrl = job?.rebuilt_stl_url || s?.cad_rebuild?.stl_url || (s?.id ? `/api/sessions/${encodeURIComponent(s.id)}/artifacts/calibrated_part_mm.stl` : "");
    const zipUrl = s?.id ? `/api/sessions/${encodeURIComponent(s.id)}/export-zip` : "";

    const bindExport = (id, url) => {
      const el = $(id);
      if (!el) return;
      if (url) {
        el.href = url;
        el.classList.remove("disabled");
        el.removeAttribute("aria-disabled");
      } else {
        el.removeAttribute("href");
        el.classList.add("disabled");
        el.setAttribute("aria-disabled", "true");
      }
    };
    bindExport("s4ExportStep", stepUrl);
    bindExport("s4Export3mf", tmfUrl);
    bindExport("s4ExportStl", stlUrl);
    bindExport("s4ExportZip", zipUrl);

    // Card 2: Independent Reviewer
    const revBadge = $("s4ReviewerBadge");
    const revSummary = $("s4ReviewerSummary");
    if (revBadge && revSummary) {
      if (!job) {
        revBadge.className = "badge b-muted";
        revBadge.textContent = "No CAD Run";
        revSummary.textContent = "Run AI → CAD to get an independent review and comparison renders.";
      } else if (job.review_passed === true) {
        revBadge.className = "badge b-pass";
        revBadge.textContent = "Reviewer Passed ✓";
        revSummary.textContent = `Verified Rev #${job.revision_count || 0} (${job.ai_provider || "AI"} · ${job.model || "default"}).`;
      } else if (job.review_verdict) {
        revBadge.className = "badge b-warn";
        revBadge.textContent = `Review: ${job.review_verdict}`;
        revSummary.textContent = `Check the deviation bars, or change the AI for a fresh pass.`;
      } else {
        revBadge.className = "badge b-a";
        revBadge.textContent = String(job.status || "Ready").toUpperCase();
        revSummary.textContent = `Model: ${job.ai_provider || "configured"} · ${job.model || "default"}`;
      }
    }
  }

  // -------------------------------------------------------------------------
  // Stage 4: 2-Mode Extensions Workbench (Run Extension | Pipelines)
  // -------------------------------------------------------------------------
  function setStage4Mode(mode) {
    stage4Mode = mode === "pipelines" ? "pipelines" : "extension";
    if (doc?.body) doc.body.dataset.s4Mode = stage4Mode;
    const extBtn = $("btnS4ModeExtension");
    const pipeBtn = $("btnS4ModePipelines");
    if (extBtn) {
      const on = stage4Mode === "extension";
      extBtn.classList.toggle("active", on);
      extBtn.setAttribute("aria-pressed", String(on));
    }
    if (pipeBtn) {
      const on = stage4Mode === "pipelines";
      pipeBtn.classList.toggle("active", on);
      pipeBtn.setAttribute("aria-pressed", String(on));
    }
    syncStage4ExtensionsBar();
  }

  function syncStage4ExtensionsBar() {
    const row = $("s5ExtChipsRow");
    if (!row || !doc) return;
    if (doc.body && !doc.body.dataset.s4Mode) doc.body.dataset.s4Mode = stage4Mode;
    const exts = Array.isArray(lastState.extensions) ? lastState.extensions : [];
    const pipelines = Array.isArray(lastState.pipelines) ? lastState.pipelines : [];
    const liveCount = exts.filter((e) => e.connected).length;

    const pipeModeBtn = $("btnS4ModePipelines");
    if (pipeModeBtn) {
      pipeModeBtn.textContent = `Pipelines (${pipelines.length})`;
    }
    const extModeBtn = $("btnS4ModeExtension");
    if (extModeBtn) {
      extModeBtn.classList.toggle("active", stage4Mode === "extension");
      extModeBtn.setAttribute("aria-pressed", String(stage4Mode === "extension"));
    }
    if (pipeModeBtn) {
      pipeModeBtn.classList.toggle("active", stage4Mode === "pipelines");
      pipeModeBtn.setAttribute("aria-pressed", String(stage4Mode === "pipelines"));
    }

    const trigPill = $("s4AutoTriggersPill");
    if (trigPill) {
      const armed = pipelines.filter((p) => {
        const t = String(p?.trigger?.type || "manual").toLowerCase();
        return t === "on_scan_complete" || t === "on_cad_complete";
      });
      if (armed.length === 0) {
        trigPill.hidden = true;
      } else {
        trigPill.hidden = false;
        if (armed.length === 1) {
          const t = String(armed[0].trigger?.type || "");
          const tLbl = t === "on_scan_complete" ? "On Scan" : "On CAD";
          trigPill.textContent = `⚡ 1 Auto-Trigger: ${tLbl}`;
        } else {
          trigPill.textContent = `⚡ ${armed.length} Auto-Triggers`;
        }
        trigPill.title = armed
          .map((p) => `${p.name || p.id} (${p.trigger?.type === "on_scan_complete" ? "On Scan" : "On CAD"})`)
          .join(" · ");
      }
    }

    const frag = doc.createDocumentFragment();
    for (const ext of exts) {
      const btn = doc.createElement("button");
      btn.type = "button";
      const isSelected = ext.id === lastState.selectedExtId;
      btn.className = `s5-ext-chip${isSelected ? " active" : ""}`;
      btn.setAttribute("aria-pressed", String(isSelected));
      btn.dataset.extId = ext.id;

      const dot = doc.createElement("span");
      dot.className = `studio-dot ${ext.connected ? "ok" : "off"}`;
      const lbl = doc.createElement("span");
      lbl.textContent = `${ext.icon || "🔌"} ${ext.name || ext.id}`;
      btn.appendChild(dot);
      btn.appendChild(lbl);
      btn.addEventListener("click", () => {
        setStage4Mode("extension");
        callbacks.selectExtension?.(ext.id);
      });
      frag.appendChild(btn);
    }
    if (!exts.length) {
      const hint = doc.createElement("span");
      hint.className = "muted-xs";
      hint.textContent = "No running extensions detected yet — start local extensions or open Store.";
      frag.appendChild(hint);
    }
    row.replaceChildren(frag);
    row.hidden = stage4Mode === "pipelines";

    const statusBadge = $("s5ExtStatusBadge");
    if (statusBadge) {
      if (liveCount > 0) {
        statusBadge.className = "badge b-pass";
        statusBadge.textContent = `${liveCount} Connected ✓`;
      } else if (exts.length > 0) {
        statusBadge.className = "badge b-warn";
        statusBadge.textContent = `${exts.length} Offline`;
      } else {
        statusBadge.className = "badge b-muted";
        statusBadge.textContent = "0 Connected";
      }
    }

    const pipePanel = $("extPipelinesPanel");
    const wsEl = $("extWorkspace");
    const emptyEl = $("extEmptyState");
    if (pipePanel) pipePanel.hidden = stage4Mode !== "pipelines";
    if (wsEl) {
      const showWs = stage4Mode === "extension" && liveCount > 0;
      wsEl.style.display = showWs ? "grid" : "none";
      wsEl.hidden = !showWs;
    }
    if (emptyEl) {
      const showEmpty = stage4Mode === "extension" && liveCount === 0;
      emptyEl.style.display = showEmpty ? "flex" : "none";
      emptyEl.hidden = !showEmpty;
    }
  }

  // -------------------------------------------------------------------------
  // Projects Slide-Over Drawer (Option D2 Left Drawer)
  // -------------------------------------------------------------------------
  function getDrawerFocusables(drawer) {
    if (!drawer || typeof drawer.querySelectorAll !== "function") return [];
    try {
      return focusableIn(drawer);
    } catch (_) {
      return Array.from(
        drawer.querySelectorAll('a[href], button, input, select, textarea, summary, [tabindex]:not([tabindex="-1"])')
      ).filter((node) => !node.disabled && !node.hidden && (node.tabIndex === undefined || node.tabIndex >= 0));
    }
  }

  function restoreDrawerFocus(opener) {
    if (!opener) return;
    if ("isConnected" in opener && !opener.isConnected) return;
    opener.focus?.({ preventScroll: true });
  }

  function focusDrawerFirst(drawer, preferredEl = null) {
    if (!drawer) return;
    if (preferredEl && !preferredEl.disabled && !preferredEl.hidden) {
      preferredEl.focus?.({ preventScroll: true });
      return;
    }
    const items = getDrawerFocusables(drawer);
    if (items.length) {
      items[0].focus?.({ preventScroll: true });
      return;
    }
    drawer.tabIndex = -1;
    drawer.focus?.({ preventScroll: true });
  }

  function setProjectsDrawerOpen(open) {
    const next = Boolean(open);
    const wasOpen = projectsDrawerOpen;
    if (next && !wasOpen) {
      projectsDrawerOpener = doc?.activeElement || $("btnStudioProjects") || null;
    }
    projectsDrawerOpen = next;
    if (projectsDrawerOpen) rigDrawerOpen = false;
    syncDrawersUi();
    if (projectsDrawerOpen) {
      callbacks.refreshProjects?.().then(() => renderProjectsDrawerList());
      renderProjectsDrawerList();
      focusDrawerFirst($("studioProjectsDrawer"), $("studioProjSearch"));
    } else if (wasOpen && !rigDrawerOpen) {
      const opener = projectsDrawerOpener;
      projectsDrawerOpener = null;
      restoreDrawerFocus(opener);
    }
  }

  function renderProjectsDrawerList() {
    const listEl = $("studioProjectsList");
    const countLbl = $("studioTopProjectsCount");
    const all = Array.isArray(lastState.projects) ? lastState.projects : [];
    if (countLbl) countLbl.textContent = `Projects (${all.length})`;
    if (!listEl || !doc) return;

    const filtered = filterProjectsList(all, { query: projectsSearch, filter: projectsFilter });
    if (!filtered.length) {
      const empty = doc.createElement("div");
      empty.className = "studio-drawer-empty";
      empty.textContent = all.length ? "No projects match that filter." : "No projects yet — click + New Project to start.";
      listEl.replaceChildren(empty);
      return;
    }

    const frag = doc.createDocumentFragment();
    for (const p of filtered) {
      const isCurrent = p.id === lastState.session?.id;
      const row = doc.createElement("div");
      row.className = `studio-proj-row${isCurrent ? " current" : ""}`;
      row.dataset.projectId = p.id;
      row.setAttribute("data-testid", `drawer-project-${p.id}`);

      const thumb = doc.createElement("div");
      thumb.className = "studio-proj-thumb";
      if (p.thumbnail_url) {
        const img = doc.createElement("img");
        img.src = p.thumbnail_url;
        img.alt = "";
        img.loading = "lazy";
        thumb.appendChild(img);
      } else {
        thumb.textContent = p.has_cad_rebuild ? "CAD" : p.has_model ? "3D" : "NEW";
      }

      const mid = doc.createElement("div");
      mid.className = "studio-proj-mid";

      if (inlineRenameId === p.id) {
        const form = doc.createElement("form");
        form.className = "studio-proj-rename-form";
        const inp = doc.createElement("input");
        inp.type = "text";
        inp.value = p.name || "";
        inp.maxLength = 120;
        inp.setAttribute("aria-label", "Rename project");
        inp.setAttribute("data-testid", "proj-inline-rename-input");
        const save = doc.createElement("button");
        save.type = "submit";
        save.className = "sm primary";
        save.textContent = "Save";
        const cancel = doc.createElement("button");
        cancel.type = "button";
        cancel.className = "sm ghost";
        cancel.textContent = "Cancel";
        cancel.addEventListener("click", () => {
          inlineRenameId = null;
          renderProjectsDrawerList();
        });
        form.addEventListener("submit", async (ev) => {
          ev.preventDefault();
          const nextName = inp.value.trim();
          inlineRenameId = null;
          if (nextName && nextName !== p.name) {
            await callbacks.renameProjectInline?.(p.id, nextName);
          }
          renderProjectsDrawerList();
        });
        form.appendChild(inp);
        form.appendChild(save);
        form.appendChild(cancel);
        mid.appendChild(form);
        setTimeout(() => inp.focus?.(), 0);
      } else {
        const openBtn = doc.createElement("button");
        openBtn.type = "button";
        openBtn.className = "studio-proj-open-btn";
        const nameB = doc.createElement("strong");
        nameB.textContent = p.name || p.id;
        const meta = doc.createElement("span");
        meta.className = "studio-proj-meta";
        const badge = doc.createElement("span");
        badge.className = `badge ${p.has_cad_rebuild ? "b-pass" : p.has_model ? "b-a" : "b-muted"}`;
        badge.textContent = p.has_cad_rebuild ? "CAD" : p.has_model ? "Mesh" : "Draft";
        const extra = doc.createElement("span");
        const bits = [];
        if (p.frame_count) bits.push(`${p.frame_count} photos`);
        if (p.dimensions_mm) {
          bits.push(`${Number(p.dimensions_mm.x).toFixed(0)}×${Number(p.dimensions_mm.y).toFixed(0)}×${Number(p.dimensions_mm.z).toFixed(0)} mm`);
        }
        extra.textContent = bits.join(" · ") || (isCurrent ? "Active" : "Empty");
        meta.appendChild(badge);
        meta.appendChild(extra);
        openBtn.appendChild(nameB);
        openBtn.appendChild(meta);
        openBtn.addEventListener("click", async () => {
          setup.endDraft();
          const needsReload = !isCurrent
            || ((p.has_model || p.has_cad_rebuild) && !scanViewport?.hasMesh?.() && !cadViewport?.hasMesh?.());
          if (needsReload) {
            await callbacks.openProject?.(p.id);
          }
          setProjectsDrawerOpen(false);
        });
        mid.appendChild(openBtn);
      }

      const acts = doc.createElement("div");
      acts.className = "studio-proj-acts";

      const renBtn = doc.createElement("button");
      renBtn.type = "button";
      renBtn.className = "sm ghost";
      renBtn.title = "Rename project";
      renBtn.setAttribute("aria-label", `Rename ${p.name}`);
      renBtn.textContent = "✎";
      renBtn.addEventListener("click", () => {
        inlineRenameId = p.id;
        renderProjectsDrawerList();
      });

      const delBtn = doc.createElement("button");
      delBtn.type = "button";
      delBtn.className = "sm ghost-danger";
      delBtn.title = "Delete project";
      delBtn.setAttribute("aria-label", `Delete ${p.name}`);
      delBtn.textContent = "🗑";
      delBtn.addEventListener("click", async () => {
        await callbacks.deleteProject?.(p);
        renderProjectsDrawerList();
      });

      acts.appendChild(renBtn);
      acts.appendChild(delBtn);

      row.appendChild(thumb);
      row.appendChild(mid);
      row.appendChild(acts);
      frag.appendChild(row);
    }
    listEl.replaceChildren(frag);
  }

  // -------------------------------------------------------------------------
  // Rig & Defaults 6-Tab Slide-Over Drawer (Option A/C/D2 Right Drawer)
  // The iPhone, rig and printer panels are the live ones: they are moved here once and only shown or hidden.
  // -------------------------------------------------------------------------
  function mountDrawerPanels() {
    const phonePanel = $("cardPhoneScanner")?.closest(".panel");
    const rigPanel = $("esp32Drawer");
    const matPanel = $("dlMatLetter")?.closest("details");
    if (phonePanel) $("rigDrawerPhoneCol")?.appendChild(phonePanel);
    if (rigPanel) {
      rigPanel.open = true;
      $("rigDrawerRigCol")?.appendChild(rigPanel);
    }
    for (const el of [$("printerPanel"), matPanel]) {
      if (el) $("rigDrawerPrintersHost")?.appendChild(el);
    }
  }

  const RIG_DRAWER_TABS = [
    { id: "defaults", label: "Studio Defaults" },
    { id: "hardware", label: "Hardware & Rig" },
    { id: "printers", label: "Printers & .3mf" },
    { id: "ai", label: "AI & CAD / MCP" },
    { id: "alerts", label: "Alerts & Auth" },
    { id: "guides", label: "Guides & Wiring" },
  ];

  function setRigDrawerOpen(open, tab = null) {
    const next = Boolean(open);
    const wasOpen = rigDrawerOpen;
    if (next && !wasOpen) {
      rigDrawerOpener = doc?.activeElement || $("btnOpenRigDefaultsDrawer") || null;
    }
    rigDrawerOpen = next;
    if (rigDrawerOpen) projectsDrawerOpen = false;
    if (tab && RIG_DRAWER_TABS.some((t) => t.id === tab)) {
      rigDrawerTab = tab;
    }
    syncDrawersUi();
    if (rigDrawerOpen) {
      renderRigDrawerContent();
      if (!wasOpen) {
        focusDrawerFirst($("studioRigDrawer"));
      }
    } else if (wasOpen && !projectsDrawerOpen) {
      const opener = rigDrawerOpener;
      rigDrawerOpener = null;
      restoreDrawerFocus(opener);
    }
  }

  function renderRigDrawerContent() {
    const tabsEl = $("studioRigDrawerTabs");
    const bodyEl = $("studioRigDrawerBody");
    if (!tabsEl || !bodyEl || !doc) return;
    if ($("rigDrawerHardwareHost")) $("rigDrawerHardwareHost").hidden = rigDrawerTab !== "hardware";
    if ($("rigDrawerPrintersHost")) $("rigDrawerPrintersHost").hidden = rigDrawerTab !== "printers";

    // Status arrives several times a second. Redraw only on a real change, so a click in progress survives.
    const cad = lastState.cadAgentStatus;
    const sig = JSON.stringify([
      rigDrawerTab, lastState.studioDefaults, lastState.rig?.connected, lastState.rig?.name, lastState.activePrinterId,
      cad?.config?.ai_provider, cad?.config?.model, cad?.config?.cad_adapter, cad?.code_exec_enabled,
      cad?.providers?.length, cad?.cad_adapters?.length,
    ]);
    if (sig === rigDrawerSig && tabsEl.childElementCount) return;
    rigDrawerSig = sig;

    tabsEl.replaceChildren(...RIG_DRAWER_TABS.map((t) => {
      const b = doc.createElement("button");
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(t.id === rigDrawerTab));
      b.setAttribute("data-testid", `rig-drawer-tab-${t.id}`);
      b.className = t.id === rigDrawerTab ? "active" : "";
      b.textContent = t.label;
      b.addEventListener("click", () => {
        rigDrawerTab = t.id;
        renderRigDrawerContent();
        if ($("studioRigDrawerScroll")) $("studioRigDrawerScroll").scrollTop = 0;
      });
      return b;
    }));

    const frag = doc.createDocumentFragment();
    const mkSection = (title, desc, rows = []) => {
      const sec = doc.createElement("div");
      sec.className = "studio-drawer-sec";
      const h = doc.createElement("h4");
      h.textContent = title;
      sec.appendChild(h);
      if (desc) {
        const p = doc.createElement("p");
        p.className = "studio-drawer-desc";
        p.textContent = desc;
        sec.appendChild(p);
      }
      for (const r of rows) sec.appendChild(r);
      return sec;
    };

    const mkActionRow = (label, sub, btnLabel, btnCls, onClick, testId = "") => {
      const row = doc.createElement("div");
      row.className = "studio-drawer-row";
      const left = doc.createElement("div");
      left.className = "studio-drawer-row-text";
      const strong = doc.createElement("strong");
      strong.textContent = label;
      left.appendChild(strong);
      if (sub) {
        const small = doc.createElement("small");
        small.textContent = sub;
        left.appendChild(small);
      }
      const btn = doc.createElement("button");
      btn.type = "button";
      btn.className = `sm ${btnCls}`;
      btn.textContent = btnLabel;
      if (testId) btn.setAttribute("data-testid", testId);
      btn.addEventListener("click", onClick);
      row.appendChild(left);
      row.appendChild(btn);
      return row;
    };

    if (rigDrawerTab === "defaults") {
      const defs = lastState.studioDefaults || {};
      frag.appendChild(mkSection(
        "Studio Defaults & First-Run Setup",
        "All 18 Studio Defaults (printer, filament, support material, rebuild goal, surface, capture profile, scan preset, detail, engine, reviewer gate, workflow checkpoints, AI scan setup, and autopilot) pre-fill every new project.",
        [
          mkActionRow(
            "Edit Full Studio Defaults",
            `Filament: ${defs.default_material || "PETG"} · Goal: ${defs.default_cad_goal || "exact_replica"} · Review: ${defs.require_independent_review !== false ? "On" : "Off"}`,
            "Open Defaults Editor",
            "primary",
            () => { setRigDrawerOpen(false); $("btnOpenStudioDefaults")?.click(); },
            "drawer-open-defaults-btn"
          ),
          mkActionRow(
            "Replay 3-Step Guided Onboarding",
            "Scan Mode & Printer → AI & CAD Connectors → iPhone Pairing",
            "Launch Onboarding",
            "ghost",
            () => { setRigDrawerOpen(false); $("btnOpenOnboarding")?.click(); }
          ),
          mkActionRow(
            "Save Current CAD Brief as Defaults",
            "Use this project's settings for future projects",
            "Save as Default",
            "ghost",
            () => { callbacks.saveCurrentAsDefaults?.(); }
          ),
        ]
      ));
    } else if (rigDrawerTab === "hardware") {
      const rig = lastState.rig;
      frag.appendChild(mkSection(
        "More Rig Setup",
        "The rig stays locked until it is homed. Emergency Stop and the bench checks are always available.",
        [
          mkActionRow(
            "Find or Name a Rig, USB-C and Wi-Fi Help",
            rig?.connected ? `Connected: ${rig.name || rig.hostname || "ESP32 Rig"}` : "Offline. Find a rig on your network, simulate one, or get pairing help.",
            "Open Connections",
            "primary",
            () => { setRigDrawerOpen(false); $("btnConnectionsModal")?.click(); },
            "drawer-open-connections-btn"
          ),
        ]
      ));
    } else if (rigDrawerTab === "printers") {
      const pName = $("printerSelect")?.selectedOptions?.[0]?.textContent || "Target 3D Printer";
      frag.appendChild(mkSection(
        "Print Rig .3mf Kits",
        "Multi-plate .3mf kits of the AutoRig, laid out for your printer's bed.",
        [
          mkActionRow(
            "1-Click Print-Ready Scanner .3mf Kits",
            `Active Printer: ${pName}`,
            "🖨 Print Rig .3mf Kits",
            "emerald",
            () => { setRigDrawerOpen(false); $("btnOpenPrintScanner")?.click(); },
            "drawer-print-kits-btn"
          ),
        ]
      ));
    } else if (rigDrawerTab === "ai") {
      const cfg = lastState.cadAgentStatus?.config || {};
      const provCount = Array.isArray(lastState.cadAgentStatus?.providers) ? lastState.cadAgentStatus.providers.length : 12;
      const adapterCount = Array.isArray(lastState.cadAgentStatus?.cad_adapters) ? lastState.cadAgentStatus.cad_adapters.length : 6;
      const execOn = Boolean(lastState.cadAgentStatus?.code_exec_enabled);
      frag.appendChild(mkSection(
        "AI Providers, CAD Adapters & Universal MCP",
        `All ${provCount} AI providers (local harnesses, Ollama/LM Studio, cloud APIs) and all ${adapterCount} CAD adapters (SolidCraft, Fusion 360, FreeCAD, OpenSCAD, Build123d, Custom MCP/CLI).`,
        [
          mkActionRow(
            "AI Provider, Live Models, API Key & CAD Adapters",
            `Current: ${cfg.ai_provider || "configured"} · ${cfg.model || "default"} → ${cfg.cad_adapter || "solidcraft"}`,
            "Open Full AI & CAD Config",
            "primary",
            () => {
              setRigDrawerOpen(false);
              setStage(2);
              setConnectorsOpen(true);
            },
            "drawer-open-ai-config-btn"
          ),
          mkActionRow(
            "Universal Agent mcp.json / opencode.json",
            "Connect Claude Code, OpenCode, T3 Code, Cursor, or Antigravity via stdio MCP",
            "📋 Copy mcp.json",
            "ghost",
            () => { setRigDrawerOpen(false); $("btnOpenMcpModal")?.click(); },
            "drawer-copy-mcp-btn"
          ),
          mkActionRow(
            "Local Agent Execution Safety",
            execOn ? "Local execution consent enabled for this Mac" : "Off by default (ORBITSCAN_ALLOW_CAD_CODE_EXEC=0 safe default)",
            execOn ? "View Safety Settings" : "Review Consent",
            execOn ? "ghost" : "amber",
            () => {
              setRigDrawerOpen(false);
              setStage(2);
              $("cadRunExecNotice")?.scrollIntoView?.({ behavior: "smooth", block: "center" });
            }
          ),
        ]
      ));
    } else if (rigDrawerTab === "alerts") {
      frag.appendChild(mkSection(
        "Always-On macOS Service, Push Alerts & LAN Security",
        "Manage com.orbitscan.studio LaunchAgent, Browser/Chime/ntfy/Webhook alerts, and HttpOnly LAN API Token paired devices.",
        [
          mkActionRow(
            "Always-On Service & Push Alerts",
            "LaunchAgent status, Browser pop-ups, Chime, ntfy.sh & Discord/Slack webhooks",
            "🔔 Open Alerts Settings",
            "primary",
            () => { setRigDrawerOpen(false); $("btnAlertsModal")?.click(); },
            "drawer-open-alerts-btn"
          ),
          mkActionRow(
            "LAN API Token Auth & Paired Devices",
            "Sign in with ORBITSCAN_API_TOKEN and manage per-device allow_cad_exec permissions",
            "🔐 Security & Devices",
            "ghost",
            () => {
              setRigDrawerOpen(false);
              $("btnConnectionsModal")?.click();
              const auth = $("connAuthDrawer");
              if (auth) auth.open = true;
            }
          ),
        ]
      ));
    } else if (rigDrawerTab === "guides") {
      frag.appendChild(mkSection(
        "Build, Wiring, BOM Guides & Extension Store",
        "Offline searchable assembly guides, interactive wiring diagrams, BOM pinouts, and the OrbitScan Extension Store.",
        [
          mkActionRow(
            "In-App Build & Wiring Guides Hub",
            "AutoRig XL & Compact assembly animations, wiring diagrams & BOM tables",
            "📘 Open Guides Hub",
            "primary",
            () => { setRigDrawerOpen(false); $("btnOpenGuides")?.click(); },
            "drawer-open-guides-btn"
          ),
          mkActionRow(
            "OrbitScan Extension Store",
            "Browse Official & Community HTTP extensions or probe a custom /manifest.json",
            "🛒 Open Extension Store",
            "ghost",
            () => { setRigDrawerOpen(false); setStage(4); $("btnOpenExtStore")?.click(); },
            "drawer-open-ext-store-btn"
          ),
        ]
      ));
    }

    bodyEl.replaceChildren(frag);
  }

  /** API key, endpoint, MCP and safety settings: shown on request below the Stage 2 bar. */
  function setConnectorsOpen(open) {
    const dr = $("cadConnectorsDrawer");
    if (!dr) return;
    dr.dataset.userToggled = "1";
    dr.open = Boolean(open);
    $("btnS3OpenFullConnectors")?.setAttribute("aria-expanded", String(dr.open));
    if (dr.open) dr.scrollIntoView?.({ behavior: "smooth", block: "start" });
  }

  function isAnyDrawerOpen() {
    return Boolean(projectsDrawerOpen || rigDrawerOpen);
  }

  function syncDrawersUi() {
    const scrim = $("studioDrawerScrim");
    const projDr = $("studioProjectsDrawer");
    const rigDr = $("studioRigDrawer");
    const anyOpen = isAnyDrawerOpen();
    if (scrim) scrim.classList.toggle("open", anyOpen);
    if (projDr) {
      projDr.classList.toggle("open", projectsDrawerOpen);
      projDr.hidden = !projectsDrawerOpen;
      projDr.setAttribute("aria-modal", "true");
    }
    if (rigDr) {
      rigDr.classList.toggle("open", rigDrawerOpen);
      rigDr.hidden = !rigDrawerOpen;
      rigDr.setAttribute("aria-modal", "true");
    }
    $("btnStudioProjects")?.setAttribute("aria-expanded", String(projectsDrawerOpen));
    $("btnOpenRigDefaultsDrawer")?.setAttribute("aria-expanded", String(rigDrawerOpen));
  }

  // -------------------------------------------------------------------------
  // Top Bar Pinned Stop Rig + Calibrate Rig + Hardware Dot Sync
  // -------------------------------------------------------------------------
  function syncTopBarStatus() {
    const autoRunning = Boolean(
      lastState.autoScan && ["running", "waiting_for_arm"].includes(String(lastState.autoScan.status || "").toLowerCase())
    );
    const avMoving = Boolean(lastState.activeVision?.busy || lastState.activeVision?.activity?.active);
    const hasActiveLease = Boolean(lastState.hardwareLease && !lastState.hardwareLease.preempted);
    const rigActive = Boolean(lastState.rig?.busy || lastState.rig?.sweep_active || hasActiveLease);
    const stopBtn = $("btnTopStopRig");
    if (stopBtn) {
      stopBtn.hidden = !(autoRunning || avMoving || rigActive);
    }

    const calBtn = $("btnTopCalibrateRig");
    const cal = lastState.rigCalBadge || { state: "uncalibrated", cls: "b-warn", text: "Calibrate Rig (30s)" };
    if (calBtn) {
      calBtn.textContent = cal.state === "calibrated" ? `✓ ${cal.text}` : cal.text;
      calBtn.classList.toggle("is-calibrated", cal.state === "calibrated");
      calBtn.classList.toggle("is-warn", cal.state !== "calibrated");
    }

    const wsOffline = lastState.wsConnected === false;
    const wsBadge = $("studioTopWsOfflineBadge");
    if (wsBadge) {
      wsBadge.hidden = !wsOffline;
      if (wsOffline) wsBadge.textContent = "Studio offline — reconnecting…";
    }

    const rig = lastState.rig;
    const rigDot = $("studioTopRigDot");
    const rigLbl = $("studioTopRigLabel");
    if (wsOffline) {
      if (rigDot) rigDot.className = "studio-dot off";
      if (rigLbl && !wsBadge) rigLbl.textContent = "Studio offline — reconnecting…";
      else if (rigLbl) rigLbl.textContent = "Rig offline";
    } else if (rig?.last_error || rig?.stop_failed) {
      if (rigDot) rigDot.className = "studio-dot bad";
      if (rigLbl) rigLbl.textContent = "Rig error";
    } else if (rig?.connected && rig.elev_mode === "stepper" && !rig.arm_homed) {
      if (rigDot) rigDot.className = "studio-dot warn";
      if (rigLbl) rigLbl.textContent = "Home Arm";
    } else if (rig?.connected) {
      if (rigDot) rigDot.className = "studio-dot ok";
      if (rigLbl) rigLbl.textContent = rig.is_simulated ? "Rig (simulated)" : "Rig ready";
    } else {
      if (rigDot) rigDot.className = "studio-dot off";
      if (rigLbl) rigLbl.textContent = "Rig offline";
    }

    const phone = connectedPhone();
    if ($("studioTopPhoneDot")) $("studioTopPhoneDot").className = `studio-dot ${!wsOffline && phone ? "ok" : "off"}`;
    if ($("studioTopPhoneLabel")) {
      const pct = Number(phone?.battery_pct);
      $("studioTopPhoneLabel").textContent = wsOffline || !phone ? "Pair iPhone"
        : phone.battery_pct != null && Number.isFinite(pct) ? `iPhone ${Math.round(pct)}%` : "iPhone";
    }

    const nameEl = $("studioTopProjectName");
    if (nameEl) {
      nameEl.textContent = pendingProjectName || lastState.session?.name || "Loading…";
    }
  }

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------
  function bindEvents() {
    if (!doc) return;

    // Top bar
    $("btnStudioProjects")?.addEventListener("click", () => setProjectsDrawerOpen(!projectsDrawerOpen));
    $("btnStudioNewProject")?.addEventListener("click", startNewProject);
    $("btnTopPhoneChip")?.addEventListener("click", () => setRigDrawerOpen(true, "hardware"));
    $("btnTopRigChip")?.addEventListener("click", () => {
      setRigDrawerOpen(true, "hardware");
      const unhomed = Boolean(lastState.rig?.connected && lastState.rig.elev_mode === "stepper" && !lastState.rig.arm_homed);
      if (unhomed && $("rigHomeRequiredBanner")) {
        $("rigHomeRequiredBanner")?.scrollIntoView?.({ block: "nearest" });
      } else {
        $("esp32Drawer")?.scrollIntoView?.({ block: "nearest" });
      }
    });
    $("btnTopStopRig")?.addEventListener("click", () => {
      callbacks.emergencyStopRig?.();
    });
    $("btnTopCalibrateRig")?.addEventListener("click", () => {
      $("btnOpenRigCalWizard")?.click();
    });
    $("btnOpenRigDefaultsDrawer")?.addEventListener("click", () => {
      setRigDrawerOpen(!rigDrawerOpen);
    });

    // Drawer scrim & close buttons
    $("studioDrawerScrim")?.addEventListener("click", () => {
      setProjectsDrawerOpen(false);
      setRigDrawerOpen(false);
    });
    $("btnCloseStudioProjects")?.addEventListener("click", () => setProjectsDrawerOpen(false));
    $("btnCloseStudioRigDrawer")?.addEventListener("click", () => setRigDrawerOpen(false));
    $("btnDrawerNewProject")?.addEventListener("click", startNewProject);
    $("studioProjSearch")?.addEventListener("input", (e) => {
      projectsSearch = e.target.value;
      renderProjectsDrawerList();
    });
    doc.querySelectorAll("#studioProjFilterGroup button[data-pfilter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        projectsFilter = btn.dataset.pfilter || "all";
        doc.querySelectorAll("#studioProjFilterGroup button[data-pfilter]").forEach((b) => {
          const on = b === btn;
          b.setAttribute("aria-pressed", String(on));
          b.classList.toggle("active", on);
        });
        renderProjectsDrawerList();
      });
    });

    // 4-Stage strip (stages 1/2/4 are #tabBtnScan/#tabBtnCadAgent/#tabBtnExtensions wired in app.js)
    doc.querySelectorAll("#studioStageStrip button[data-stage]").forEach((btn) => {
      if (btn.id === "tabBtnScan" || btn.id === "tabBtnCadAgent" || btn.id === "tabBtnExtensions") return;
      btn.addEventListener("click", () => setStage(Number(btn.dataset.stage)));
    });

    // Persistent 3D Stage floating toolbar
    doc.querySelectorAll("#stageLayerGroup button[data-stage-layer]").forEach((btn) => {
      btn.addEventListener("click", () => setStageLayer(btn.dataset.stageLayer, { userInitiated: true }));
    });
    $("btnStageCaliper")?.addEventListener("click", () => {
      pinManager?.setPinMode(false);
      const targetBtn = activeLayer === "raw" ? $("btnMeasureTool") : $("btnCadMeasureTool");
      targetBtn?.click();
      syncStageCaliperButton();
    });
    $("btnStageMeshEdit")?.addEventListener("click", () => {
      callbacks.toggleMeshEdit?.();
    });
    $("btnStagePin")?.addEventListener("click", () => {
      if (!pinManager) return;
      const next = pinManager.togglePinMode();
      if (next) {
        scanViewport?.stopMeasuring?.();
        cadViewport?.stopMeasuring?.();
        const slot = $("studioStageViewportSlot");
        if (slot && typeof slot.getBoundingClientRect === "function" && slot.getBoundingClientRect().top < 96) {
          win?.scrollTo?.(0, 0);
        }
      }
      syncStageCaliperButton();
    });
    $("btnStageClearPins")?.addEventListener("click", () => {
      pinManager?.clearAllPins();
    });
    $("btnStageFlip")?.addEventListener("click", () => {
      setStage(1);
      const flip = $("flipStitchStepper");
      const proDrawer = flip?.closest?.("details");
      if (proDrawer) proDrawer.open = true;
      flip?.scrollIntoView?.({ behavior: "smooth", block: "center" });
    });
    $("btnStageGrid")?.addEventListener("click", () => {
      $("btnToggleGrid")?.click();
      const on = $("btnToggleGrid")?.getAttribute("aria-pressed") === "true";
      const b = $("btnStageGrid");
      if (b) {
        b.setAttribute("aria-pressed", String(on));
        b.classList.toggle("active", on);
      }
    });
    $("btnStageRig")?.addEventListener("click", () => {
      const vp = getActiveViewportInstance();
      if (!vp?.setRigVisible) return;
      const next = !vp.isRigVisible?.();
      scanViewport?.setRigVisible?.(next, { userOverride: true });
      cadViewport?.setRigVisible?.(next, { userOverride: true });
      syncRigButton();
    });
    $("btnStageAimRig")?.addEventListener("click", () => {
      callbacks.aimRigToCurrentView?.({ layer: activeLayer, btnEl: $("btnStageAimRig") });
    });
    doc.querySelectorAll("#stageSectionGroup button[data-axis]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const axis = btn.dataset.axis || "off";
        if (axis !== "off" && activeLayer !== "heatmap" && !$("btnCadHeatmapToggle")?.disabled) {
          setStageLayer("heatmap");
        }
        doc.querySelector(`#cadSectionGroup button[data-axis="${axis}"]`)?.click();
        pressSection(axis);
      });
    });
    $("stageGhostSlider")?.addEventListener("input", (e) => setGhost(e.target.value));
    stageView.bind();
    $("btnPipTorch")?.addEventListener("click", () => $("btnRemoteTorch")?.click());
    $("btnPipFocusPlatter")?.addEventListener("click", () => $("btnRemoteFocusPlatter")?.click());
    $("btnPipFocusAuto")?.addEventListener("click", () => $("btnRemoteFocusAuto")?.click());
    $("btnPipCapture")?.addEventListener("click", () => $("btnSyncCapture")?.click());
    $("btnPipImport48")?.addEventListener("click", () => $("btnImportA")?.click());
    doc.querySelectorAll("#pipZoomGroup button[data-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        handlePipZoomClick(Number(btn.dataset.zoom));
      });
    });

    // Stage 1: Project & Pre-Flight Setup
    setup.bind();

    // Flexible AI Shot Budget Steppers & Direct Number Inputs (shown in Stage 1, the original stays in step)
    const bindBudgetPair = (decId, inputId, incId) => {
      $(decId)?.addEventListener("click", (e) => {
        const cur = clampShotBudget($(inputId)?.value ?? getCurrentBudget().max, getCurrentBudget().maxCap);
        applyShotBudgetValue(cur - 1, e.currentTarget);
      });
      $(incId)?.addEventListener("click", (e) => {
        const cur = clampShotBudget($(inputId)?.value ?? getCurrentBudget().max, getCurrentBudget().maxCap);
        applyShotBudgetValue(cur + 1, e.currentTarget);
      });
      $(inputId)?.addEventListener("change", (e) => {
        applyShotBudgetValue(e.target.value, null);
      });
      $(inputId)?.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          applyShotBudgetValue(e.target.value, null);
        }
      });
    };
    bindBudgetPair("s1ShotBudgetDec", "s1ShotBudgetInput", "s1ShotBudgetInc");
    bindBudgetPair("avShotBudgetDec", "avShotBudgetInput", "avShotBudgetInc");

    // Stage 1: Stopped-Scan Recovery Card bindings
    $("btnStoppedScanContinue")?.addEventListener("click", async (e) => {
      const kind = e.currentTarget.dataset.recoveryKind || "auto_scan_stopped";
      await callbacks.continueStoppedScan?.(kind, e.currentTarget);
    });
    $("btnStoppedScanDiscard")?.addEventListener("click", () => {
      discardConfirming = true;
      syncStoppedScanCard();
      $("btnStoppedScanDiscardCancel")?.focus?.();
    });
    $("btnStoppedScanDiscardCancel")?.addEventListener("click", () => {
      discardConfirming = false;
      syncStoppedScanCard();
    });
    $("btnStoppedScanDiscardConfirm")?.addEventListener("click", async (e) => {
      await callbacks.discardStoppedScan?.(e.currentTarget);
      discardConfirming = false;
      syncStoppedScanCard();
    });

    // Stage 2: Agent & CAD Adapter Selector Bar bindings
    $("s3AiProviderSelect")?.addEventListener("change", (e) => {
      const src = $("cadAiProvider");
      if (src) {
        src.value = e.target.value;
        src.dispatchEvent(new Event("change"));
      }
      callbacks.onStage2AiChanged?.();
    });
    $("s3AiModelInput")?.addEventListener("input", (e) => {
      const src = $("cadAiModel");
      if (src) {
        src.value = e.target.value;
        src.dispatchEvent(new Event("input"));
      }
    });
    $("s3AiModelInput")?.addEventListener("change", (e) => {
      const src = $("cadAiModel");
      if (src) {
        src.value = e.target.value;
        src.dispatchEvent(new Event("change"));
      }
      callbacks.onStage2AiChanged?.();
    });
    $("btnS3RefreshModels")?.addEventListener("click", () => {
      $("btnDetectLocalModels")?.click();
    });
    $("s3CadAdapterSelect")?.addEventListener("change", (e) => {
      callbacks.selectCadAdapter?.(e.target.value);
      callbacks.onStage2AiChanged?.();
    });
    $("btnS3RestartJob")?.addEventListener("click", (e) => {
      callbacks.restartCadJob?.(e.currentTarget);
    });
    $("btnS3OpenFullConnectors")?.addEventListener("click", () => setConnectorsOpen(!$("cadConnectorsDrawer")?.open));
    $("btnToggleCadConnectors")?.addEventListener("click", () => win?.setTimeout?.(syncStage2Panel, 0));
    $("btnS2EditBrief")?.addEventListener("click", () => {
      setStage(1);
      setup.focusNotes();
    });
    $("btnS3FixPins")?.addEventListener("click", (e) => {
      callbacks.submitPinsRevision?.(e.currentTarget);
    });

    // Stage 3: Review & Print 3-Card Dock bindings
    $("btnS4Caliper")?.addEventListener("click", () => $("btnStageCaliper")?.click());
    $("btnS4DropPin")?.addEventListener("click", () => {
      pinManager?.setPinMode(true);
    });
    $("btnS4FixPins")?.addEventListener("click", (e) => {
      if (pinManager && pinManager.getPins().length > 0) {
        callbacks.submitPinsRevision?.(e.currentTarget);
      } else {
        $("btnOpenAnnotateFromPreview")?.click();
      }
    });
    $("btnS4OverrideQa")?.addEventListener("click", () => {
      $("btnOverrideQaGate")?.click();
    });
    $("btnS4OpenSlicer")?.addEventListener("click", () => {
      const version = $("scanPrintVersion"); // this stage reviews the CAD, so the CAD is what gets printed
      if (version && Array.from(version.options).some((o) => o.value === "cad")) {
        version.value = "cad";
        version.dispatchEvent(new Event("change"));
      }
      $("btnScanBarPrint")?.click();
    });
    $("btnS2OpenAgentChat")?.addEventListener("click", () => {
      agentChat?.setOpen?.(true, { focusInput: false });
      syncAgentWork();
    });
    $("btnS4DiscussChat")?.addEventListener("click", () => {
      agentChat?.focusComposer?.();
    });
    $("btnS4SwitchModelRun")?.addEventListener("click", () => {
      setStage(2);
      $("s3AiProviderSelect")?.focus?.();
    });

    // Stage 4: Extensions bindings
    $("btnS4ModeExtension")?.addEventListener("click", () => setStage4Mode("extension"));
    $("btnS4ModePipelines")?.addEventListener("click", () => setStage4Mode("pipelines"));
    $("s4AutoTriggersPill")?.addEventListener("click", () => setStage4Mode("pipelines"));
    $("btnS5RefreshExt")?.addEventListener("click", () => $("btnRefreshExtensions")?.click());
    $("btnS5OpenStore")?.addEventListener("click", () => $("btnOpenExtStore")?.click());
    $("btnS5DiscussChat")?.addEventListener("click", () => {
      agentChat?.focusComposer?.();
    });

    // Escape closes slide-over drawers cleanly, Tab traps focus inside open drawers
    doc.addEventListener("keydown", (ev) => {
      if (ev.key === "Tab" && !ev.isComposing) {
        if (callbacks.anyModalOpen?.()) return;
        const activeDrawer = projectsDrawerOpen ? $("studioProjectsDrawer") : (rigDrawerOpen ? $("studioRigDrawer") : null);
        if (!activeDrawer) return;
        const items = getDrawerFocusables(activeDrawer);
        if (!items.length) {
          ev.preventDefault?.();
          activeDrawer.focus?.({ preventScroll: true });
          return;
        }
        const from = doc.activeElement;
        const inside = typeof activeDrawer.contains === "function" ? activeDrawer.contains(from) : items.includes(from);
        const leaving = from === activeDrawer || !inside || from === (ev.shiftKey ? items[0] : items[items.length - 1]);
        if (!leaving) return;
        ev.preventDefault?.();
        (ev.shiftKey ? items[items.length - 1] : items[0])?.focus?.();
        return;
      }
      if (ev.key === "Escape") {
        if (callbacks.anyModalOpen?.()) return; // a dialog can be open above a drawer, and closes first
        if (projectsDrawerOpen) { setProjectsDrawerOpen(false); ev.stopPropagation?.(); }
        else if (rigDrawerOpen) { setRigDrawerOpen(false); ev.stopPropagation?.(); }
        else if (Number(win?.innerWidth || 1440) <= 1120 && agentChat?.isOpen?.()) {
          agentChat.setOpen(false);
          ev.stopPropagation?.();
        }
        else if (pinManager?.getOpenPinId?.()) { pinManager.closePopover(); ev.stopPropagation?.(); }
        else if (stageView.isMaximized() && !scanViewport?.isMeasuring?.() && !cadViewport?.isMeasuring?.()) {
          stageView.setMaximized(false);
        }
      }
    });
  }

  function syncPinsUi() {
    if (!pinManager) return;
    const count = pinManager.getPins().length;
    const pinMode = pinManager.isPinMode();
    $("studioStageHost")?.classList.toggle("has-surface-pins", count > 0);
    const btnPin = $("btnStagePin");
    if (btnPin) {
      btnPin.setAttribute("aria-pressed", String(pinMode));
      btnPin.classList.toggle("active", pinMode);
      btnPin.textContent = count > 0 ? `📌 Pin (${count})` : "📌 Pin";
    }
    const btnClear = $("btnStageClearPins");
    if (btnClear) {
      btnClear.hidden = count === 0;
      btnClear.textContent = `Clear All (${count})`;
    }
    const s3Tray = $("s3PinTray");
    if (s3Tray) pinManager.renderPinChips(s3Tray, { emptyText: "", showClearAll: true });
    const s4Tray = $("s4PinTray");
    if (s4Tray) {
      pinManager.renderPinChips(s4Tray, {
        emptyText: "No 3D pins yet — click 📌 Pin in the viewport to mark a spot.",
        showClearAll: true,
      });
    }
    const s3Fix = $("btnS3FixPins");
    if (s3Fix) {
      s3Fix.hidden = count === 0;
      s3Fix.textContent = `✨ Revise CAD with ${count} Pin${count === 1 ? "" : "s"}`;
    }
    const s4Fix = $("btnS4FixPins");
    if (s4Fix) {
      s4Fix.textContent = count > 0 ? `✨ Fix ${count} Pin${count === 1 ? "" : "s"}` : "✨ Annotate & Revise";
    }
    agentChat?.syncPins?.();
  }

  function setPendingProjectName(name) {
    pendingProjectName = name ? String(name) : null;
    syncTopBarStatus();
  }

  function updateState(patch = {}) {
    const hadCad = hasRebuiltCad();
    lastState = { ...lastState, ...patch };
    if (patch.session?.name) pendingProjectName = null;
    // The first CAD of a project takes the place of the raw scan as soon as it exists
    if (!hadCad && hasRebuiltCad() && activeStage !== 1 && activeLayer === "raw") setStageLayer(defaultLayerFor(activeStage));
    syncTopBarStatus();
    syncStoppedScanCard();
    syncBudgetControls();
    syncPhonePipControls();
    syncGhostControl();
    syncMeshEditButton();
    syncRigButton();
    syncAimRigButton();
    syncStagePanels();
    if (projectsDrawerOpen) renderProjectsDrawerList();
    if (rigDrawerOpen) renderRigDrawerContent();
    const cnt = Array.isArray(lastState.projects) ? lastState.projects.length : 0;
    const lbl = $("studioTopProjectsCount");
    if (lbl) lbl.textContent = `Projects (${cnt})`;
    agentChat?.syncRouteUi?.();
  }

  let collapsibleCards = null;

  function init() {
    mountPersistentStageViewports();
    collapsibleCards = initCollapsibleCards({ doc, storage: win?.localStorage });
    bindEvents();
    setStage(1, { syncCanonical: false });
    callbacks.refreshProjects?.();
    syncTopBarStatus();
    syncPinsUi();
    syncStageCaliperButton();
    syncMeshEditButton();
    syncAimRigButton();
  }

  return {
    init,
    setStage,
    setStage4Mode,
    getStage4Mode: () => stage4Mode,
    expandCard: (key) => collapsibleCards?.setCollapsed?.(key, false),
    getStage: () => activeStage,
    setStageLayer,
    getStageLayer: () => activeLayer,
    getActiveViewport: getActiveViewportInstance,
    onExternalTabSwitch,
    resetForProject,
    setPendingProjectName,
    showDefaultLayer: () => setStageLayer(defaultLayerFor(activeStage)),
    startNewProject,
    focusProjectNotes: () => { setStage(1); setup.focusNotes(); },
    openPartFilamentPicker: () => { setStage(1); setup.focusFilament(); },
    isDrafting: () => setup.isDrafting(),
    endDraft: () => setup.endDraft(),
    getScanBlend: () => ghostPct,
    view: stageView,
    setPhonePipOpen: stageView.setPipOpen,
    setProjectsDrawerOpen,
    setRigDrawerOpen,
    isAnyDrawerOpen,
    updateState,
    syncPinsUi,
    syncStage1Panel,
    syncStage2Panel,
    syncStage3ReviewPanel,
    syncStage4ExtensionsBar,
    syncStoppedScanCard,
    syncBudgetControls,
    syncStageCaliperButton,
    syncMeshEditButton,
    syncRigButton,
    syncAimRigButton,
    applyShotBudgetValue,
    get collapsibleCards() {
      return collapsibleCards;
    },
  };
}
