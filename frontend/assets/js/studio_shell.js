// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Unified 5-Stage Agentic Studio Shell for OrbitScan Studio.
 *
 * Orchestrates:
 * - Compact Top Bar (Projects slide-over, + New Project, pinned Stop Rig, Calibrate Rig pill,
 *   Rig & Defaults slide-over, Agent Chat toggle)
 * - Clean 5-Stage Workspace Strip (1. New & Pre-Flight · 2. Capture & Mesh · 3. AI -> CAD ·
 *   4. Review & Print · 5. Extensions) synced bidirectionally with existing tab hooks
 * - Persistent Live 3D Viewport Stage across ALL 5 stages (Layer switcher, 3D Pins, Caliper,
 *   Mesh Edit, Flip, Grid, Section X/Y/Z, and draggable Phone Live View PIP)
 * - Stage 1 Option D2 2-column New Project & Zero-Touch Autopilot panel (with flexible AI shot budget)
 * - Stage 2 Mandatory Stopped-Scan Recovery Card (Continue Scan / Discard Current Scan)
 * - Stage 3 Full AI Provider (12+) + Model + CAD Adapter (6+) selector bar & flexible shot budget
 * - Stage 4 Option D2 3-Card Review & Print Dock (Per-Face & Pins, Print/Export, Reviewer & Switcher)
 * - Stage 5 Option D2 Extensions & Pipelines quick-chip bar + Discuss in Agent Chat
 * - Slide-over Projects Library (search, filters, inline rename, delete) & 6-Tab Rig & Defaults Drawer
 *
 * Security invariant: strictly uses createElement / textContent — zero raw HTML string injection.
 */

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

/**
 * Map between the 5 Studio stages and the 3 canonical underlying views.
 */
export function stageToCanonicalTab(stage) {
  const n = clampInt(stage, 1, 5);
  if (n <= 2) return "scan";
  if (n <= 4) return "cad-agent";
  return "extensions";
}

/**
 * Clamp and normalize a flexible AI shot budget value (0..maxCap, default 100 matching backend MAX_SHOTS_USER_CAP).
 */
export function clampShotBudget(value, maxCap = 100) {
  const cap = Math.max(1, clampInt(maxCap, 1, 100));
  return clampInt(value, 0, cap);
}

/**
 * Create and mount the unified 5-Stage Agentic Studio Shell.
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
  let activeStage = 2; // Starts on Stage 2 (Capture & Mesh) by default; + New jumps to Stage 1
  let activeLayer = "raw"; // "raw" | "heatmap" | "cad"
  let pipOpen = false;
  let projectsDrawerOpen = false;
  let rigDrawerOpen = false;
  let rigDrawerTab = "defaults";
  let projectsFilter = "all";
  let projectsSearch = "";
  let inlineRenameId = null;
  let discardConfirming = false;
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
    pipelineRun: null,
    devices: [],
    printers: [],
    activePrinterId: "",
    studioDefaults: {},
    rigCalBadge: { state: "uncalibrated", cls: "b-warn", text: "Calibrate Rig (30s)" },
  };

  const $ = (id) => doc?.getElementById(id) || null;

  // -------------------------------------------------------------------------
  // Persistent Live 3D Stage Mounting (zero flicker, preserves static DOM!)
  // -------------------------------------------------------------------------
  let viewportsMounted = false;
  let pipDragState = null;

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
    if (activeLayer === "heatmap") {
      if (cadViewport && !cadViewport.isHeatmapActive?.()) {
        const hmBtn = $("btnCadHeatmapToggle");
        if (hmBtn && !hmBtn.disabled) hmBtn.click();
      }
      const hmControls = $("cadHeatmapControls");
      if (hmControls && !$("btnCadHeatmapToggle")?.disabled) {
        hmControls.hidden = false;
      }
    } else if (activeLayer === "cad") {
      if (cadViewport?.isHeatmapActive?.()) {
        const hmBtn = $("btnCadHeatmapToggle");
        if (hmBtn && !hmBtn.disabled) hmBtn.click();
      }
      const btnCad = $("btnViewCadModel");
      if (btnCad && !btnCad.classList.contains("active")) btnCad.click();
    }

    if (typeof win?.requestAnimationFrame === "function") {
      win.requestAnimationFrame(() => {
        scanViewport?.resize?.();
        cadViewport?.resize?.();
        pinManager?.updateProjectedPositions();
      });
    }
  }

  function setStageLayer(layer, { userInitiated = false } = {}) {
    const next = ["raw", "heatmap", "cad"].includes(layer) ? layer : "raw";
    if (next === "heatmap" && $("btnCadHeatmapToggle")?.disabled && userInitiated) {
      callbacks.showToast?.("Heatmap available after CAD rebuild", "Run AI Mesh → CAD to compare surface deviation.", "info");
      return;
    }
    activeLayer = next;
    applyStageLayerVisibility();
  }

  // -------------------------------------------------------------------------
  // Phone Live View Floating PIP (Option C2 / D2)
  // -------------------------------------------------------------------------
  let liveViewOriginalParent = null;

  function setPhonePipOpen(open) {
    pipOpen = Boolean(open);
    const pip = $("studioPhonePip");
    const btn = $("btnStagePhonePip");
    const pipStage = $("studioPhonePipStage");
    const liveCanvas = $("liveViewCanvas");
    const focusRing = $("liveViewFocusRing");
    const liveNote = $("liveViewNote");

    if (pip) pip.hidden = !pipOpen;
    if (btn) {
      btn.setAttribute("aria-pressed", String(pipOpen));
      btn.classList.toggle("active", pipOpen);
    }

    if (pipOpen) {
      // Mount live canvas cleanly inside the floating PIP
      if (liveCanvas && pipStage && liveCanvas.parentElement !== pipStage) {
        liveViewOriginalParent = liveCanvas.parentElement;
        pipStage.appendChild(liveCanvas);
        if (focusRing) pipStage.appendChild(focusRing);
        if (liveNote) pipStage.appendChild(liveNote);
      }
      // Request live view stream from phone if connected
      const legacyBtn = $("btnLiveView");
      if (legacyBtn && legacyBtn.getAttribute("aria-pressed") !== "true") {
        callbacks.setLiveViewEnabled?.(true);
      }
    } else {
      if (liveCanvas && liveViewOriginalParent && liveCanvas.parentElement === pipStage) {
        liveViewOriginalParent.appendChild(liveCanvas);
        if (focusRing) liveViewOriginalParent.appendChild(focusRing);
        if (liveNote) liveViewOriginalParent.appendChild(liveNote);
      }
      const legacyBtn = $("btnLiveView");
      if (legacyBtn && legacyBtn.getAttribute("aria-pressed") === "true") {
        callbacks.setLiveViewEnabled?.(false);
      }
    }
    syncPhonePipControls();
  }

  function syncPhonePipControls() {
    const metaEl = $("studioPhonePipMeta");
    const phone = (lastState.devices || []).find((d) => d?.connected !== false && d?.role !== "studio")
      || (lastState.devices || [])[0]
      || null;
    if (metaEl) {
      if (phone) {
        const parts = [];
        if (phone.transport) parts.push(String(phone.transport).toUpperCase());
        else parts.push("iPhone Live");
        if (phone.battery_pct != null && Number.isFinite(Number(phone.battery_pct))) {
          parts.push(`🔋 ${Math.round(Number(phone.battery_pct))}%`);
        }
        metaEl.textContent = parts.join(" · ");
      } else {
        metaEl.textContent = "Waiting for iPhone…";
      }
    }
    const torchBtn = $("btnPipTorch");
    const srcTorch = $("btnRemoteTorch");
    if (torchBtn && srcTorch) {
      const on = srcTorch.getAttribute("aria-pressed") === "true";
      torchBtn.setAttribute("aria-pressed", String(on));
      torchBtn.textContent = on ? "🔦 Torch On" : "🔦 Torch";
    }
    const focusBtn = $("btnPipFocusPlatter");
    const srcFocus = $("btnRemoteFocusPlatter");
    if (focusBtn && srcFocus) {
      const locked = srcFocus.getAttribute("aria-pressed") === "true";
      focusBtn.setAttribute("aria-pressed", String(locked));
      focusBtn.textContent = locked ? "🎯 Locked" : "🎯 Focus Platter";
    }
    const lockBadge = $("studioPhonePipLockBadge");
    if (lockBadge && srcFocus) {
      lockBadge.hidden = srcFocus.getAttribute("aria-pressed") !== "true";
    }
  }

  function initPhonePipDrag() {
    const pip = $("studioPhonePip");
    const head = $("studioPhonePipHead");
    const stageHost = $("studioStageHost");
    if (!pip || !head || !stageHost) return;
    head.addEventListener("pointerdown", (ev) => {
      if (ev.target?.closest?.("button")) return;
      const pRect = pip.getBoundingClientRect();
      const sRect = stageHost.getBoundingClientRect();
      pipDragState = {
        dx: ev.clientX - pRect.left,
        dy: ev.clientY - pRect.top,
        sLeft: sRect.left,
        sTop: sRect.top,
        sW: sRect.width,
        sH: sRect.height,
        pW: pRect.width,
        pH: pRect.height,
      };
      head.setPointerCapture?.(ev.pointerId);
    });
    head.addEventListener("pointermove", (ev) => {
      if (!pipDragState) return;
      const x = clampInt(ev.clientX - pipDragState.sLeft - pipDragState.dx, 8, Math.max(8, pipDragState.sW - pipDragState.pW - 8));
      const y = clampInt(ev.clientY - pipDragState.sTop - pipDragState.dy, 48, Math.max(48, pipDragState.sH - pipDragState.pH - 8));
      pip.style.left = `${x}px`;
      pip.style.top = `${y}px`;
      pip.style.right = "auto";
    });
    head.addEventListener("pointerup", () => { pipDragState = null; });
    head.addEventListener("pointercancel", () => { pipDragState = null; });
  }

  // -------------------------------------------------------------------------
  // 5-Stage Navigation Sync
  // -------------------------------------------------------------------------
  function setStage(stageNum, { syncCanonical = true, focusNewName = false } = {}) {
    const next = clampInt(stageNum, 1, 5);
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

    // Automatically select the most informative 3D layer for the stage
    const hasCad = Boolean(
      lastState.cadJob?.rebuilt_stl_url
      || lastState.session?.cad_rebuild?.stl_url
    );
    if (next <= 2) {
      setStageLayer("raw");
    } else if (next === 3) {
      setStageLayer("cad");
    } else if (next === 4) {
      if (hasCad && !$("btnCadHeatmapToggle")?.disabled) {
        setStageLayer("heatmap");
      } else {
        setStageLayer("cad");
      }
    } else if (next === 5) {
      setStageLayer(hasCad ? "cad" : "raw");
    }

    // Toggle Stage 1 & Stage 4 dedicated structured panels cleanly
    const s1 = $("stage1Panel");
    if (s1) s1.hidden = next !== 1;
    const s4 = $("stage4Panel");
    if (s4) s4.hidden = next !== 4;

    if (next === 1) {
      syncStage1Panel();
      if (focusNewName) {
        setTimeout(() => $("s1PartName")?.focus?.(), 20);
      }
    } else if (next === 3) {
      syncStage3ConnectorBar();
    } else if (next === 4) {
      syncStage4ReviewPanel();
    } else if (next === 5) {
      syncStage5ExtensionsBar();
    }

    agentChat?.syncRouteUi?.();
  }

  function onExternalTabSwitch(tab) {
    if (tab === "scan" && activeStage > 2) {
      setStage(2, { syncCanonical: false });
    } else if (tab === "cad-agent" && (activeStage < 3 || activeStage > 4)) {
      setStage(3, { syncCanonical: false });
    } else if (tab === "extensions" && activeStage !== 5) {
      setStage(5, { syncCanonical: false });
    }
  }

  // -------------------------------------------------------------------------
  // Flexible AI Shot Budget Helper (0..60 direct number + - / + steppers)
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
    return { used, max, maxCap };
  }

  async function applyShotBudgetValue(nextVal, btnEl = null) {
    const { maxCap } = getCurrentBudget();
    const clamped = clampShotBudget(nextVal, maxCap);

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
      if (doc?.activeElement !== inp) inp.value = String(max);
    }
    const decBtns = [$("s1ShotBudgetDec"), $("avShotBudgetDec")].filter(Boolean);
    const incBtns = [$("s1ShotBudgetInc"), $("avShotBudgetInc")].filter(Boolean);
    decBtns.forEach((b) => { b.disabled = max <= 0; });
    incBtns.forEach((b) => { b.disabled = max >= maxCap; });

    const s1ArmBtn = $("btnS1ArmAiRig");
    if (s1ArmBtn) {
      const armed = Boolean(lastState.activeVision?.session_armed || lastState.session?.active_vision_armed);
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
  // Stage 1: New & Pre-Flight (Option D2 2-Column Panel)
  // -------------------------------------------------------------------------
  function syncStage1Panel() {
    const s = lastState.session;
    const ap = s?.auto_pipeline || {};
    const apOn = Boolean(ap.enabled);

    const apToggle = $("s1AutopilotToggle");
    if (apToggle) {
      apToggle.setAttribute("aria-checked", String(apOn));
    }
    const apCard = $("s1AutopilotCard");
    if (apCard) apCard.classList.toggle("autopilot-on", apOn);

    // Sync 4-step visual chain (1 Scan -> 2 Infill -> 3 Clean -> 4 AI CAD)
    const stepMap = {
      scan: true,
      infill: Boolean(ap.ai_nbv_infill),
      clean: ap.clean_mesh !== false,
      cad: Boolean(ap.auto_cad),
    };
    doc?.querySelectorAll("#s1AutopilotFlow button[data-ap-step]").forEach((btn) => {
      const k = btn.dataset.apStep;
      const enabled = Boolean(stepMap[k]);
      btn.setAttribute("aria-pressed", String(enabled));
      btn.classList.toggle("on", apOn && enabled);
      btn.classList.toggle("skip", !enabled);
    });

    // Sync Target Printer dropdown from canonical #printerSelect
    const srcPrinters = $("printerSelect");
    const dstPrinters = $("s1PrinterSelect");
    if (srcPrinters && dstPrinters) {
      const sig = Array.from(srcPrinters.options || []).map((o) => `${o.value}:${o.textContent}`).join("|");
      if (dstPrinters.dataset.sig !== sig) {
        dstPrinters.dataset.sig = sig;
        const opts = Array.from(srcPrinters.options || []).map((o) => {
          const opt = doc.createElement("option");
          opt.value = o.value;
          opt.textContent = o.textContent;
          return opt;
        });
        dstPrinters.replaceChildren(...opts);
      }
      dstPrinters.value = srcPrinters.value;
    }

    // Sync Filament / Surface / Scale / Goal from current defaults or session
    const s1Fil = $("s1FilamentSelect");
    const srcFil = $("cadMaterial");
    if (s1Fil && srcFil && !s1Fil.dataset.userEdited) {
      s1Fil.value = srcFil.value || "PETG";
    }
    const s1Surf = $("s1SurfaceSelect");
    const srcSurf = $("surfaceModeSelect");
    if (s1Surf && srcSurf && !s1Surf.dataset.userEdited) {
      s1Surf.value = srcSurf.value || "standard";
    }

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
  // Stage 2: Mandatory Stopped-Scan Recovery Card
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
  // Stage 3: Full AI Provider + Model + CAD Adapter Selector Bar
  // -------------------------------------------------------------------------
  function syncStage3ConnectorBar() {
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

    // Sync Stage 3 Pin Tray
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

    syncBudgetControls();
  }

  // -------------------------------------------------------------------------
  // Stage 4: Review & Print (Option D2 Crisp 3-Card Dock)
  // -------------------------------------------------------------------------
  function syncStage4ReviewPanel() {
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
          setStageLayer("heatmap");
          cadViewport?.orientToFace?.(key);
        });
        return btn;
      });
      faceBarsEl.replaceChildren(...nodes);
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

    // Card 3: Independent Reviewer & Model Switcher
    const revBadge = $("s4ReviewerBadge");
    const revSummary = $("s4ReviewerSummary");
    if (revBadge && revSummary) {
      if (!job) {
        revBadge.className = "badge b-muted";
        revBadge.textContent = "No CAD Run";
        revSummary.textContent = "Run Stage 3 AI → CAD to get an independent review and comparison renders.";
      } else if (job.review_passed === true) {
        revBadge.className = "badge b-pass";
        revBadge.textContent = "Reviewer Passed ✓";
        revSummary.textContent = `Verified Rev #${job.revision_count || 0} (${job.ai_provider || "AI"} · ${job.model || "default"}).`;
      } else if (job.review_verdict) {
        revBadge.className = "badge b-warn";
        revBadge.textContent = `Review: ${job.review_verdict}`;
        revSummary.textContent = `Check deviation bars or switch models below for a fresh pass.`;
      } else {
        revBadge.className = "badge b-a";
        revBadge.textContent = String(job.status || "Ready").toUpperCase();
        revSummary.textContent = `Model: ${job.ai_provider || "configured"} · ${job.model || "default"}`;
      }
    }

    // Mirror all providers into Stage 4 quick model switcher
    const srcProv = $("cadAiProvider");
    const s4Prov = $("s4SwitcherProvider");
    const provSig = srcProv ? Array.from(srcProv.options || []).map((o) => `${o.value}:${o.textContent}`).join("|") : "";
    if (srcProv && s4Prov && s4Prov.dataset.sig !== provSig) {
      s4Prov.dataset.sig = provSig;
      const frag = doc.createDocumentFragment();
      for (const child of Array.from(srcProv.children)) {
        if (child.tagName === "OPTGROUP") {
          const g = doc.createElement("optgroup");
          g.label = child.label;
          for (const opt of Array.from(child.children)) {
            const o = doc.createElement("option");
            o.value = opt.value;
            o.textContent = opt.textContent;
            g.appendChild(o);
          }
          frag.appendChild(g);
        }
      }
      s4Prov.replaceChildren(frag);
      s4Prov.value = srcProv.value;
    }
    const s4Mod = $("s4SwitcherModel");
    const srcMod = $("cadAiModel");
    if (s4Mod && srcMod && doc.activeElement !== s4Mod) {
      s4Mod.value = srcMod.value;
    }
  }

  // -------------------------------------------------------------------------
  // Stage 5: Extensions Quick Chip Bar
  // -------------------------------------------------------------------------
  function syncStage5ExtensionsBar() {
    const row = $("s5ExtChipsRow");
    if (!row || !doc) return;
    const exts = Array.isArray(lastState.extensions) ? lastState.extensions : [];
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

    const statusBadge = $("s5ExtStatusBadge");
    if (statusBadge) {
      const liveCount = exts.filter((e) => e.connected).length;
      if (liveCount > 0) {
        statusBadge.className = "badge b-pass";
        statusBadge.textContent = `${liveCount} Connected ✓`;
      } else if (exts.length > 0) {
        statusBadge.className = "badge b-warn";
        statusBadge.textContent = `${exts.length} Local Manifests`;
      } else {
        statusBadge.className = "badge b-muted";
        statusBadge.textContent = "0 Connected";
      }
    }
  }

  // -------------------------------------------------------------------------
  // Projects Slide-Over Drawer (Option D2 Left Drawer)
  // -------------------------------------------------------------------------
  function setProjectsDrawerOpen(open) {
    projectsDrawerOpen = Boolean(open);
    if (projectsDrawerOpen) rigDrawerOpen = false;
    syncDrawersUi();
    if (projectsDrawerOpen) {
      callbacks.refreshProjects?.().then(() => renderProjectsDrawerList());
      renderProjectsDrawerList();
      setTimeout(() => $("studioProjSearch")?.focus?.(), 20);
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
          if (!isCurrent) {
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
  // -------------------------------------------------------------------------
  const RIG_DRAWER_TABS = [
    { id: "defaults", label: "Studio Defaults" },
    { id: "hardware", label: "Hardware & Rig" },
    { id: "printers", label: "Printers & .3mf" },
    { id: "ai", label: "AI & CAD / MCP" },
    { id: "alerts", label: "Alerts & Auth" },
    { id: "guides", label: "Guides & Wiring" },
  ];

  function setRigDrawerOpen(open, tab = null) {
    rigDrawerOpen = Boolean(open);
    if (rigDrawerOpen) projectsDrawerOpen = false;
    if (tab && RIG_DRAWER_TABS.some((t) => t.id === tab)) {
      rigDrawerTab = tab;
    }
    syncDrawersUi();
    if (rigDrawerOpen) renderRigDrawerContent();
  }

  function renderRigDrawerContent() {
    const tabsEl = $("studioRigDrawerTabs");
    const bodyEl = $("studioRigDrawerBody");
    if (!tabsEl || !bodyEl || !doc) return;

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
        "All 15 Studio Defaults (printer, filament, rebuild goal, surface, capture profile, scan preset, detail, engine, reviewer gate, and autopilot) pre-fill every new project.",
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
            "Snapshot your active Stage 3/1 settings for future projects",
            "Save as Default",
            "ghost",
            () => { callbacks.saveCurrentAsDefaults?.(); }
          ),
        ]
      ));
    } else if (rigDrawerTab === "hardware") {
      const rig = lastState.rig;
      const cal = lastState.rigCalBadge || { text: "Calibrate Rig (30s)" };
      frag.appendChild(mkSection(
        "ESP32 Motorized Rig & Calibration",
        "Preserves all hardware safety interlocks (GPIO EN high at boot, HTTP 409 unhomed lock, -2° direction probe, and ELEV_EN hold on /stop).",
        [
          mkActionRow(
            "AutoRig Kinematic Calibration (30s)",
            cal.text,
            "Calibrate Rig (30s)",
            cal.state === "calibrated" ? "emerald" : "amber",
            () => { setRigDrawerOpen(false); $("btnOpenRigCalWizard")?.click(); },
            "drawer-calibrate-rig-btn"
          ),
          mkActionRow(
            "ESP32 Discovery, Profile & iPhone Link",
            rig?.connected ? `Connected: ${rig.name || rig.hostname || "ESP32 Rig"}` : "Offline — Auto-discover LAN rigs, simulate, or pair iPhone QR / USB-C",
            "Open Connections",
            "primary",
            () => { setRigDrawerOpen(false); $("btnConnectionsModal")?.click(); },
            "drawer-open-connections-btn"
          ),
          mkActionRow(
            "Motorized Rig Bench Commissioning Wizard",
            "Mandatory 7-step safety check (5.00V buck, -2° probe, homing, 360° test)",
            "🛠 Bench Wizard",
            "amber",
            () => { setRigDrawerOpen(false); doc.querySelector("[data-open-bench-wizard]")?.click(); },
            "drawer-bench-wizard-btn"
          ),
          mkActionRow(
            "Phone Live View PIP & Remote Optics",
            "Floating iPhone camera feed with Torch, Zoom, Focus Platter & AE/AF Lock",
            pipOpen ? "Hide Phone PIP" : "Open Phone PIP",
            "ghost",
            () => { setRigDrawerOpen(false); setPhonePipOpen(!pipOpen); }
          ),
        ]
      ));
    } else if (rigDrawerTab === "printers") {
      const pName = $("printerSelect")?.selectedOptions?.[0]?.textContent || "Target 3D Printer";
      frag.appendChild(mkSection(
        "Printers, Print Rig .3mf Kits & Calibration Mats",
        "Pack multi-plate .3mf AutoRig hardware kits for your exact printer bed, enable multicolor AMS platters, or download ArUco PDF mats.",
        [
          mkActionRow(
            "1-Click Print-Ready Scanner .3mf Kits",
            `Active Printer: ${pName}`,
            "🖨 Print Rig .3mf Kits",
            "emerald",
            () => { setRigDrawerOpen(false); $("btnOpenPrintScanner")?.click(); },
            "drawer-print-kits-btn"
          ),
          mkActionRow(
            "Target Printer & Build-Volume Bed",
            "Change default printer or custom X×Y×Z mm bed dimensions",
            "Configure Printer",
            "primary",
            () => { setRigDrawerOpen(false); $("btnConnectionsModal")?.click(); }
          ),
          mkActionRow(
            "ArUco Calibration Mats (Letter / A4 / XL Poster)",
            "Download 100% scale PDFs or multicolor AMS .3mf platter",
            "Open Mat PDF",
            "ghost",
            () => { win?.open?.($("dlMatLetter")?.href || "/api/calibration-mat?preset=standard&paper=letter", "_blank"); }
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
              setStage(3);
              const dr = $("cadConnectorsDrawer");
              if (dr) { dr.dataset.userToggled = "1"; dr.open = true; dr.scrollIntoView?.({ behavior: "smooth" }); }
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
              setStage(3);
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
            () => { setRigDrawerOpen(false); setStage(5); $("btnOpenExtStore")?.click(); },
            "drawer-open-ext-store-btn"
          ),
        ]
      ));
    }

    bodyEl.replaceChildren(frag);
  }

  function syncDrawersUi() {
    const scrim = $("studioDrawerScrim");
    const projDr = $("studioProjectsDrawer");
    const rigDr = $("studioRigDrawer");
    const anyOpen = projectsDrawerOpen || rigDrawerOpen;
    if (scrim) scrim.classList.toggle("open", anyOpen);
    if (projDr) {
      projDr.classList.toggle("open", projectsDrawerOpen);
      projDr.hidden = !projectsDrawerOpen;
    }
    if (rigDr) {
      rigDr.classList.toggle("open", rigDrawerOpen);
      rigDr.hidden = !rigDrawerOpen;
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
    const stopBtn = $("btnTopStopRig");
    if (stopBtn) {
      stopBtn.hidden = !(autoRunning || avMoving);
    }

    const calBtn = $("btnTopCalibrateRig");
    const cal = lastState.rigCalBadge || { state: "uncalibrated", cls: "b-warn", text: "Calibrate Rig (30s)" };
    if (calBtn) {
      calBtn.textContent = cal.state === "calibrated" ? `✓ ${cal.text}` : cal.text;
      calBtn.classList.toggle("is-calibrated", cal.state === "calibrated");
      calBtn.classList.toggle("is-warn", cal.state !== "calibrated");
    }

    const rigDot = $("studioTopRigDot");
    if (rigDot) {
      const connected = Boolean(lastState.rig?.connected);
      rigDot.className = `studio-dot ${connected ? "ok" : "off"}`;
    }

    const nameEl = $("studioTopProjectName");
    if (nameEl) {
      nameEl.textContent = lastState.session?.name || "Loading…";
    }
  }

  // -------------------------------------------------------------------------
  // Event Wiring
  // -------------------------------------------------------------------------
  function bindEvents() {
    if (!doc) return;

    // Top bar
    $("btnStudioProjects")?.addEventListener("click", () => setProjectsDrawerOpen(!projectsDrawerOpen));
    $("btnStudioNewProject")?.addEventListener("click", () => {
      setProjectsDrawerOpen(false);
      setRigDrawerOpen(false);
      setStage(1, { focusNewName: true });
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
    $("btnDrawerNewProject")?.addEventListener("click", () => {
      setProjectsDrawerOpen(false);
      setStage(1, { focusNewName: true });
    });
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

    // 5-Stage strip (stages 2/3/5 are #tabBtnScan/#tabBtnCadAgent/#tabBtnExtensions wired in app.js)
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
    });
    $("btnStagePin")?.addEventListener("click", () => {
      if (!pinManager) return;
      const next = pinManager.togglePinMode();
      if (next) {
        scanViewport?.stopMeasuring?.();
        cadViewport?.stopMeasuring?.();
      }
    });
    $("btnStageClearPins")?.addEventListener("click", () => {
      pinManager?.clearAllPins();
    });
    $("btnStageEditMesh")?.addEventListener("click", () => {
      setStage(2);
      setStageLayer("raw");
      $("btnEditMesh")?.click();
    });
    $("btnStageFlip")?.addEventListener("click", () => {
      setStage(2);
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
    doc.querySelectorAll("#stageSectionGroup button[data-axis]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const axis = btn.dataset.axis || "off";
        if (axis !== "off" && activeLayer !== "heatmap" && !$("btnCadHeatmapToggle")?.disabled) {
          setStageLayer("heatmap");
        }
        doc.querySelector(`#cadSectionGroup button[data-axis="${axis}"]`)?.click();
        doc.querySelectorAll("#stageSectionGroup button[data-axis]").forEach((b) => {
          const on = b === btn;
          b.setAttribute("aria-pressed", String(on));
          b.classList.toggle("active", on);
        });
      });
    });
    $("btnStagePhonePip")?.addEventListener("click", () => setPhonePipOpen(!pipOpen));
    $("btnClosePhonePip")?.addEventListener("click", () => setPhonePipOpen(false));
    $("btnPipTorch")?.addEventListener("click", () => $("btnRemoteTorch")?.click());
    $("btnPipFocusPlatter")?.addEventListener("click", () => $("btnRemoteFocusPlatter")?.click());
    $("btnPipFocusAuto")?.addEventListener("click", () => $("btnRemoteFocusAuto")?.click());
    $("btnPipCapture")?.addEventListener("click", () => $("btnSyncCapture")?.click());
    $("btnPipImport48")?.addEventListener("click", () => $("btnImportA")?.click());
    doc.querySelectorAll("#pipZoomGroup button[data-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const z = Number(btn.dataset.zoom);
        callbacks.sendRemoteZoom?.(z);
        doc.querySelectorAll("#pipZoomGroup button[data-zoom]").forEach((b) => {
          const on = b === btn;
          b.setAttribute("aria-pressed", String(on));
          b.classList.toggle("active", on);
        });
      });
    });
    initPhonePipDrag();

    // Stage 1: New & Pre-Flight bindings
    $("s1FilamentSelect")?.addEventListener("change", (e) => {
      e.target.dataset.userEdited = "1";
      const src = $("cadMaterial");
      if (src) { src.value = e.target.value; src.dispatchEvent(new Event("change")); }
    });
    $("s1SurfaceSelect")?.addEventListener("change", (e) => {
      e.target.dataset.userEdited = "1";
      const src = $("surfaceModeSelect");
      if (src) { src.value = e.target.value; src.dispatchEvent(new Event("change")); }
    });
    $("s1PrinterSelect")?.addEventListener("change", (e) => {
      const src = $("printerSelect");
      if (src) { src.value = e.target.value; src.dispatchEvent(new Event("change")); }
    });
    doc.querySelectorAll("#s1GoalGroup button[data-goal]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const goal = btn.dataset.goal;
        doc.querySelectorAll("#s1GoalGroup button[data-goal]").forEach((b) => {
          const on = b === btn;
          b.setAttribute("aria-pressed", String(on));
          b.classList.toggle("active", on);
        });
        doc.querySelector(`#cadGoalGroup button[data-goal="${goal}"]`)?.click();
      });
    });
    $("btnS1Import48")?.addEventListener("click", () => $("btnImportA")?.click());
    $("btnS1ImportMesh")?.addEventListener("click", () => $("btnImportMeshScan")?.click());
    $("btnS1EditBrief")?.addEventListener("click", () => $("btnAutopilotEditBrief")?.click());
    $("btnS1CreateAndScan")?.addEventListener("click", async () => {
      const name = String($("s1PartName")?.value || "").trim() || `Part ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
      const scaleVal = String($("s1ScaleSelect")?.value || "standard");
      const matPreset = ["standard", "xl_450", "macro"].includes(scaleVal) ? scaleVal : "standard";
      const surfaceMode = String($("s1SurfaceSelect")?.value || "standard");
      const filament = String($("s1FilamentSelect")?.value || "PETG");
      const goal = doc.querySelector('#s1GoalGroup button[aria-pressed="true"]')?.dataset?.goal || "exact_replica";
      const apEnabled = $("s1AutopilotToggle")?.getAttribute("aria-checked") === "true";
      const ok = await callbacks.createProjectFromStage1?.({
        name,
        matPreset,
        surfaceMode,
        filament,
        goal,
        autopilotEnabled: apEnabled,
      });
      if (ok !== false) {
        if ($("s1PartName")) $("s1PartName").value = "";
        setStage(2);
      }
    });

    // Stage 1 Autopilot toggle & step toggles
    $("s1AutopilotToggle")?.addEventListener("click", () => {
      const chk = $("chkAutopilotEnabled");
      if (chk) {
        chk.checked = !chk.checked;
        chk.dispatchEvent(new Event("change"));
      }
    });
    doc.querySelectorAll("#s1AutopilotFlow button[data-ap-step]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const step = btn.dataset.apStep;
        const map = { infill: "chkAutopilotNbv", clean: "chkAutopilotClean", cad: "chkAutopilotCad" };
        const chk = map[step] ? $(map[step]) : null;
        if (chk) {
          chk.checked = !chk.checked;
          chk.dispatchEvent(new Event("change"));
        }
      });
    });
    $("btnS1ArmAiRig")?.addEventListener("click", (e) => {
      callbacks.toggleArmAiRig?.(e.currentTarget);
    });
    $("btnS1CalibrateRig")?.addEventListener("click", () => {
      $("btnOpenRigCalWizard")?.click();
    });

    // Flexible AI Shot Budget Steppers & Direct Number Inputs (Stage 1 AND Stage 3!)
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

    // Stage 2: Stopped-Scan Recovery Card bindings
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

    // Stage 3: Agent & CAD Adapter Selector Bar bindings
    $("s3AiProviderSelect")?.addEventListener("change", (e) => {
      const src = $("cadAiProvider");
      if (src) {
        src.value = e.target.value;
        src.dispatchEvent(new Event("change"));
      }
    });
    $("s3AiModelInput")?.addEventListener("input", (e) => {
      const src = $("cadAiModel");
      if (src) {
        src.value = e.target.value;
        src.dispatchEvent(new Event("input"));
      }
    });
    $("btnS3RefreshModels")?.addEventListener("click", () => {
      $("btnDetectLocalModels")?.click();
    });
    $("s3CadAdapterSelect")?.addEventListener("change", (e) => {
      callbacks.selectCadAdapter?.(e.target.value);
    });
    $("btnS3OpenFullConnectors")?.addEventListener("click", () => {
      setRigDrawerOpen(true, "ai");
    });
    $("btnS3FixPins")?.addEventListener("click", (e) => {
      callbacks.submitPinsRevision?.(e.currentTarget);
    });

    // Stage 4: Review & Print 3-Card Dock bindings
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
      $("btnScanBarPrint")?.click();
    });
    $("btnS4DiscussChat")?.addEventListener("click", () => {
      agentChat?.focusComposer?.();
    });
    $("s4SwitcherProvider")?.addEventListener("change", (e) => {
      const src = $("cadAiProvider");
      if (src) { src.value = e.target.value; src.dispatchEvent(new Event("change")); }
    });
    $("btnS4SwitchModelRun")?.addEventListener("click", async () => {
      const prov = $("s4SwitcherProvider")?.value;
      const model = String($("s4SwitcherModel")?.value || "").trim();
      await callbacks.switchModelAndRetry?.(prov, model);
    });

    // Stage 5: Extensions bindings
    $("btnS5RefreshExt")?.addEventListener("click", () => $("btnRefreshExtensions")?.click());
    $("btnS5OpenStore")?.addEventListener("click", () => $("btnOpenExtStore")?.click());
    $("btnS5DiscussChat")?.addEventListener("click", () => {
      agentChat?.focusComposer?.();
    });

    // Escape closes slide-over drawers cleanly
    doc.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (projectsDrawerOpen) { setProjectsDrawerOpen(false); ev.stopPropagation(); }
        else if (rigDrawerOpen) { setRigDrawerOpen(false); ev.stopPropagation(); }
        else if (pinManager?.getOpenPinId?.()) { pinManager.closePopover(); ev.stopPropagation(); }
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

  function updateState(patch = {}) {
    lastState = { ...lastState, ...patch };
    syncTopBarStatus();
    syncStoppedScanCard();
    syncBudgetControls();
    syncPhonePipControls();
    if (activeStage === 1) syncStage1Panel();
    if (activeStage === 3) syncStage3ConnectorBar();
    if (activeStage === 4) syncStage4ReviewPanel();
    if (activeStage === 5) syncStage5ExtensionsBar();
    if (projectsDrawerOpen) renderProjectsDrawerList();
    if (rigDrawerOpen) renderRigDrawerContent();
    const cnt = Array.isArray(lastState.projects) ? lastState.projects.length : 0;
    const lbl = $("studioTopProjectsCount");
    if (lbl) lbl.textContent = `Projects (${cnt})`;
    agentChat?.syncRouteUi?.();
  }

  function init() {
    mountPersistentStageViewports();
    bindEvents();
    setStage(2, { syncCanonical: false });
    syncTopBarStatus();
    syncPinsUi();
  }

  return {
    init,
    setStage,
    getStage: () => activeStage,
    setStageLayer,
    getStageLayer: () => activeLayer,
    getActiveViewport: getActiveViewportInstance,
    onExternalTabSwitch,
    setPhonePipOpen,
    setProjectsDrawerOpen,
    setRigDrawerOpen,
    updateState,
    syncPinsUi,
    syncStage1Panel,
    syncStage3ConnectorBar,
    syncStage4ReviewPanel,
    syncStage5ExtensionsBar,
    syncStoppedScanCard,
    syncBudgetControls,
    applyShotBudgetValue,
  };
}
